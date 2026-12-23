"""Single class-wide link registry. Only the host has access to names and exports."""
import argparse
from contextlib import closing
import csv
from datetime import datetime
from http.client import HTTPSConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
from pathlib import Path
import re
import secrets
import threading
import socket
import sqlite3
from urllib.parse import parse_qs, unquote_plus, urlsplit, urlunsplit
import webbrowser
from . import content_check, submissions, public_web, manual_review, review_media, library

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "outputs" / "registry.sqlite3"
BILI = {"bilibili.com", "www.bilibili.com", "m.bilibili.com"}
SHORT = {"b23.tv", "www.b23.tv"}
BV = r"[Bb][Vv][0-9A-Za-z]{10}"
INVALID = "请填写完整的视频链接，或输入 B 站 BV 号。"
LONG_URL = "无法识别这个短链接，请在浏览器打开后复制完整的 B 站视频地址。"


def expand_b23(path):
    # Ask only the fixed short-link host. Never follow an arbitrary Location.
    if not re.fullmatch(r"/[a-zA-Z0-9_-]{1,64}/?", path):
        raise ValueError(LONG_URL)
    try:
        with closing(HTTPSConnection("b23.tv", timeout=5)) as conn:
            conn._create_connection = public_web.connect
            conn.request("GET", path, headers={"User-Agent": "Mozilla/5.0"})
            with conn.getresponse() as response:
                if response.status in (301, 302, 303, 307, 308):
                    return response.getheader("Location", "")
    except (HTTPException, OSError):
        pass
    raise ValueError(LONG_URL)


def canonical(link):
    if not isinstance(link, str) or not 1 <= len(link) <= 4096:
        raise ValueError(INVALID)
    link = link.strip()
    if re.fullmatch(BV, link):
        link = "https://www.bilibili.com/video/" + link
    if re.match(r"^(?:(?:www\.|m\.)?bilibili\.com|b23\.tv)/", link, re.I):
        link = "https://" + link
    if re.search(r"[\s\\\x00-\x1f\x7f]", link):
        raise ValueError(INVALID)
    try:
        url = urlsplit(link)
        host = (url.hostname or "").rstrip(".").encode("idna").decode().lower()
        port = url.port
    except ValueError:
        raise ValueError(INVALID) from None
    if (url.scheme not in ("https", "http") or url.username is not None
            or "." not in host or len(host) > 253
            or any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                   for label in host.split("."))):
        raise ValueError(INVALID)
    if port is not None and port != (443 if url.scheme == "https" else 80):
        host += f":{port}"

    if host in SHORT:
        target = urlsplit(expand_b23(url.path))
        if target.hostname not in BILI or target.scheme not in ("", "https", "http"):
            raise ValueError(LONG_URL)
        # Some shares put the part number on the short URL itself.
        if "p" not in parse_qs(target.query, keep_blank_values=True):
            target = target._replace(query=target.query + "&" + url.query)
        url, host = target, target.hostname

    match = re.fullmatch(rf"/video/({BV}|av[0-9]+)/?", url.path)
    if host in BILI and match:
        video = match[1]
        if video[:2].lower() == "bv":
            video = "BV" + video[2:]
        parts = parse_qs(url.query, keep_blank_values=True).get("p", ["1"])
        if len(parts) != 1 or not re.fullmatch("[0-9]{1,6}", parts[0]) or int(parts[0]) < 1:
            raise ValueError("分集编号无效，请重新复制视频链接。")
        part = int(parts[0])
        return f"https://www.bilibili.com/video/{video}" + (f"?p={part}" if part > 1 else "")

    # Preserve unfamiliar video identifiers for the background extractor.
    if url.path in ("", "/") and not (url.query or url.fragment):
        raise ValueError("这是网站首页，请粘贴具体的视频链接。")
    params = []
    for item in url.query.split("&"):
        key = unquote_plus(item.partition("=")[0]).lower()
        if item and not key.startswith("utm_") and key not in {"fbclid", "gclid", "spm_id_from"}:
            params.append(item)
    return urlunsplit((url.scheme, host, url.path or "/", "&".join(params), url.fragment))


def setup(db):
    db.parent.mkdir(exist_ok=True, parents=True)
    with closing(sqlite3.connect(db)) as conn, conn:
        # Long fingerprint scans must not block a new student's registration.
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("""CREATE TABLE IF NOT EXISTS links (
            url TEXT PRIMARY KEY, name TEXT, submitted_at TEXT
        )""")
        # The project's existing fetch command saves part 1 as inputs/BV....mp4.
        workspace = library.workspace(db,ROOT)
        for file in (workspace / "inputs").glob("BV*.mp4"):
            if file.is_file() and re.fullmatch(BV, file.stem):
                conn.execute("INSERT INTO links(url) VALUES (?) ON CONFLICT(url) DO NOTHING",
                             (canonical(file.stem),))
        content_check.migrate(conn)
        submissions.migrate(conn)
        manual_review.migrate(conn)
        library.migrate(conn,workspace)


def submit(db, link, name="", browser=None):
    url = canonical(link)
    name = submissions.student_name(name)
    now = datetime.now().astimezone().isoformat(timespec="seconds")
    # One atomic write: simultaneous submissions cannot overwrite the first name.
    with closing(sqlite3.connect(db, timeout=10)) as conn, conn:
        row = conn.execute("""INSERT INTO links(url, name, submitted_at)
                              VALUES (?, ?, ?) ON CONFLICT(url) DO NOTHING""",
                           (url, name, now))
        if row.rowcount:
            conn.execute("INSERT INTO checks(url) VALUES (?)", (url,))
            submissions.own(conn, url, browser)
            return conn.execute("SELECT ticket FROM checks WHERE url=?", (url,)).fetchone()[0]
        if conn.execute("SELECT 1 FROM checks WHERE url=? AND state='deleted'",(url,)).fetchone():
            raise ValueError("该链接已删除，可由老师在资源库的回收站恢复。")
        return None


def register(db, link, name=""):
    return submit(db, link, name) is not None


def export_csv(db, dest):
    with closing(sqlite3.connect(db)) as conn:
        rows = conn.execute("""SELECT l.url,name,submitted_at,state,k.related,detail,
                                (SELECT filename FROM uploads u WHERE u.url=l.url ORDER BY rowid DESC LIMIT 1),
                                (SELECT file_id FROM uploads u WHERE u.url=l.url ORDER BY rowid DESC LIMIT 1),
                                m.action,m.intervals,m.note,m.created FROM links l JOIN checks k USING(url)
                                LEFT JOIN latest_review m ON m.url=l.url WHERE k.state!='deleted' ORDER BY l.rowid""").fetchall()
    for copies in (False, True):
        group = [r for r in rows if (r[3] == "duplicate") == copies]
        if not group and copies:
            continue
        file = dest.with_name("转载明细_" + dest.name) if copies else dest
        with file.open("x", newline="", encoding="utf-8-sig") as f:
            writer = csv.writer(f)
            writer.writerow(["视频链接", "姓名", "提交时间", "内容查重", "匹配的登记链接", "依据或原因",
                             "原文件名", "上传视频目录中的文件名", "人工结论", "重复区间（新提交视频）",
                             "审核备注", "审核时间"])
            for url, name, date, state, related, detail, filename, file_id, action, ranges, note, created in group:
                if name and name.startswith(("=", "+", "-", "@")):
                    name = "'" + name
                if filename and filename.startswith(("=", "+", "-", "@")):
                    filename = "'" + filename
                if note and note.startswith(("=", "+", "-", "@")):
                    note = "'" + note
                writer.writerow([url, name, date or "已有本机视频", content_check.LABELS[state],
                                 related, detail, filename, file_id, manual_review.LABELS.get(action),
                                 manual_review.display_ranges(ranges), note, created])


ASSETS = {
    "/library": ("library.html", "text/html"),
    "/library.css": ("library.css", "text/css"),
    "/library.js": ("library.js", "text/javascript"),
    "/": ("registry.html", "text/html"),
    "/registry.css": ("registry.css", "text/css"),
    "/registry.js": ("registry.js", "text/javascript"),
    "/part.svg": ("part.svg", "image/svg+xml"),
    "/review": ("review.html", "text/html"),
    "/review.css": ("review.css", "text/css"),
    "/review.js": ("review.js", "text/javascript"),
}


class Registration(BaseHTTPRequestHandler):
    def local(self):
        return self.client_address[0] == "127.0.0.1" and self.headers.get("Host", "") in {
            f"{host}:{self.server.server_port}" for host in ("127.0.0.1", "localhost")
        }

    def browser(self):
        cookie = re.search(r"(?:^|;\s*)ug_device=([0-9a-f]{48})(?:;|$)", self.headers.get("Cookie", ""))
        if cookie:
            return cookie[1]
        if not hasattr(self, "new_cookie"):
            self.new_cookie = secrets.token_hex(24)
        return self.new_cookie

    def respond(self, code, data, mime="application/json"):
        if isinstance(data, dict):
            data = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        if hasattr(self, "new_cookie"):
            self.send_header("Set-Cookie", f"ug_device={self.new_cookie}; Path=/; Max-Age=31536000; HttpOnly; SameSite=Strict")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; media-src 'self' blob:; frame-ancestors 'none'; form-action 'none'; base-uri 'none'")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path.startswith(("/library","/api/library")):
            if not self.local():
                return self.respond(403, {"error":"仅限登记电脑访问。"})
            if self.path == "/api/library":
                data = library.listing(self.server.db,self.server.archive.root)
                data["reviewOnline"] = getattr(self.server.archive,"review_online",False)
                return self.respond(200,data)
            video = re.fullmatch(r"/api/library/(UG[0-9]{6,18}|BV[A-Za-z0-9]{10})\.mp4",self.path)
            if video:
                root = self.server.archive.root
                file = library.source_path(root,video[1])
                with closing(sqlite3.connect(self.server.db)) as c:
                    row = c.execute("""SELECT state FROM resources JOIN checks USING(url)
                              WHERE code=? AND job='ready'""",(video[1],)).fetchone()
                if not row or row[0] not in library.ELIGIBLE or file.is_symlink() or file.parent.is_symlink():
                    return self.respond(404,{})
                return review_media.serve(self,file)
        if self.path.startswith(("/review", "/api/review")) and not self.local():
            return self.respond(403, {"error": "请在登记电脑上进行人工审核。"})
        if self.path == "/api/reviews":
            return self.respond(200, manual_review.pairs(self.server.db))
        media = re.fullmatch(r"/api/review-media/([0-9]{1,15})/([ab])/(preview\.mp4|(?:10|30|50|70|90)\.jpg)", self.path)
        if media:
            pair = manual_review.tickets(self.server.db, int(media[1]))
            if not pair:
                return self.respond(404, {})
            folder = review_media.cache(self.server.db, pair[media[2] == "b"])
            return review_media.serve(self, folder / media[3])
        results = re.fullmatch(r"/api/results(?:\?page=([0-9]{1,8}))?", self.path)
        if results:
            return self.respond(200, submissions.history(self.server.db, self.browser(),
                                                          self.local(), int(results[1] or 1)))
        match = re.fullmatch(r"/api/check/([0-9a-f]{32})", self.path)
        if match:
            status = content_check.state_for(self.server.db, match[1])
            return self.respond(200 if status else 404, status or {})
        item = ASSETS.get(self.path.partition("?")[0])
        if not item:
            return self.respond(404, {})
        file, mime = item
        if file == "registry.html":
            self.browser()
        self.respond(200, (ROOT / "web" / file).read_bytes(), mime)

    def upload(self, length):
        if self.headers.get("Origin") != "http://" + self.headers.get("Host", ""):
            return self.respond(403, {"error": "请从登记页上传。"})
        if not re.fullmatch("[0-9]{1,10}", length) or self.headers.get("Transfer-Encoding"):
            return self.respond(400, {"error": "请先选择视频。"})
        if not 0 < int(length) <= submissions.MAX_BYTES:
            return self.respond(413, {"error": "单个视频须在 2 GB 以内，且不能为空。"})
        if not self.server.upload_slots.acquire(blocking=False):
            return self.respond(503, {"error": "上传人数较多，请稍后再试。"})
        try:
            self.connection.settimeout(90)
            # Drain small requests even when their metadata is rejected, so
            # Windows can deliver the error. Stream large files directly.
            size = int(length)
            stream = io.BytesIO(self.rfile.read(size)) if size <= 2097152 else self.rfile
            ticket = submissions.accept_upload(self.server.db, stream, size, self.headers,
                                               self.browser(), self.local())
        except ValueError as exc:
            return self.respond(400, {"error": str(exc)})
        except (sqlite3.Error, OSError):
            return self.respond(503, {"error": "上传失败，请检查网络和可用磁盘空间。"})
        finally:
            self.server.upload_slots.release()
        self.server.worker.wake.set()
        self.respond(201, {"ticket": ticket})

    def do_POST(self):
        # Consume bounded POST bodies even for a denied origin. With unread
        # bytes Windows can reset the socket before delivering the 403 response.
        length = self.headers.get("Content-Length", "")
        if self.path == "/api/uploads":
            return self.upload(length)
        if not re.fullmatch("[0-9]{1,5}", length) or not 0 < int(length) <= 16384:
            return self.respond(413, {"error": "请一次提交一条视频链接。"})
        payload = self.rfile.read(int(length))
        if self.path not in ("/api/links", "/api/reviews", "/api/review-media","/api/library"):
            return self.respond(404, {})
        origin = self.headers.get("Origin")
        if not origin or origin != "http://" + self.headers.get("Host", ""):
            return self.respond(403, {"error": "请从登记页提交。"})
        if self.headers.get_content_type() != "application/json":
            return self.respond(415, {"error": "请从登记页提交。"})
        try:
            body = json.loads(payload.decode())
            if not isinstance(body, dict):
                return self.respond(400, {"error": INVALID})
            if self.path=="/api/library":
                if not self.local():
                    return self.respond(403, {"error":"仅限登记电脑操作。"})
                result=library.command(self.server.archive,body)
                self.server.worker.wake.set()
                return self.respond(200,result)
            if self.path.startswith("/api/review"):
                if not self.local():
                    return self.respond(403, {"error": "仅限登记电脑操作。"})
                if self.path == "/api/reviews":
                    pair = manual_review.record(self.server.db, body)
                    self.server.archive.wake.set()
                    for key in pair:
                        self.server.previews.discard(key)
                    return self.respond(200, {"saved": True})
                if type(body.get("id")) is not int or not 0 < body["id"] < 2**63:
                    raise ValueError("未找到记录。")
                pair = manual_review.tickets(self.server.db, body["id"])
                if not pair:
                    return self.respond(409, {"error": "这条记录已处理，请刷新。"})
                states = [self.server.previews.request(key, body.get("retry") is True) for key in pair]
                return self.respond(200, {"states": states, "offset": review_media.time_offset(self.server.db, *pair)})
            ticket = submit(self.server.db, body.get("url"), body.get("name"), self.browser())
        except manual_review.Conflict as e:
            return self.respond(409, {"error": str(e)})
        except (UnicodeError, json.JSONDecodeError, RecursionError):
            return self.respond(400, {"error": INVALID})
        except ValueError as e:
            return self.respond(400, {"error": str(e)})
        except sqlite3.Error:
            return self.respond(503, {"error": "暂时无法保存，请稍后重试或联系老师。"})
        if ticket:
            self.server.worker.wake.set()
            return self.respond(201, {"added": True, "ticket": ticket})
        self.respond(200, {"added": False})

    def log_message(self, *args):
        pass


class RegistryServer(ThreadingHTTPServer):
    request_queue_size = 64

    def __init__(self, address, db=DB):
        self.db = db
        setup(db)
        self.archive = library.Archiver(db,ROOT)
        self.previews = review_media.Previews(db, self.archive.root)
        self.worker = content_check.Worker(db, self.archive.root, self.previews)
        self.upload_slots = threading.BoundedSemaphore(3)
        super().__init__(address, Registration)

    def get_request(self):
        conn, addr = super().get_request()
        conn.settimeout(15)
        return conn, addr


def main():
    parser = argparse.ArgumentParser(description="UG-LLM 视频链接登记")
    parser.add_argument("--port", type=int, default=8766)
    parser.add_argument("--lan", action="store_true", help="向局域网开放登记页")
    parser.add_argument("--open", action="store_true", help="打开本机登记页")
    parser.add_argument("--export", action="store_true", help="在本机导出 CSV 后退出")
    parser.add_argument("--attach", action="store_true", help="为已登记的链接指定本地视频补查")
    parser.add_argument("--retry", action="store_true", help="重新排队所有未核验的链接")
    args = parser.parse_args()
    if args.retry or args.attach:
        setup(DB)
        if args.retry:
            print("重新排队的链接数", content_check.retry(DB))
        if args.attach:
            try:
                url = canonical(input("粘贴登记表中的视频链接，按回车\n"))
                path = input("把对应视频文件拖到这里，按回车\n").strip().strip('"')
                content_check.attach(DB, url, path)
            except ValueError as exc:
                raise SystemExit(str(exc)) from None
        print("已排队。请保持登记服务开启，完成后重新导出登记表。")
        return
    if args.export:
        setup(DB)
        dest = DB.parent / datetime.now().strftime("视频登记_%Y%m%d_%H%M%S_%f.csv")
        export_csv(DB, dest)
        print("已导出", dest)
        copies = dest.with_name("转载明细_" + dest.name)
        if copies.exists():
            print("已单独列出转载记录", copies)
        return
    with RegistryServer(("0.0.0.0" if args.lan else "127.0.0.1", args.port)) as server:
        local = f"http://127.0.0.1:{server.server_port}/"
        print("本机登记页", local)
        if args.lan:
            print("已开放局域网登记，请仅在可信网络使用。把与学生同一网络的地址发给他们。")
            try:
                ips = sorted(set(socket.gethostbyname_ex(socket.gethostname())[2]))
            except OSError:
                ips = []
            for ip in ips:
                if not ip.startswith(("127.", "169.254.")):
                    print(f"  http://{ip}:{server.server_port}/")
            if not ips or all(ip.startswith(("127.", "169.254.")) for ip in ips):
                print(f"  http://<本机局域网IP>:{server.server_port}/")
        print("保持此窗口开启。按 Ctrl+C 停止登记。", flush=True)
        server.worker.start()
        server.archive.start()
        if args.open:
            webbrowser.open(local)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("正在停止查重并清理临时文件，请稍候。")
        finally:
            server.archive.stop()
            server.worker.stop()


if __name__ == "__main__":
    main()
