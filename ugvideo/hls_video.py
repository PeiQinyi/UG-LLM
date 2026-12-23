"""Read finite, unprotected HLS video playlists into a temporary local stream."""
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from itertools import islice
import re
from time import monotonic
from urllib.error import HTTPError
from urllib.parse import urljoin
from urllib.request import Request

from .public_web import media_opener, media_allowed, PrivateDestination
from .video_match import MAX_SECONDS, Unchecked

MAX_PLAYLIST = 2 * 1024**2
MAX_SEGMENT = 16 * 1024**2
SIZE_ERROR = "文件超过 2 GB，请上传视频补查。"
INVALID = "视频分片清单不完整或格式不支持。"


def playlist(text, base):
    lines = [s.strip() for s in text.splitlines() if s.strip()]
    if not lines or lines[0] != "#EXTM3U":
        raise Unchecked(INVALID)
    if any(s.startswith(("#EXT-X-KEY:", "#EXT-X-SESSION-KEY:"))
           and not re.search(r"[:,]METHOD=NONE(?:,|$)", s) for s in lines):
        raise Unchecked("视频分片受保护，无法直接查重。")
    if "#EXT-X-ENDLIST" not in lines:
        raise Unchecked("没有找到完整的点播视频，暂不处理直播。")
    parts = []
    duration, size, offset, last_end = 0, None, 0, 0
    for s in lines:
        if s.startswith("#EXTINF:"):
            duration += float(s.partition(":")[2].split(",")[0])
            if duration > MAX_SECONDS + 1:
                raise Unchecked("视频超过 2 小时，未完成内容比对。")
        elif s.startswith("#EXT-X-MAP:"):
            match = re.search(r'[:,]URI="([^"]+)"', s)
            if not match or "BYTERANGE=" in s:
                raise Unchecked(INVALID)
            parts.append((urljoin(base, match[1]), None))
        elif s.startswith("#EXT-X-BYTERANGE:"):
            length, _, start = s.partition(":")[2].partition("@")
            size, offset = int(length), int(start) if start else last_end
            if not 0 < size <= MAX_SEGMENT or offset < 0:
                raise Unchecked(INVALID)
        elif not s.startswith("#"):
            span = None if size is None else (offset, offset + size - 1)
            parts.append((urljoin(base, s), span))
            last_end = 0 if span is None else span[1] + 1
            size = None
            if len(parts) > 10000:
                raise Unchecked(INVALID)
    if not parts or not duration or not all(media_allowed(u) for u, _ in parts):
        raise Unchecked(INVALID)
    return parts


def read_hls(url, headers, dest, remaining, deadline, stopped, *, observe=None):
    def check():
        if stopped() or monotonic() > deadline:
            raise Unchecked("读取已中断，可稍后重试。")

    check()
    with media_opener().open(Request(url, headers=headers), timeout=20) as response:
        raw = response.read(MAX_PLAYLIST + 1)
        if len(raw) > MAX_PLAYLIST:
            raise Unchecked(INVALID)
        try:
            body=raw.decode("utf-8-sig")
            entries = playlist(body, response.geturl())
            duration=sum(float(s.strip().partition(":")[2].split(",")[0])
                         for s in body.splitlines() if s.strip().startswith("#EXTINF:"))
        except ValueError as exc:
            raise Unchecked(INVALID) from exc

    def fetch(entry):
        part_url, span = entry
        part_headers = dict(headers)
        if span is not None:
            part_headers["Range"] = f"bytes={span[0]}-{span[1]}"
        for attempt in range(3):
            check()
            try:
                with media_opener().open(Request(part_url, headers=part_headers), timeout=18) as r:
                    length = int(r.headers.get("Content-Length", 0))
                    if length > MAX_SEGMENT or r.headers.get_content_type() in (
                            "text/html", "application/json", "application/vnd.apple.mpegurl"):
                        raise Unchecked(INVALID)
                    if span is not None:
                        expected = f"bytes {span[0]}-{span[1]}/"
                        if r.status != 206 or not r.headers.get("Content-Range", "").startswith(expected):
                            raise Unchecked(INVALID)
                        length = span[1] - span[0] + 1
                    elif r.status != 200:
                        raise Unchecked(INVALID)
                    data = r.read(MAX_SEGMENT + 1)
                    if len(data) > MAX_SEGMENT:
                        raise Unchecked(INVALID)
                    if not data or (length and length != len(data)):
                        raise OSError("Incomplete segment")
                    return data
            except PrivateDestination:
                raise
            except HTTPError as exc:
                if exc.code < 500 or attempt == 2:
                    raise
            except OSError:
                if attempt == 2:
                    raise Unchecked("未能读完全部视频分片，请稍后重试。") from None

    # Limit the number of buffered segments, and always write in playback order.
    parts = iter(entries)
    with dest.open("wb") as out, ThreadPoolExecutor(max_workers=8) as pool:
        futures = deque(pool.submit(fetch, part) for part in islice(parts, 2 if observe else 8))
        while futures:
            check()
            data = futures.popleft().result()
            remaining -= len(data)
            if remaining < 0:
                raise Unchecked(SIZE_ERROR)
            out.write(data)
            if observe:
                observe(data,duration)
            part = next(parts, None)
            if part:
                futures.append(pool.submit(fetch, part))
    return remaining
