"""Local, seekable review evidence. Never serve a path supplied by a browser."""
from contextlib import closing
from functools import lru_cache
from hashlib import file_digest
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
from tempfile import TemporaryDirectory
import threading
from urllib.parse import urlsplit

SAMPLES = (10, 30, 50, 70, 90)


def cache(db, ticket):
    if not re.fullmatch("[a-f0-9]{32}", ticket):
        raise ValueError("无效的记录")
    return db.parent / "审核预览" / ticket


def input_args(path):
    return ["-protocol_whitelist", "file,pipe", "-format_whitelist",
            "mov,matroska,webm,flv,avi,mpegts,mpeg,aac,mp3,wav", "-threads", "2", "-i", str(path)]


def generate(db, ticket, files, seconds):
    from .video_match import ffmpeg, MAX_SECONDS
    target = cache(db, ticket)
    if (target / "preview.mp4").exists():
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(target.parent).free < 1024**3:
        raise ValueError("磁盘空间不足")
    cmd = [ffmpeg(), "-nostdin", "-hide_banner", "-loglevel", "error"]
    with TemporaryDirectory(dir=target.parent, prefix="working-") as tmp:
        out = Path(tmp) / "preview.mp4"
        args = [arg for file in files for arg in input_args(file)]
        audio = "1:a:0?" if len(files) > 1 else "0:a:0?"
        probe = subprocess.run([cmd[0], "-hide_banner", "-nostdin", *args],
                               capture_output=True, timeout=25).stderr.decode(errors="replace")
        codec = (["-c:v", "copy"] if re.search(r"Video: h264 .*yuv420p[,( ]", probe)
                 else ["-c:v", "libx264", "-preset", "veryfast", "-crf", "19", "-pix_fmt", "yuv420p",
                       "-vf", "scale='min(960,iw)':-2:force_divisible_by=2,pad=ceil(iw/2)*2:ceil(ih/2)*2"])
        acodec = ["-c:a", "copy"] if "Audio: aac (LC)" in probe else ["-c:a", "aac", "-ac", "2", "-b:a", "112k"]
        subprocess.run([*cmd, *args, "-map", "0:v:0", "-map", audio, "-sn", "-dn",
                        "-map_metadata", "-1", "-map_chapters", "-1", *codec, *acodec,
                        "-t", str(MAX_SECONDS), "-threads", "3", "-movflags", "+faststart", str(out)],
                       capture_output=True, check=True, timeout=1200)
        for pct in SAMPLES:
            shot = Path(tmp) / f"{pct}.jpg"
            t = max(0, min(seconds * pct / 100, seconds - .7))
            subprocess.run([*cmd, "-ss", str(t), "-i", str(out), "-frames:v", "1", "-vf",
                            "scale=400:-2", "-q:v", "3", str(shot)], capture_output=True,
                           timeout=40, check=True)
            if not shot.is_file():
                raise ValueError("缺少截图")
        target.mkdir(exist_ok=True)
        for pct in SAMPLES:
            (Path(tmp) / f"{pct}.jpg").replace(target / f"{pct}.jpg")
        out.replace(target / out.name)


def prepare(db, root, ticket, stopped=lambda: False):
    from .source_media import media_files
    from .video_match import fingerprint, compare, Print
    with closing(sqlite3.connect(db)) as c:
        row = c.execute("""SELECT k.url, f.seconds,f.digest,
                (SELECT file_id FROM uploads WHERE url=k.url ORDER BY rowid DESC LIMIT 1),
                (SELECT code FROM resources WHERE url=k.url AND job='ready')
                FROM checks k JOIN fingerprints f USING(url) WHERE ticket=?""", (ticket,)).fetchone()
    if not row:
        raise ValueError("没有可用的比对记录")
    url, seconds, digest, uploaded, archived = row
    local = None
    staged = cache(db,ticket)/"source.mp4"
    if staged.is_file() and not any(p.is_symlink() for p in (staged,staged.parent,staged.parent.parent)):
        local = staged
    if archived:
        from .library import source_path
        path = source_path(root,archived)
        if path.is_file() and not path.is_symlink():
            local = path
    if local is None and uploaded:
        if Path(uploaded).name != uploaded:
            raise ValueError("上传记录无效")
        local = db.parent / "上传视频" / uploaded
    elif local is None and url.startswith("https://www.bilibili.com/video/BV") and not urlsplit(url).query:
        candidate = root / "inputs" / (urlsplit(url).path.split("/")[-1] + ".mp4")
        if candidate.is_file() and not candidate.is_symlink():
            local = candidate
    with media_files(url, local, stopped) as files:
        actual = ""
        for path in files:
            with path.open("rb") as fp:
                actual += file_digest(fp, "sha256").hexdigest()
        if actual != digest:
            with closing(sqlite3.connect(db)) as c:
                stored = c.execute("SELECT digest,picture,sound FROM fingerprints WHERE url=?", (url,)).fetchone()
            match = compare(Print.unpack(*stored), fingerprint(*files))
            if not match or match.state != "duplicate":
                raise ValueError("重新取得的视频与原指纹不一致")
        generate(db, ticket, files, seconds)


@lru_cache(maxsize=64)
def time_offset(db, first, second):
    from .video_match import Print, FPS, aligned_features
    with closing(sqlite3.connect(db)) as c:
        pair = [Print.unpack(*c.execute("""SELECT digest,picture,sound FROM fingerprints
                      JOIN checks USING(url) WHERE ticket=?""", (t,)).fetchone())
                for t in (first, second)]
    return aligned_features(*pair)[2] / FPS


def needed(db, ticket):
    with closing(sqlite3.connect(db)) as c:
        return c.execute("""SELECT 1 FROM checks c WHERE c.state='review'
            AND (c.ticket=? OR c.related=(SELECT url FROM checks WHERE ticket=?)) LIMIT 1""",
                         (ticket, ticket)).fetchone() is not None


class Previews:
    def __init__(self, db, root):
        self.db, self.root = db, root
        self.lock = threading.Lock()
        self.busy, self.errors = set(), set()
        self.slots = threading.BoundedSemaphore(2)

    def discard(self, ticket):
        with self.lock:
            if ticket in self.busy or needed(self.db, ticket):
                return
            self.errors.discard(ticket)
            folder = cache(self.db, ticket)
            # Never touch original uploads. Delete only our derived assets.
            names = ['preview.mp4', *(f'{pct}.jpg' for pct in SAMPLES)]
            if folder.is_symlink() or folder.parent.is_symlink():
                return
            with closing(sqlite3.connect(self.db)) as c:
                if c.execute("SELECT 1 FROM checks WHERE ticket=? AND state='duplicate'", (ticket,)).fetchone():
                    names.append("source.mp4")
            for name in names:
                try:
                    (folder / name).unlink(missing_ok=True)
                except OSError:
                    pass
            try:
                folder.rmdir()
            except OSError:
                pass

    def _build(self, ticket, source=None):
        try:
            with self.slots:
                if needed(self.db, ticket):
                    if source:
                        generate(self.db, ticket, *source)
                    else:
                        prepare(self.db, self.root, ticket)
        except Exception:
            with self.lock:
                self.errors.add(ticket)
        finally:
            with self.lock:
                self.busy.discard(ticket)
            self.discard(ticket)

    def request(self, ticket, retry=False):
        with self.lock:
            if (cache(self.db, ticket) / "preview.mp4").exists():
                return "ready"
            if ticket in self.busy:
                return "loading"
            if ticket in self.errors and not retry:
                return "error"
            self.errors.discard(ticket)
            self.busy.add(ticket)
        threading.Thread(target=self._build, args=(ticket,), daemon=True).start()
        return "loading"

    def retain(self, url, files, seconds):
        with closing(sqlite3.connect(self.db)) as c:
            row = c.execute("""SELECT b.ticket,a.ticket FROM checks b JOIN checks a
                       ON b.related=a.url WHERE b.url=? AND b.state='review'""", (url,)).fetchone()
        if row:
            ticket, ref = row
            with self.lock:
                if ticket in self.busy:
                    return
                self.busy.add(ticket)
            self.request(ref)
            self._build(ticket, (files, seconds))


def serve(handler, path):
    """Support byte ranges so both players can seek without loading entire files."""
    try:
        stream = path.open("rb")
    except OSError:
        return handler.respond(404, {})
    with stream:
        size = stream.seek(0, 2)
        start, end = 0, size - 1
        requested = handler.headers.get("Range")
        if requested:
            match = re.fullmatch(r"bytes=(\d{0,18})-(\d{0,18})", requested)
            if match and match[1]:
                start = int(match[1])
                if match[2]:
                    end = min(end, int(match[2]))
            elif match and match[2]:
                start = max(0, size-int(match[2]))
            else:
                start = size
            if start > end:
                handler.send_response(416)
                handler.send_header("Content-Range", f"bytes */{size}")
                handler.send_header("Content-Length", "0")
                handler.end_headers()
                return
        handler.send_response(206 if requested else 200)
        handler.send_header("Accept-Ranges", "bytes")
        if requested:
            handler.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        handler.send_header("Content-Type", "video/mp4" if path.suffix == ".mp4" else "image/jpeg")
        handler.send_header("Content-Length", str(end-start+1))
        handler.send_header("Cache-Control", "private, no-store")
        handler.send_header("Cross-Origin-Resource-Policy", "same-origin")
        handler.end_headers()
        stream.seek(start)
        remaining = end-start+1
        try:
            while remaining > 0:
                data = stream.read(min(remaining, 128*1024))
                if not data:
                    break
                handler.wfile.write(data)
                remaining -= len(data)
        except (ConnectionError, TimeoutError):
            pass
