"""Persistent FIFO for link registration. One worker handles the class library."""
from contextlib import closing
import logging
from pathlib import Path
import sqlite3
import threading
from tempfile import TemporaryDirectory
import os
from . import quick_check

LABELS = {
    "pending": "等待比对", "clear": "已比对，未发现相同内容",
    "duplicate": "转载重复", "review": "疑似转载，待核对",
    "limited": "比对依据不足", "unavailable": "内容未核验",
    "kept": "人工保留两条", "partial": "部分重复，保留新增内容",
}


def migrate(c):
    c.execute("""CREATE TABLE IF NOT EXISTS checks (
        url TEXT PRIMARY KEY REFERENCES links(url),
        ticket TEXT UNIQUE NOT NULL DEFAULT (lower(hex(randomblob(16)))),
        state TEXT NOT NULL DEFAULT 'pending',
        related TEXT, detail TEXT, local_path TEXT)""")
    c.execute("""CREATE TABLE IF NOT EXISTS fingerprints (
        url TEXT PRIMARY KEY REFERENCES links(url), digest TEXT NOT NULL,
        seconds REAL NOT NULL, picture BLOB NOT NULL, sound BLOB NOT NULL)""")
    c.execute("CREATE INDEX IF NOT EXISTS by_duration ON fingerprints(seconds)")
    c.execute("CREATE INDEX IF NOT EXISTS queue ON checks(state)")
    c.execute("""INSERT OR IGNORE INTO checks(url)
                 SELECT url FROM links ORDER BY rowid""")


def attach(db, url, path):
    file = Path(path).expanduser().resolve()
    if not file.is_file() or file.suffix.lower() not in {".mp4", ".mov", ".mkv", ".webm", ".flv", ".avi"}:
        raise ValueError("请提供可读取的本机视频文件。")
    with closing(sqlite3.connect(db, timeout=15)) as c, c:
        row = c.execute("""UPDATE checks SET local_path=?, state='pending', detail=NULL
                           WHERE url=? AND state IN ('pending','unavailable')""", (str(file), url))
        if not row.rowcount:
            raise ValueError("请核对登记链接。仅等待比对或未核验的记录可用文件补查。")


def retry(db):
    with closing(sqlite3.connect(db)) as c, c:
        return c.execute("""UPDATE checks SET state='pending', detail=NULL WHERE state='unavailable'
                            AND url LIKE 'http%'""").rowcount


def state_for(db, ticket):
    with closing(sqlite3.connect(db)) as c:
        row = c.execute("SELECT state,detail FROM checks WHERE ticket=?", (ticket,)).fetchone()
        if not row:
            return None
        # Do not reveal anyone's URL, name or local file paths to the class.
        return {"state": row[0], "detail": row[1] if row[0] == "unavailable" else None}


def decide(c, fp):
    from .video_match import Print, compare
    possible = None
    for url, digest, frames, audio in c.execute("""
        SELECT f.url,f.digest,f.picture,f.sound FROM fingerprints f JOIN checks USING(url)
        WHERE state NOT IN ('duplicate','deleted') AND f.seconds BETWEEN :lo AND :hi
        UNION ALL
        SELECT f.url,f.digest,f.picture,f.sound FROM fingerprints f JOIN checks USING(url)
        WHERE state NOT IN ('duplicate','deleted') AND f.seconds NOT BETWEEN :lo AND :hi""",
        {"lo":fp.seconds*.80, "hi":fp.seconds/.80}):
        match = compare(fp, Print.unpack(digest, frames, audio))
        if match and match.state == "duplicate":
            return match.state, url, match.evidence
        if match and not possible:
            possible = (match.state, url, match.evidence)
    if possible:
        return possible
    if fp.seconds < 12 or len(fp.sound) < 32 or fp.sound.any(axis=1).mean() < .30:
        return "limited", None, "音轨不足或视频过短，仅进行有限比对。"
    return "clear", None, "仅与库中已有音画指纹比较。"


def classify(c, url, fp, prefix_checked):
    from . import stream_check
    quick,action,related = c.execute("""SELECT r.quick,m.action,m.related FROM resources r
        LEFT JOIN latest_review m USING(url) WHERE r.url=?""", (url,)).fetchone()
    if action == "keep":
        return "kept", related, "老师选择仍然入库，已核实完整视频。"
    if quick == 0 and not prefix_checked:
        # Uploads and formats without a readable streaming header arrive here.
        sample = stream_check.prefix(fp, stream_check.seconds_for(fp.seconds))
        hit = stream_check.find(c, sample, url)
        if hit:
            return "duplicate", *hit
    return decide(c, fp)


def save_print(db, url, local_path, fp, prepared=None, *, prefix_checked=False):
    packed = fp.packed()
    with closing(sqlite3.connect(db, timeout=15)) as c:
        # Compare outside the write lock so that other students can still submit.
        # Recompare if another process completed a fingerprint in the meantime.
        while True:
            version = c.execute("PRAGMA data_version").fetchone()
            state, related, detail = classify(c, url, fp, prefix_checked)
            with c:
                c.execute("BEGIN IMMEDIATE")
                if version != c.execute("PRAGMA data_version").fetchone():
                    continue
                row = c.execute("SELECT state,local_path FROM checks WHERE url=?", (url,)).fetchone()
                if row != ("pending", local_path):
                    return
                c.execute("INSERT INTO fingerprints VALUES(?,?,?,?,?)", (url, *packed))
                if state == "duplicate":
                    earlier = c.execute("""SELECT a.rowid < b.rowid FROM links a,links b
                                            WHERE a.url=? AND b.url=?""", (url, related)).fetchone()[0]
                    reviewed = c.execute("""SELECT 1 FROM manual_reviews WHERE url=? OR related=?
                                           LIMIT 1""", (related, related)).fetchone()
                    if earlier and not reviewed:
                        # A previously unreadable first submission was supplied locally.
                        c.execute("UPDATE checks SET related=? WHERE related=? AND state='duplicate'", (url, related))
                        c.execute("""UPDATE checks SET state='duplicate',related=?,detail=?
                                     WHERE url=?""", (url, detail, related))
                        state, related, detail = "clear", None, "同一内容中最早登记的链接。"
                c.execute("""UPDATE checks SET state=?, related=?, detail=?, local_path=NULL
                             WHERE url=?""", (state, related, detail, url))
                if prepared and state in ("clear","kept","review"):
                    file,target,width,height=prepared
                    if state=="review":
                        from .review_media import cache
                        ticket=c.execute("SELECT ticket FROM checks WHERE url=?",(url,)).fetchone()[0]
                        folder=cache(db,ticket)
                        folder.mkdir(exist_ok=True,parents=True)
                        if folder.is_symlink() or folder.parent.is_symlink():
                            raise ValueError("审核目录不能使用符号链接。")
                        try:
                            os.link(file,folder/"source.mp4")
                        except OSError:
                            # The preview cache and inputs may be on separate volumes.
                            # Review can still use the temporary file before cleanup.
                            logging.warning("待审核原片未能缓存，保留比对结果。")
                        return state
                    os.link(file,target)
                    c.execute("""UPDATE resources SET job='ready',width=?,height=?,sha=?,error=NULL
                                 WHERE url=?""",(width,height,fp.digest,url))
                return state


class Worker(threading.Thread):
    def __init__(self, db, root, previews=None):
        super().__init__(name="UG-repost-check", daemon=True)
        self.db, self.root = db, root
        self.previews = previews
        self.stop_event = threading.Event()
        self.wake = threading.Event()
        self.metadata=quick_check.Metadata(db,root)

    def process_one(self):
        with closing(sqlite3.connect(self.db, timeout=15)) as c:
            row = c.execute("""SELECT k.url,k.local_path,r.code,r.quick,m.action FROM checks k
                               JOIN resources r USING(url) LEFT JOIN latest_review m USING(url)
                               WHERE state='pending' ORDER BY k.rowid LIMIT 1""").fetchone()
            first = not c.execute("""SELECT 1 FROM fingerprints JOIN checks USING(url)
                              WHERE state NOT IN ('deleted','duplicate') LIMIT 1""").fetchone()
        if row is None:
            return False
        url, attached, code, quick, action = row
        local = quick_check.local_file(self.root,url,attached)
        try:
            from .source_media import media_files
            from .stream_check import Gate, PrefixHit
            from .video_match import fingerprint, Unchecked
        except ImportError:
            reason = "缺少查重组件，请老师检查安装。"
        else:
            try:
                from . import library
                direct = local is None
                with closing(sqlite3.connect(self.db)) as c,c:
                    text="首条视频，无需比对，正在准备入库。" if first else "正在读取视频标题和时长。"
                    c.execute("UPDATE checks SET detail=? WHERE url=? AND state='pending'",(text,url))
                formats=self.metadata.resolve(url,local,archive=direct)
                if quick_check.check(self.db,url):
                    return True
                gate = None
                if not first and direct and quick == 0:
                    gate = Gate(self.db,url,formats[0].get("duration"))
                if not first or action == "keep":
                    status = ("已选择仍然入库，正在准备完整视频。" if action == "keep" else
                              "正在下载清晰版并核对前 30% 音画。" if gate else "正在核对音画。")
                    with closing(sqlite3.connect(self.db)) as c,c:
                        c.execute("UPDATE checks SET detail=? WHERE url=? AND state='pending'",(status,url))
                with media_files(url, local, self.stop_event.is_set, archive=direct, sources=formats, gate=gate) as files:
                    if direct:
                        target=library.source_path(self.root,code)
                        target.parent.mkdir(exist_ok=True,parents=True)
                        if target.parent.is_symlink() or target.is_symlink() or target.exists():
                            raise Unchecked("入库文件冲突，请核对视频编号。")
                        with TemporaryDirectory(dir=target.parent,prefix=".prepare-") as tmp:
                            output=Path(tmp)/"source.mp4"
                            library.make_mp4(files,output)
                            width,height,*_=library.probe(output)
                            fp=fingerprint(output)
                            state=save_print(self.db,url,attached,fp,(output,target,width,height),
                                             prefix_checked=bool(gate and gate.checked))
                            if state=="review" and self.previews:
                                self.previews.retain(url,[output],fp.seconds)
                        return True
                    fp = fingerprint(*files)
                    save_print(self.db, url, attached, fp)
                    if self.previews:
                        self.previews.retain(url, files, fp.seconds)
                return True
            except PrefixHit:
                return True
            except Unchecked as exc:
                reason = str(exc)
            except Exception as exc:
                logging.warning("内容比对失败 (%s)", type(exc).__name__)
                reason = "视频读取或比对失败。"
        if not self.stop_event.is_set():
            with closing(sqlite3.connect(self.db, timeout=15)) as c, c:
                c.execute("""UPDATE checks SET state='unavailable', detail=?, local_path=NULL
                             WHERE url=? AND local_path IS ? AND state='pending'""",
                          (reason, url, attached))
        return True

    def run(self):
        threading.Thread(target=self.metadata.ahead,args=(self.stop_event,),daemon=True).start()
        while not self.stop_event.is_set():
            self.wake.clear()
            try:
                if self.process_one():
                    continue
            except sqlite3.Error:
                logging.warning("暂时无法访问登记库，稍后重试。")
            self.wake.wait(3)

    def stop(self):
        self.stop_event.set()
        self.wake.set()
        self.join()
