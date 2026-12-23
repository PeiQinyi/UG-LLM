"""Teacher's media library and the local UG-LLM input contract."""
from contextlib import closing
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
import json
import logging
import os
import re
import shutil
import sqlite3
import subprocess
import threading

from . import io, review_media

ELIGIBLE = ("clear", "kept", "partial")
JOBS = ("queued","working","error","ready")


def workspace(db, root):
    return db.parent if db.name == "test.sqlite3" else root


def migrate(c, root):
    c.execute("""CREATE TABLE IF NOT EXISTS resources(
        id INTEGER PRIMARY KEY AUTOINCREMENT, url TEXT NOT NULL UNIQUE REFERENCES links(url),
        code TEXT UNIQUE, job TEXT NOT NULL DEFAULT 'queued', error TEXT,
        width INTEGER, height INTEGER, sha TEXT, flagged INTEGER NOT NULL DEFAULT 0,
        attachment TEXT)""")
    columns = {r[1] for r in c.execute("PRAGMA table_info(resources)")}
    for name, kind in (("trash_state","TEXT"), ("title","TEXT"), ("title_key","TEXT"),
                       ("duration","REAL"), ("quick","INTEGER NOT NULL DEFAULT 0")):
        if name not in columns:
            c.execute(f"ALTER TABLE resources ADD COLUMN {name} {kind}")
    c.execute("CREATE INDEX IF NOT EXISTS resource_titles ON resources(title_key, duration)")
    c.execute("""CREATE TRIGGER IF NOT EXISTS resource_id AFTER INSERT ON resources
        WHEN NEW.code IS NULL BEGIN
        UPDATE resources SET code=printf('UG%06d',NEW.id) WHERE id=NEW.id; END""")
    c.execute("""CREATE TRIGGER IF NOT EXISTS resource_added AFTER INSERT ON links BEGIN
        INSERT INTO resources(url) VALUES (NEW.url); END""")
    c.execute("""CREATE TRIGGER IF NOT EXISTS resource_attached AFTER UPDATE OF local_path ON checks
        WHEN NEW.local_path IS NOT NULL BEGIN
        UPDATE resources SET attachment=NEW.local_path WHERE url=NEW.url; END""")
    c.execute("""INSERT INTO resources(url) SELECT url FROM links l WHERE NOT EXISTS
        (SELECT 1 FROM resources r WHERE r.url=l.url) ORDER BY l.rowid""")
    for p in (root / "inputs").glob("BV*.mp4"):
        if re.fullmatch("BV[A-Za-z0-9]{10}",p.stem) and not p.is_symlink():
            c.execute("""UPDATE resources SET code=? WHERE url=? AND sha IS NULL AND job='queued'""",
                      (p.stem, "https://www.bilibili.com/video/"+p.stem))


def access(name=None, titles=None):
    """Read current decisions at extraction/export, including reopened reviews.
    A standalone upstream project without a registry works as before.
    """
    db = Path("outputs/registry.sqlite3")
    if not db.exists():
        db = Path("test.sqlite3")
    if not db.is_file():
        return {}
    with closing(sqlite3.connect(db.resolve().as_uri()+"?mode=ro",uri=True)) as c:
        if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='resources'").fetchone():
            return {}
        if titles is not None and "title" in {r[1] for r in c.execute("PRAGMA table_info(resources)")}:
            titles.update(c.execute("SELECT code,title FROM resources WHERE title!=''"))
        query = """SELECT r.code,k.state,r.job,r.sha,m.intervals FROM resources r
            JOIN checks k USING(url) LEFT JOIN latest_review m USING(url)"""
        if name is not None:
            query += " WHERE r.code=?"
        return {code: (sha, json.loads(intervals or "[]") if state=="partial" else [])
                if state in ELIGIBLE and job=="ready" and sha else None
                for code,state,job,sha,intervals in c.execute(query, () if name is None else (name,))}


def source_path(root, code):
    if not re.fullmatch(r"UG[0-9]{6,}|BV[A-Za-z0-9]{10}",code):
        raise ValueError("无效的视频编号。")
    return root / "inputs" / (code+".mp4")


def probe(file):
    from .video_match import ffmpeg
    p = subprocess.run([ffmpeg(),"-hide_banner","-nostdin",*review_media.input_args(file)],
                       capture_output=True,timeout=40)
    info = p.stderr.decode(errors="replace")
    match = re.search(r"Video: (\w+)[^\r\n]*?[\s,](\d{2,5})x(\d{2,5})(?:[ ,\r\n]|$)",info)
    if not match:
        raise ValueError("读取分辨率失败，请检查文件。")
    return int(match[2]), int(match[3]), match[1]=="h264" and "yuv420p" in info, "Audio: aac" in info


def make_mp4(files, out):
    from .video_match import ffmpeg
    _,_,avc,aac = probe(files[0])
    video = ["-c:v","copy"] if avc else ["-c:v","libx264","-crf","17","-preset","veryfast",
            "-vf","pad=ceil(iw/2)*2:ceil(ih/2)*2","-pix_fmt","yuv420p"]
    if len(files)==2:
        info=subprocess.run([ffmpeg(),"-hide_banner","-nostdin",*review_media.input_args(files[1])],
                            capture_output=True,timeout=30).stderr
        aac=b"Audio: aac" in info
    audio = ["-c:a","copy"] if aac else ["-c:a","aac","-b:a","160k"]
    subprocess.run([ffmpeg(),"-hide_banner","-nostdin","-v","error",
                    *(arg for p in files for arg in review_media.input_args(p)),
                    "-map","0:v:0","-map","1:a:0" if len(files)>1 else "0:a:0?",
                    "-map_metadata","-1","-map_chapters","-1",*video,*audio,"-threads","3",
                    "-movflags","+faststart",str(out)],check=True,capture_output=True,timeout=3600)


def verify(path, row):
    from .video_match import fingerprint, Print, aligned_features, image_scores
    fp = fingerprint(path)
    if fp.digest != row["digest"]:
        old = Print.unpack(row["digest"],row["picture"],row["sound"])
        x,y,offset,sound = aligned_features(fp,old)
        picture,motion = image_scores(x,y,offset)
        if (abs(fp.seconds-old.seconds) > 1 or abs(offset)>2 or picture < .83 or
                motion < .58 or sound < .55):
            raise ValueError("视频与登记时的音画或时间轴不一致，请核对来源。")
    return fp.digest


class Archiver(threading.Thread):
    def __init__(self, db, root):
        super().__init__(daemon=True,name="UG-library")
        self.db, self.root = db, workspace(db,root)
        self.stopping = threading.Event()
        self.wake = threading.Event()

    def run(self):
        with closing(sqlite3.connect(self.db,timeout=15)) as c, c:
            c.execute("UPDATE resources SET job='queued' WHERE job='working'")
        while not self.stopping.is_set():
            self.wake.clear()
            try:
                if self.process_one():
                    continue
            except sqlite3.Error:
                logging.exception("资源库暂不可用")
            self.wake.wait(2)

    def stop(self):
        self.stopping.set()
        self.wake.set()
        if self.is_alive():
            self.join(timeout=3)

    def process_one(self):
        from .video_match import Unchecked
        with closing(sqlite3.connect(self.db,timeout=15)) as c,c:
            c.row_factory = sqlite3.Row
            c.execute("BEGIN IMMEDIATE")
            row = c.execute("""SELECT r.*,k.ticket,f.digest,f.picture,f.sound,
                    (SELECT file_id FROM uploads WHERE url=r.url ORDER BY rowid DESC LIMIT 1) upload
                 FROM resources r JOIN checks k USING(url) JOIN fingerprints f USING(url)
                 WHERE r.job='queued' AND k.state IN ('clear','kept','partial')
                 ORDER BY r.id LIMIT 1""").fetchone()
            if row is None:
                return False
            c.execute("UPDATE resources SET job='working' WHERE id=?",(row["id"],))
        try:
            self.archive(row)
            return True
        except (ValueError,Unchecked) as exc:
            message = str(exc)
        except Exception as exc:
            logging.warning("视频入库失败 %s %s",row["code"],type(exc).__name__)
            message = "无法准备 MP4，请检查文件、网络和可用磁盘空间。"
        with closing(sqlite3.connect(self.db,timeout=15)) as c,c:
            c.execute("UPDATE resources SET job=?,error=? WHERE id=?",
                      ("queued" if self.stopping.is_set() else "error",message,row["id"]))
        return True

    def archive(self,row):
        from .source_media import media_files
        target = source_path(self.root,row["code"])
        target.parent.mkdir(exist_ok=True,parents=True)
        if target.is_symlink() or target.parent.is_symlink():
            raise ValueError("输入目录或视频不能使用符号链接。")
        local = None
        if row["upload"]:
            file = row["upload"]
            if Path(file).name != file:
                raise ValueError("上传文件无效。")
            local = self.db.parent / "上传视频" / file
        elif row["attachment"]:
            local = Path(row["attachment"])
        elif not row["url"].startswith(("http://","https://")):
            raise ValueError("没有找到上传文件。")
        if local and (not local.is_file() or local.is_symlink()):
            raise ValueError("本地视频已移动，请恢复文件后重试。")
        if shutil.disk_usage(target.parent).free < 1024**3:
            raise ValueError("可用磁盘空间不足 1 GB。")
        with TemporaryDirectory(dir=target.parent,prefix=".prepare-") as tmp:
            staged = review_media.cache(self.db,row["ticket"])/"source.mp4"
            if target.exists():
                if row["code"].startswith("UG") and not row["sha"]:
                    raise ValueError("同名视频已存在，未覆盖，请检查 inputs。")
                prepared = target
            elif staged.is_file() and not staged.is_symlink() and not staged.parent.is_symlink() and not staged.parent.parent.is_symlink():
                prepared = staged
            else:
                prepared = Path(tmp)/"source.mp4"
                with media_files(row["url"],local,self.stopping.is_set,archive=True) as files:
                    make_mp4(files,prepared)
            width,height,*_ = probe(prepared)
            sha = verify(prepared,row)
            if prepared == staged and sha != row["digest"]:
                raise ValueError("待审核视频与原片不一致。")
            if row["sha"] and row["sha"] != sha:
                raise ValueError("视频版本发生变化，请核对已提取的数据。")
            with closing(sqlite3.connect(self.db,timeout=15)) as c,c:
                c.execute("BEGIN IMMEDIATE")
                state = c.execute("SELECT state FROM checks WHERE url=?",(row["url"],)).fetchone()[0]
                if state not in ELIGIBLE or self.stopping.is_set():
                    c.execute("UPDATE resources SET job='queued' WHERE id=?",(row["id"],))
                    return
                if prepared != target:
                    # Atomic no-overwrite publication on the same filesystem.
                    os.link(prepared,target)
                c.execute("""UPDATE resources SET job='ready',width=?,height=?,sha=?,error=NULL
                          WHERE id=?""",(width,height,sha,row["id"]))
            if prepared == staged:
                try:
                    staged.unlink(missing_ok=True)
                except OSError:
                    logging.warning("未能清理审核缓存 %s",row["code"])


def can_run(root):
    if os.name=="nt" or root.resolve()!=Path.cwd().resolve() or not shutil.which("rsync"):
        return False
    from .worker import remote_settings
    try:
        remote_settings()
        return True
    except (OSError,ValueError):
        return False


def listing(db,root):
    enabled = db.name!="test.sqlite3" and can_run(root)
    active = set()
    if enabled:
        from .worker import status
        current = status()
        if current.get("running"):
            active = set(current.get("videos",[]))
    with closing(sqlite3.connect(db)) as c:
        c.row_factory=sqlite3.Row
        rows = c.execute("""SELECT l.rowid id,l.url,r.code,r.width,r.height,r.flagged,r.job,r.error,
            k.state,k.related,k.detail, COALESCE(f.seconds,r.duration) seconds,m.intervals,r.sha,
            r.title,r.quick,
            (SELECT code FROM resources WHERE url=k.related) original
            FROM links l JOIN resources r USING(url) JOIN checks k USING(url)
            LEFT JOIN fingerprints f USING(url) LEFT JOIN latest_review m USING(url)
            ORDER BY r.id DESC""")
        items=[]
        for row in rows:
            item = dict(row)
            code,sha,state = item["code"],item.pop("sha"),item["state"]
            item["intervals"] = json.loads(item["intervals"] or "[]")
            eligible = state in ELIGIBLE
            item["eligible"] = eligible
            item["low"] = bool(item["flagged"] or (item["height"] and item["height"]<720))
            if not eligible:
                item["job"] = {"duplicate":"excluded","deleted":"deleted"}.get(state,"hold")
                item["error"] = None
            elif item["job"]=="ready":
                video = source_path(root,code)
                folder = root/"outputs"/code
                if not video.is_file() or video.is_symlink():
                    item.update(job="missing",error="未找到入库文件，请恢复或重试。")
                elif (folder/"run.json").is_file():
                    try:
                        report = io.load(folder/"run.json")
                        if report["sha256"] != sha:
                            item.update(job="stale",error="提取结果与当前视频版本不一致。")
                        elif not report["pending"] and (folder/"candidates.jsonl").is_file():
                            item["job"]="done"
                    except (KeyError,ValueError,OSError):
                        item.update(job="stale",error="提取报告不完整。")
            if item["job"]=="ready" and code in active:
                item["job"]="running"
            items.append(item)
    return {"items":items,"canRun":enabled,"testing":db.name=="test.sqlite3"}


def command(worker,body):
    action,code = body.get("action"),body.get("code")
    if action=="run":
        codes=body.get("codes")
        if worker.db.name=="test.sqlite3" or not can_run(worker.root):
            raise ValueError("请在已配置 GPU 节点的 UG-LLM 主机上启动提取。")
        available={r["code"] for r in listing(worker.db,worker.root)["items"] if r["job"]=="ready"}
        if not isinstance(codes,list) or not 1<=len(codes)<=100 or any(type(x)!=str or x not in available for x in codes):
            raise ValueError("请选择 1 至 100 条已入库且尚未提取的视频。")
        from . import webapp,review
        try:
            return webapp.submit(codes)
        except review.Conflict as exc:
            raise ValueError(str(exc)) from exc
    if not isinstance(code,str):
        raise ValueError("请指定视频。")
    with closing(sqlite3.connect(worker.db,timeout=15)) as c,c:
        c.execute("BEGIN IMMEDIATE")
        row=c.execute("SELECT job,state FROM resources JOIN checks USING(url) WHERE code=?",(code,)).fetchone()
        if not row:
            raise ValueError("未找到记录。")
        if action=="delete" and row[1]!="deleted":
            c.execute("UPDATE resources SET trash_state=? WHERE code=?",(row[1],code))
            c.execute("UPDATE checks SET state='deleted' WHERE url=(SELECT url FROM resources WHERE code=?)",(code,))
        elif action=="restore" and row[1]=="deleted":
            c.execute("""UPDATE checks SET state=(SELECT trash_state FROM resources WHERE code=?)
                WHERE url=(SELECT url FROM resources WHERE code=?)""",(code,code))
            c.execute("UPDATE resources SET trash_state=NULL WHERE code=?",(code,))
        elif row[1]=="deleted":
            raise ValueError("该视频已删除。")
        elif action=="include" and row[1]=="duplicate":
            url,related,complete,detail=c.execute("""SELECT k.url,k.related,f.url IS NOT NULL,k.detail
                FROM checks k JOIN resources r USING(url) LEFT JOIN fingerprints f USING(url)
                WHERE r.code=?""",(code,)).fetchone()
            if not related:
                raise ValueError("没有找到匹配记录。")
            now=datetime.now().astimezone().isoformat(timespec="seconds")
            note="老师选择仍然入库。" + (detail or "")[:400]
            c.execute("""INSERT INTO manual_reviews(url,related,action,intervals,note,created)
                         VALUES (?,?,'keep','[]',?,?)""",(url,related,note,now))
            c.execute("""UPDATE resources SET quick=2,job=CASE WHEN job='ready' THEN job ELSE 'queued' END,
                         error=NULL WHERE url=?""",(url,))
            if complete:
                c.execute("UPDATE checks SET state='kept' WHERE url=?",(url,))
            else:
                c.execute("""UPDATE checks SET state='pending',detail='已选择仍然入库，正在准备完整视频。'
                             WHERE url=?""",(url,))
        elif action=="verify" and row[1]=="duplicate":
            if not c.execute("UPDATE resources SET quick=2 WHERE code=? AND quick IN (1,3)",(code,)).rowcount:
                raise ValueError("该视频已核查或正在核查。")
            c.execute("""UPDATE checks SET state='pending',related=NULL,detail='正在核对音画'
                      WHERE url=(SELECT url FROM resources WHERE code=?)""",(code,))
        elif action=="quality" and type(body.get("flagged")) is bool:
            c.execute("UPDATE resources SET flagged=? WHERE code=?",(body["flagged"],code))
        elif action=="compare" and type(body.get("ref")) is str:
            # Allow a teacher to flag an undetected partial match, keeping A as
            # the earlier item. Never overwrite an existing manual decision.
            pair=c.execute("""SELECT b.rowid,a.url,b.url FROM links a JOIN resources x ON x.url=a.url
                JOIN checks ca ON ca.url=a.url JOIN links b ON b.rowid>a.rowid
                JOIN resources y ON y.url=b.url JOIN checks cb ON cb.url=b.url
                JOIN fingerprints fa ON fa.url=a.url JOIN fingerprints fb ON fb.url=b.url
                WHERE x.code=? AND y.code=? AND ca.state IN ('clear','kept','partial')
                AND cb.state IN ('clear','limited') AND cb.related IS NULL""",
                (body["ref"],code)).fetchone()
            if not pair:
                raise ValueError("请选择更早入库的视频作为对比对象，或刷新后重试。")
            c.execute("UPDATE checks SET state='review',related=?,detail='老师指定对比' WHERE url=?",
                      (pair[1],pair[2]))
            return {"saved":True,"review":pair[0]}
        elif action=="retry" and row[1] in ELIGIBLE and (row[0]=="error" or (
                row[0]=="ready" and not source_path(worker.root,code).exists())):
            c.execute("UPDATE resources SET job='queued',error=NULL WHERE code=?",(code,))
        else:
            raise ValueError("当前记录无法执行该操作。")
    worker.wake.set()
    return {"saved":True}
