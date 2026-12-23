"""Browser history and bounded, streamed uploads for the registration service."""
from contextlib import closing
from datetime import datetime
from pathlib import Path
import re
import secrets
import shutil
import sqlite3
from urllib.parse import unquote

MAX_BYTES = 2 * 1024**3
PAGE_SIZE = 12
FORMATS = {".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi", ".flv"}


def migrate(c):
    c.execute("""CREATE TABLE IF NOT EXISTS submitters (
        url TEXT PRIMARY KEY REFERENCES links(url), browser TEXT NOT NULL)""")
    c.execute("CREATE INDEX IF NOT EXISTS browser_submissions ON submitters(browser)")
    c.execute("""CREATE TABLE IF NOT EXISTS uploads (
        file_id TEXT PRIMARY KEY, url TEXT NOT NULL REFERENCES links(url),
        filename TEXT NOT NULL, size INTEGER NOT NULL)""")
    c.execute("CREATE INDEX IF NOT EXISTS by_source ON uploads(url)")


def student_name(name):
    if name is None:
        return None
    if not isinstance(name, str) or len(name.strip()) > 40 or re.search(r"[\x00-\x1f\x7f]", name):
        raise ValueError("姓名最多 40 个字。")
    return name.strip() or None


def own(c, url, browser):
    if browser:
        c.execute("INSERT INTO submitters VALUES (?,?)", (url, browser))


def history(db, browser, local, page):
    # The same machine can review the entire class. A remote browser can only
    # retrieve its own records, without students' names or filesystem paths.
    with closing(sqlite3.connect(db)) as c:
        c.row_factory = sqlite3.Row
        c.execute("BEGIN")
        clause = " WHERE l.url NOT IN (SELECT url FROM checks WHERE state='deleted')"
        if not local:
            clause += " AND l.url IN (SELECT url FROM submitters WHERE browser=?)"
        params = () if local else (browser,)
        total = c.execute("SELECT count(*) FROM links l" + clause, params).fetchone()[0]
        pages = max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)
        page = max(1, min(page, pages))
        rows = c.execute("""SELECT l.rowid AS id, l.url, l.submitted_at, l.name, k.state, k.ticket,
                (SELECT action FROM latest_review WHERE url=l.url) AS manual,
                k.related, k.detail, COALESCE(f.seconds,r.duration) seconds, r.title,r.quick,
                (SELECT filename FROM uploads u WHERE u.url=l.url ORDER BY rowid DESC LIMIT 1) AS filename,
                (SELECT browser FROM submitters WHERE url=k.related) AS other_browser,
                (SELECT rowid FROM links WHERE url=k.related) AS other_id
                FROM links l JOIN checks k ON l.url=k.url JOIN resources r ON r.url=l.url
                LEFT JOIN fingerprints f ON f.url=l.url"""
                + clause + " ORDER BY l.rowid DESC LIMIT ? OFFSET ?",
                (*params, PAGE_SIZE, (page-1)*PAGE_SIZE))
        entries = []
        for row in rows:
            item = dict(row)
            related_owner = item.pop("other_browser")
            if not local:
                item.pop("name")
                if not browser or browser != related_owner:
                    item["related"] = item["other_id"] = None
            entries.append(item)
        count = c.execute("SELECT COUNT(*) FROM checks WHERE state='review'").fetchone()[0] if local else 0
        return {"items": entries, "total": total, "page": page, "pages": pages, "local": local, "reviews": count}


def check_header(block):
    return (block[4:8] in (b"ftyp", b"moov", b"mdat", b"wide", b"free")
            or block.startswith((b"\x1aE\xdf\xa3", b"FLV"))
            or (block.startswith(b"RIFF") and block[8:12] == b"AVI "))


def accept_upload(db, stream, size, headers, browser, local):
    name = student_name(unquote(headers.get("X-Student-Name", "")))
    ticket = headers.get("X-Check-Ticket", "")
    filename = unquote(headers.get("X-File-Name", "")).strip()
    if (not 1 <= len(filename) <= 240 or re.search(r"[/\\:\x00-\x1f\x7f]", filename)
            or Path(filename).suffix.lower() not in FORMATS):
        raise ValueError("请选择 MP4、MOV、M4V、MKV、WebM、AVI 或 FLV 视频。")
    if not 0 < size <= MAX_BYTES:
        raise ValueError("单个视频须在 2 GB 以内，且不能为空。")
    if ticket and not re.fullmatch("[0-9a-f]{32}", ticket):
        raise ValueError("请从原来的查重记录上传文件。")
    token = secrets.token_hex(16)
    folder = db.parent / "上传视频"
    folder.mkdir(exist_ok=True)
    if shutil.disk_usage(folder).free < size + 512 * 1024**2:
        raise ValueError("存储空间不足，请稍后再试。")
    # Never use the client-supplied filename as a disk path.
    file_id = token + Path(filename).suffix.lower()
    file = folder / file_id
    part = file.with_suffix(".part")
    if ticket:
        with closing(sqlite3.connect(db)) as c:
            existing = c.execute("""SELECT k.url FROM checks k LEFT JOIN submitters s USING(url)
                                   WHERE k.ticket=? AND k.state='unavailable'
                                   AND (? OR s.browser=?)""", (ticket, local, browser)).fetchone()
        if not existing:
            raise ValueError("当前记录无法补查，请刷新查重结果。")
        url = existing[0]
    else:
        url = f"上传文件/{token}/{filename}"

    committed = False
    try:
        with part.open("xb") as dest:
            remaining = size
            while remaining:
                chunk = stream.read(min(remaining, 256 * 1024))
                if not chunk:
                    raise ValueError("文件上传中断，请重新选择视频。")
                if remaining == size and not check_header(chunk):
                    raise ValueError("没有识别出视频文件，请检查格式。")
                dest.write(chunk)
                remaining -= len(chunk)
        part.replace(file)
        with closing(sqlite3.connect(db, timeout=15)) as c, c:
            if ticket:
                updated = c.execute("""UPDATE checks SET state='pending',detail=NULL,local_path=?
                                       WHERE ticket=? AND state='unavailable'""", (str(file), ticket))
                if not updated.rowcount:
                    raise ValueError("这条记录已进入比对，请刷新查重结果。")
            else:
                now = datetime.now().astimezone().isoformat(timespec="seconds")
                c.execute("INSERT INTO links(url,name,submitted_at) VALUES(?,?,?)", (url, name, now))
                own(c, url, browser)
                ticket = secrets.token_hex(16)
                c.execute("INSERT INTO checks(url,ticket,local_path) VALUES(?,?,?)",
                          (url, ticket, str(file)))
            c.execute("INSERT INTO uploads(file_id,url,filename,size) VALUES(?,?,?,?)",
                      (file_id, url, filename, size))
        committed = True
        return ticket
    finally:
        if not committed:
            part.unlink(missing_ok=True)
            file.unlink(missing_ok=True)
