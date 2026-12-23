"""Public HTTP(S) transport shared by extractors, media and HLS requests."""
import ipaddress
import re
import socket
from urllib import request
from urllib.parse import urlsplit


class PrivateDestination(OSError):
    pass


def public_ip(address):
    ip = ipaddress.ip_address(address)
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        elif (ip.sixtofour or ip.teredo or ip.is_site_local
              or ip in ipaddress.ip_network("64:ff9b::/96")
              or ip in ipaddress.ip_network("64:ff9b:1::/48")):
            return False
    return ip.is_global and not ip.is_multicast and not ip.is_reserved


def media_allowed(url):
    """Syntax check only. Every connection also checks the actual DNS answers."""
    try:
        u = urlsplit(url)
        if (u.scheme not in ("http", "https") or not u.hostname or u.username is not None
                or u.port not in (None, 80, 443) or "\\" in url
                or re.search(r"[\x00-\x1f\x7f]", url)):
            return False
        host = u.hostname.rstrip(".").encode("idna").decode("ascii").lower()
        if "%" in host:
            return False
        try:
            return public_ip(host)
        except ValueError:
            return ("." in host and not host.endswith((".local", ".localhost", ".internal",
                                                       ".invalid", ".test", ".example", ".home.arpa"))
                    and all(re.fullmatch("[a-z0-9-]{1,63}", label) for label in host.split(".")))
    except (UnicodeError, ValueError, TypeError):
        return False


def connect(address, timeout, source_address=None):
    # Connect to the verified numeric address, leaving the original hostname
    # on the HTTP connection for TLS validation and virtual hosting.
    host, port = address
    if port not in (80, 443):
        raise PrivateDestination()
    answers = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    if not answers or not all(public_ip(a[4][0]) for a in answers):
        raise PrivateDestination()
    last = None
    for family, kind, proto, _, sockaddr in answers:
        sock = socket.socket(family, kind, proto)
        try:
            sock.settimeout(timeout)
            if source_address:
                sock.bind(source_address)
            sock.connect(sockaddr)
            return sock
        except OSError as exc:
            last = exc
            sock.close()
    raise last


class PublicHandler:
    def do_open(self, factory, req, **kwargs):
        if not media_allowed(req.full_url) or req.has_proxy():
            raise PrivateDestination()

        def create(*args, **kw):
            conn = factory(*args, **kw)
            conn._create_connection = connect
            return conn

        return super().do_open(create, req, **kwargs)


class HTTP(PublicHandler, request.HTTPHandler):
    pass


class HTTPS(PublicHandler, request.HTTPSHandler):
    pass


def opener(*handlers):
    # No system proxy, local file, data or FTP handlers, including on redirects.
    client = request.OpenerDirector()
    for handler in (*handlers, request.UnknownHandler(), request.HTTPDefaultErrorHandler(),
                    request.HTTPErrorProcessor()):
        client.add_handler(handler)
    client.addheaders = []
    return client


def media_opener():
    return opener(HTTP(), HTTPS(), request.HTTPRedirectHandler())


def extractor_class():
    """Keep yt-dlp's cookie handling and decompression inside the public transport."""
    from yt_dlp import YoutubeDL
    from yt_dlp.networking import _urllib

    class Handler(PublicHandler, _urllib.HTTPHandler):
        pass

    class PublicRH(_urllib.UrllibRH):
        def _create_instance(self, proxies, cookiejar, legacy_ssl_support=None):
            return opener(Handler(context=self._make_sslcontext(legacy_ssl_support=legacy_ssl_support)),
                          request.HTTPCookieProcessor(cookiejar), _urllib.RedirectHandler())

    class PublicDL(YoutubeDL):
        def build_request_director(self, handlers, preferences=None):
            return super().build_request_director([PublicRH])

    return PublicDL
