"""Network-free tests of site selection, address checks and HLS assembly."""
from email.message import Message
from io import BytesIO
from pathlib import Path
import socket
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from ugvideo import source_media as media, public_web as web, hls_video as hls, registry
from ugvideo.video_match import Unchecked


class PublicMediaTests(unittest.TestCase):
    def test_new_site_is_submitted_to_extractor(self):
        page = "https://courses.example.org/lesson/82"
        public = "https://other-cdn.example.net/clips/82.mp4"
        with patch.object(media, "extractor_class") as reader:
            extractor = reader.return_value.return_value.__enter__.return_value
            extractor.extract_info.return_value = {"url": public, "duration": 45}
            chosen = media.streams(*media.page(page))
            extractor.extract_info.assert_called_once_with(page, ie_key=None, download=False, process=False)
            self.assertEqual(chosen[0]["url"], public)
        self.assertEqual(media.page("https://www.huya.com/video/play/1106248064.html")[0], None)
        self.assertEqual(registry.canonical("https://www.bilibili.com/bangumi/play/ep1234"),
                         "https://www.bilibili.com/bangumi/play/ep1234")

    def test_single_embed_and_multiple_entries(self):
        reader = Mock()
        page = "https://courses.example.org/v/1"
        child = {"_type": "url", "url": "https://embed.example.net/video/553"}
        reader.extract_info.side_effect = [{"_type": "playlist", "entries": [child]}, {"id": "553"}]
        self.assertEqual(media.extract(reader, None, page)["id"], "553")
        reader.extract_info.side_effect = None
        reader.extract_info.return_value = {"_type": "playlist", "entries": [child, child]}
        with self.assertRaisesRegex(Unchecked, "多个"):
            media.extract(reader, None, page)

    def test_non_public_targets_never_connect(self):
        for url in ("http://localhost/private", "http://169.254.169.254/data", "file:///tmp/video",
                    "http://[::1]/data", "http://[::ffff:127.0.0.1]/", "https://192.168.0.1/v",
                    "http://10.0.0.2/v", "https://example.org:3000/v", "http://user@example.org/v"):
            self.assertFalse(web.media_allowed(url))
        answers = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443))
                   for ip in ("1.1.1.1", "127.0.0.1")]
        with patch.object(socket, "getaddrinfo", return_value=answers), patch.object(socket, "socket") as sock:
            with self.assertRaises(web.PrivateDestination):
                web.connect(("example.org", 443), 2)
            sock.assert_not_called()

    def test_refuse_protected_live_and_private_playlists(self):
        base = "https://cdn.example.org/a/index.m3u8"
        for body in ("#EXT-X-KEY:METHOD=AES-128\n#EXTINF:2,\na.ts\n#EXT-X-ENDLIST",
                     "#EXTINF:1,\nhttp://127.0.0.1/f\n#EXT-X-ENDLIST",
                     "#EXTINF:3,\npart.ts", "#EXTINF:7500,\na.ts\n#EXT-X-ENDLIST"):
            with self.assertRaises(Unchecked):
                hls.playlist("#EXTM3U\n" + body, base)
        self.assertEqual(hls.playlist("#EXTM3U\n#EXTINF:4,\n#EXT-X-BYTERANGE:64@2\n"
                                      "seg.ts\n#EXT-X-ENDLIST", base),
                         [("https://cdn.example.org/a/seg.ts", (2, 65))])

    def test_streamed_hls_stays_in_order(self):
        playlist = b"#EXTM3U\n#EXTINF:3,\n01.ts\n#EXTINF:3,\n02.ts\n#EXT-X-ENDLIST"
        base = "https://cdn.example.org/video/playlist.m3u8"

        def get(req, timeout):
            data = {base: playlist, "https://cdn.example.org/video/01.ts": b"first",
                    "https://cdn.example.org/video/02.ts": b"second"}[req.full_url]
            if req.full_url.endswith("01.ts"):
                time.sleep(.02)
            obj = BytesIO(data)
            obj.status, obj.headers = 200, Message()
            obj.headers["Content-Length"] = str(len(data))
            obj.headers["Content-Type"] = "text/vnd.qt.linguist"
            obj.geturl = lambda: req.full_url
            return obj

        with tempfile.TemporaryDirectory() as tmp, patch.object(hls, "media_opener") as opener:
            opener.return_value.open.side_effect = get
            dest = Path(tmp) / "sample.ts"
            stream = {"url": base, "protocol": "m3u8_native"}
            left = media.read_stream(stream, dest, 100, time.monotonic()+5, lambda: False)
            self.assertEqual(dest.read_bytes(), b"firstsecond")
            self.assertEqual(left, 89)
            with self.assertRaisesRegex(Unchecked, "2 GB"):
                media.read_stream(stream, dest, 8, time.monotonic()+5, lambda: False)


if __name__ == "__main__":
    unittest.main()
