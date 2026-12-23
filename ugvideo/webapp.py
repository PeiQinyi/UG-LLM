"""Small loopback-only review app. Media seeking uses HTTP byte ranges."""

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import re
import subprocess
import sys
import threading
from urllib.parse import parse_qs, urlsplit
from . import review, worker, template, local_frames
from .io import records

# Windows file associations may report JavaScript as text/plain, which
# browsers correctly refuse to execute with X-Content-Type-Options: nosniff.
WEB_TYPES = {".html": "text/html", ".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml"}

guard = threading.Lock()
running = None


def submit(names):
    global running
    if not isinstance(names, list) or not 1 <= len(names) <= 100 or len(set(names)) != len(names):
        raise ValueError("请选择 1 到 100 个不同的视频")
    for n in names:
        review.source(n)
    with guard:
        if (running and running.is_alive()) or worker.status().get("running"):
            raise review.Conflict("已有任务运行中")
        worker.remote_settings()

        def extract():
            try:
                worker.execute(names)
            except (OSError, ValueError, review.Conflict, subprocess.CalledProcessError) as e:
                print("Batch failed", e, file=sys.stderr, flush=True)

        running = threading.Thread(target=extract)
        running.start()
    return {"started": names}


def bounds(spec, length):
    if not spec:
        return 0, length
    m = re.fullmatch(r"bytes=(\d*)-(\d*)", spec)
    if not m or not any(m.groups()):
        raise ValueError("无效的字节区间")
    left, right = m.groups()
    a = int(left) if left else max(0, length - int(right))
    b = min(length, int(right) + 1) if left and right else length
    if a >= b:
        raise ValueError("无效的字节区间")
    return a, b


class Handler(BaseHTTPRequestHandler):
    def respond(self, content, mime="application/json; charset=utf-8", code=200, download=None):
        if not isinstance(content, bytes):
            content = json.dumps(content, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", mime)
        if download:
            self.send_header("Content-Disposition", f'attachment; filename="{download}"')
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(content)

    def end_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
        )
        super().end_headers()

    def media(self, path):
        size = path.stat().st_size
        spec = self.headers.get("Range")
        try:
            lo, hi = bounds(spec, size)
        except ValueError:
            self.send_response(416)
            self.send_header("Content-Range", f"bytes */{size}")
            self.end_headers()
            return
        self.send_response(206 if spec else 200)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(hi - lo))
        if spec:
            self.send_header("Content-Range", f"bytes {lo}-{hi - 1}/{size}")
        self.end_headers()
        if self.command == "HEAD":
            return
        with path.open("rb") as f:
            f.seek(lo)
            while lo < hi:
                buf = f.read(min(hi - lo, 256 * 1024))
                if not buf:
                    break
                self.wfile.write(buf)
                lo += len(buf)

    def get(self, path, q):
        if path in (
            "/",
            "/app.js",
            "/style.css",
            "/mark.svg",
            "/template.js",
            "/template.css",
            "/speech.js",
            "/speech.css",
        ):
            file = Path(__file__).resolve().parents[1] / "web" / ("index.html" if path == "/" else path[1:])
            return self.respond(file.read_bytes(), WEB_TYPES[file.suffix] + "; charset=utf-8")
        if path == "/api/videos":
            job = local_frames.status() if getattr(self.server,"test_library",False) else worker.status()
            return self.respond({"videos": review.catalog(), "job": job})
        if path == "/api/job":
            return self.respond(local_frames.status() if getattr(self.server,"test_library",False) else worker.status())
        if path == "/api/health":
            return self.respond({"app": "ug-video-review"})
        if path == "/api/template":
            return self.respond(template.workbook())
        name = review.valid(q.get("id", ""))
        root = review.folder(name)
        if review.library.access(name).get(name,True) is None:
            raise review.Conflict("该视频已移出资源库或正在重新审核。")
        if path == "/api/frames":
            review.source(name)
            return self.respond([{"id":r["id"],"t":r["t"],"signals":r.get("signals",[])}
                                for r in records(root/"frames.jsonl")])
        if path == "/api/video":
            return self.media(review.source(name))
        if path == "/api/frame":
            frame = q["f"]
            if not re.fullmatch(r"F\d{5,9}", frame):
                raise ValueError("无效帧号")
            return self.respond((root / "frames" / (frame + ".jpg")).read_bytes(), "image/jpeg")
        if path == "/api/data":
            return self.respond(review.bundle(name))
        if path == "/api/history":
            return self.respond(review.history(name, q["key"]))
        if path == "/api/search":
            return self.respond(review.find_frames(name, q["q"], q.get("zone", "all")))
        if path == "/api/export":
            lines = "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in review.approved(name))
            return self.respond(lines.encode(), "application/x-ndjson", download=name + ".approved.jsonl")
        if path == "/api/transcript":
            typ = q.get("type", "txt")
            if typ not in ("srt", "txt"):
                raise ValueError("无效的格式")
            return self.respond(
                (root / ("transcript." + typ)).read_bytes(),
                "text/plain; charset=utf-8",
                download=name + "." + typ,
            )
        raise FileNotFoundError("页面不存在")

    def post(self, path, host):
        if (
            self.headers.get("Origin") != "http://" + host
            or self.headers.get_content_type() != "application/json"
        ):
            return self.respond({"error": "仅支持同源请求"}, code=403)
        size = int(self.headers.get("Content-Length", "0"))
        if size < 1 or size > 32768:
            raise ValueError("请求长度不正确")
        body = json.loads(self.rfile.read(size))
        if not isinstance(body, dict):
            raise ValueError("格式不正确")
        if path == "/api/review":
            if review.library.access(review.valid(body["video"])).get(body["video"],True) is None:
                raise review.Conflict("该视频已移出资源库或正在重新审核。")
            return self.respond(
                review.decide(
                    body["video"],
                    body["id"],
                    body["decision"],
                    body["rev"],
                    body["evidence_hash"],
                    body.get("correction", ""),
                    body.get("note", ""),
                    "human",
                )
            )
        if path == "/api/scan" and getattr(self.server,"test_library",False):
            return self.respond(local_frames.submit(body["videos"]),code=202)
        if path == "/api/run":
            if getattr(self.server,"test_library",False):
                return self.respond({"error":"完整提取需要连接 GPU 工作节点。"},code=403)
            return self.respond(submit(body["videos"]), code=202)
        raise FileNotFoundError("接口不存在")

    def dispatch(self):
        try:
            host = self.headers.get("Host", "")
            if host not in [f"{n}:{self.server.server_port}" for n in ("127.0.0.1", "localhost")]:
                return self.respond({"error": "仅限本机"}, code=403)
            uri = urlsplit(self.path)
            if self.command == "POST":
                return self.post(uri.path, host)
            return self.get(uri.path, {k: v[0] for k, v in parse_qs(uri.query).items()})
        except (BrokenPipeError, ConnectionResetError):
            return
        except review.Conflict as exc:
            self.respond({"error": str(exc)}, code=409)
        except FileNotFoundError:
            self.respond({"error": "找不到本地数据，请检查处理进度"}, code=404)
        except (ValueError, TypeError, KeyError) as exc:
            self.respond({"error": str(exc)}, code=400)

    do_HEAD = do_GET = do_POST = dispatch


def serve(port):
    with ThreadingHTTPServer(("127.0.0.1", port), Handler) as server:
        print(f"http://127.0.0.1:{server.server_port}/", file=sys.stderr, flush=True)
        server.serve_forever()
