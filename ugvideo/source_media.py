"""Try public video pages, embeds, direct files and on-demand HLS without browser credentials."""
from http.client import HTTPException
from contextlib import contextmanager
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
import time
from urllib.parse import urlsplit, parse_qs
from urllib.request import Request
from urllib.error import HTTPError

from .video_match import fingerprint, Unchecked, MAX_SECONDS
from .public_web import media_allowed, media_opener, extractor_class, PrivateDestination
from .hls_video import read_hls
from .stream_check import Transfer, PrefixHit

MAX_BYTES = 2 * 1024**3
NOT_PUBLIC = "未能取得公开视频，可能需要登录或平台限制了访问。"
UNSUPPORTED = "已尝试解析网页，未找到可读取的视频。"
BLOCKED = "仅可读取使用标准端口的公网 HTTP 或 HTTPS 视频链接。"
NEEDS_SESSION = "平台要求有效的访问会话，当前无法匿名读取。"
MULTIPLE = "页面中包含多个视频，请提交其中一条视频的链接。"
HLS = ("m3u8", "m3u8_native")


def page(url):
    """Normalize common share links, then delegate every other site to auto-detection."""
    if not media_allowed(url):
        raise Unchecked(BLOCKED)
    u = urlsplit(url)
    host, path = u.hostname, u.path
    if host == "www.bilibili.com" and re.fullmatch(r"/video/(BV\w{10}|av[0-9]+)", path):
        part = int(parse_qs(u.query).get("p", ["1"])[0])
        return "BiliBili", f"https://www.bilibili.com{path}?p={part}"
    if host in ("www.youtube.com", "m.youtube.com", "youtube.com", "youtu.be"):
        video = parse_qs(u.query).get("v", [""])[0] if path == "/watch" else path.rstrip("/").split("/")[-1]
        if re.fullmatch("[a-zA-Z0-9_-]{11}", video) and (
                path == "/watch" or host == "youtu.be" or path.startswith(("/shorts/", "/embed/"))):
            return "Youtube", "https://www.youtube.com/watch?v=" + video
    if host in ("www.ixigua.com", "ixigua.com", "m.ixigua.com"):
        match = re.fullmatch(r"/(?:video/)?([0-9]{6,25})/?", path)
        if match:
            return "Ixigua", f"https://www.ixigua.com/{match[1]}/"
    if host in ("www.douyin.com", "douyin.com", "www.iesdouyin.com", "m.douyin.com"):
        match = re.fullmatch(r"/(?:share/)?video/([0-9]{6,25})/?", path)
        if match:
            return "Douyin", f"https://www.douyin.com/video/{match[1]}"
    if path.lower().endswith((".mp4", ".webm", ".mov", ".mkv", ".m4v", ".flv", ".avi")):
        return "Direct", url
    return None, url


def extract(ydl, key, url):
    # Stop on multi-video pages. A single embedded player or a redirect
    # can be followed without downloading anything via the extractor.
    visited = set()
    for _ in range(6):
        if not media_allowed(url):
            raise Unchecked(BLOCKED)
        if (url, key) in visited:
            break
        visited.add((url, key))
        info = ydl.extract_info(url, ie_key=key, download=False, process=False)
        if not info:
            break
        if info.get("_type") in ("playlist", "multi_video"):
            entries = iter(info.get("entries") or [])
            info = next(entries, None)
            if not info:
                break
            if next(entries, None) is not None:
                raise Unchecked(MULTIPLE)
        if info.get("_type", "video") not in ("url", "url_transparent"):
            return info
        url, key = info.get("url"), info.get("ie_key")
        if not url:
            break
    raise Unchecked(UNSUPPORTED)


def streams(key, video_url, archive=True):
    os.environ["YTDLP_NO_PLUGINS"] = "1"
    try:
        import yt_dlp
        reader = extractor_class()
    except ImportError:
        raise Unchecked("缺少 yt-dlp，请老师安装查重组件。") from None
    try:
        with reader({"quiet": True, "no_warnings": True, "cachedir": False,
                     "noplaylist": True, "socket_timeout": 12, "retries": 1,
                     "extractor_retries": 1, "js_runtimes": {}, "proxy": "",
                     "logger": Quiet()}) as ydl:
            info = extract(ydl, None if key == "Direct" else key, video_url)
    except yt_dlp.utils.DownloadError as exc:
        problem = str(exc).lower()
        if any(hint in problem for hint in ("cookies", "sign in", "log in", "login", "401 unauthorized")):
            raise Unchecked(NEEDS_SESSION) from exc
        if "unsupported url" in problem or "no video" in problem:
            raise Unchecked(UNSUPPORTED) from exc
        if "404" in problem or "not found" in problem:
            raise Unchecked("未找到该视频，请检查链接是否有效。") from exc
        if "403" in problem or "429" in problem:
            raise Unchecked("平台拒绝了视频访问请求。") from exc
        if "drm" in problem:
            raise Unchecked("该视频受保护，无法直接查重。") from exc
        if "timed out" in problem or "timeout" in problem:
            raise Unchecked("网页访问超时，请稍后重试。") from exc
        raise Unchecked("未能从网页解析出视频地址。") from exc
    if info.get("is_live") or info.get("live_status") in ("is_live", "is_upcoming"):
        raise Unchecked("暂不处理正在直播或尚未开始的视频。")
    if info.get("availability") in {"private", "premium_only", "subscriber_only", "needs_auth"}:
        raise Unchecked(NEEDS_SESSION)
    if info.get("_type", "video") != "video":
        raise Unchecked(UNSUPPORTED)
    if (info.get("duration") or 0) > MAX_SECONDS:
        raise Unchecked("视频超过 2 小时，请老师单独核对。")
    available = []
    for f in info.get("formats") or [info]:
        if (not f.get("url") or f.get("has_drm") or f.get("fragments")
                or f.get("protocol") not in ("http", "https", None, *HLS)
                or not media_allowed(f["url"])):
            continue
        available.append({**f, "http_headers": {**(info.get("http_headers") or {}),
                                                 **(f.get("http_headers") or {})}})
    video = [f for f in available if f.get("vcodec") != "none"]
    audio = [f for f in available if f.get("vcodec") == "none" and f.get("acodec") != "none"]
    if not video:
        raise Unchecked("已尝试解析，未找到支持的公开视频流。")
    def rank(f):
        height = f.get("height") or 480
        rate = f.get("tbr") or 0
        return (f.get("acodec") == "none" and not audio, -height, -rate)
    video.sort(key=rank)
    selected = video[0]
    selected["page_title"] = str(info.get("title") or "").strip()[:500]
    selected["duration"] = info.get("duration")
    selected["alternates"] = [f for f in video[1:] if
                              (f.get("acodec") == "none") == (selected.get("acodec") == "none")][:2]
    if selected.get("acodec") == "none":
        if not audio:
            raise Unchecked("没有可读取的完整音轨。")
        audio.sort(key=lambda f: -(f.get("abr") or f.get("tbr") or 0))
        return [selected, {**audio[0], "alternates": audio[1:3]}]
    return [selected]


class Quiet:
    def debug(self, msg):
        pass
    warning = error = info = debug


def read_stream(stream, path, remaining, deadline, stopped, *, observe=None):
    url = stream["url"]
    if not media_allowed(url):
        raise Unchecked(NOT_PUBLIC)
    headers = {"User-Agent": "Mozilla/5.0"}
    for k, v in stream.get("http_headers", {}).items():
        if k.lower() in ("user-agent", "referer", "origin"):
            headers[k] = v
    if stream.get("protocol") in HLS or urlsplit(url).path.lower().endswith(".m3u8"):
        return read_hls(url, headers, path, remaining, deadline, stopped,observe=observe)
    opener = media_opener()
    chunk = (stream.get("downloader_options") or {}).get("http_chunk_size")
    with path.open("wb") as dest:
        while True:
            start = dest.tell()
            if chunk:
                headers["Range"] = f"bytes={start}-{start + chunk - 1}"
            with opener.open(Request(url, headers=headers), timeout=25) as response:
                if response.headers.get_content_type().startswith("text/"):
                    raise Unchecked(NOT_PUBLIC)
                total = int(response.headers.get("Content-Length", 0))
                end = total
                if chunk and response.status == 206:
                    span = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", response.headers.get("Content-Range", ""))
                    if not span or int(span[1]) != start:
                        raise Unchecked(NOT_PUBLIC)
                    end, total = int(span[2])+1, int(span[3])
                    if end <= start or end > total:
                        raise Unchecked(NOT_PUBLIC)
                elif response.status != 200 or start:
                    raise Unchecked(NOT_PUBLIC)
                if total > remaining:
                    raise Unchecked("文件超过 2 GB，请用本地文件补查。")
                while block := response.read((64 if observe else 256) * 1024):
                    if dest.tell() + len(block) > remaining:
                        raise Unchecked("文件超过 2 GB，请用本地文件补查。")
                    if time.monotonic() > deadline or stopped():
                        raise Unchecked("读取已中断，可稍后补查。")
                    dest.write(block)
                    if observe:
                        duration=stream.get("duration")
                        if dest.tell()==len(block) and not duration and stream.get("vcodec")!="none":
                            from .quick_check import probe
                            dest.flush()
                            try:
                                _,duration=probe(path)
                            except (OSError,ValueError,subprocess.TimeoutExpired):
                                duration=None
                        observe(block,duration)
                if not dest.tell() or (end and end != dest.tell()):
                    raise Unchecked(NOT_PUBLIC)
                if not total or dest.tell() == total:
                    remaining -= dest.tell()
                    break
    return remaining


@contextmanager
def media_files(url, local=None, stopped=lambda: False, *, archive=True, sources=None, gate=None):
    if local is not None:
        yield [Path(local)]
        return
    with TemporaryDirectory(prefix="ug-repost-") as tmp:
        files = []
        try:
            if sources is None:
                sources = streams(*page(url), archive=True) if archive else streams(*page(url))
            remaining, deadline = MAX_BYTES, time.monotonic() + 1800
            if gate:
                transfer=Transfer(tmp,gate,len(sources)==2)
                files=transfer.download(tmp,sources,remaining,deadline,stopped)
            for i, source in enumerate([] if gate else sources):
                dest = Path(tmp) / f"media-{i}.bin"
                options = [source, *source.get("alternates", [])]
                for index, candidate in enumerate(options):
                    try:
                        remaining = read_stream(candidate, dest, remaining, deadline, stopped)
                        break
                    except (OSError, Unchecked):
                        if stopped() or time.monotonic() >= deadline or index == len(options)-1:
                            raise
                files.append(dest)
        except (Unchecked,PrefixHit):
            raise
        except PrivateDestination as exc:
            raise Unchecked(BLOCKED) from exc
        except HTTPError as exc:
            raise Unchecked(f"视频服务器返回 HTTP {exc.code}，未能完成读取。") from exc
        except (OSError, HTTPException) as exc:
            raise Unchecked("视频服务器连接失败或超时，请稍后重试。") from exc
        except Exception as exc:
            raise Unchecked("解析视频时出现异常，请核对链接或上传文件。") from exc
        yield files


def from_source(url, local=None, stopped=lambda: False):
    with media_files(url, local, stopped) as files:
        return fingerprint(*files)
