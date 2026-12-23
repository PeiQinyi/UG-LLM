"""Cheap checks before reading any network video bytes."""
from contextlib import closing
from pathlib import Path
import math
import re
import sqlite3
import subprocess
import threading
import time
import unicodedata
from urllib.parse import urlsplit


def key(title):
    text = unicodedata.normalize("NFKC",title).casefold()
    text = " ".join(text.split())
    if text in ("video","untitled","未命名","新建视频","录屏","视频","无标题","默认标题") or re.fullmatch(r"[\d\W_]+",text):
        return ""
    return text


def probe(path):
    from .review_media import input_args
    from .video_match import ffmpeg
    info = subprocess.run([ffmpeg(),"-nostdin","-hide_banner",*input_args(path)],
                          capture_output=True,timeout=20).stderr.decode(errors="replace")
    duration = re.search(r"Duration:\s*(\d+):(\d+):([\d.]+)", info)
    title = re.search(r"(?im)^\s*title\s*:\s*(.+)$",info)
    seconds = None if not duration else int(duration[1])*3600+int(duration[2])*60+float(duration[3])
    return (title[1].strip() if title else ""),seconds


def remember(db,url,title,duration):
    title = " ".join(str(title or "").split())[:500]
    try:
        seconds = float(duration or 0)
    except (ValueError,TypeError):
        seconds=None
    if not seconds or not math.isfinite(seconds) or seconds<=0:
        seconds=None
    with closing(sqlite3.connect(db,timeout=15)) as c,c:
        c.execute("UPDATE resources SET title=?,title_key=?,duration=? WHERE url=?",
                  (title,key(title),seconds,url))


def check(db,url):
    """Return True if the item no longer needs a full download."""
    with closing(sqlite3.connect(db,timeout=15)) as c,c:
        c.execute("BEGIN IMMEDIATE")
        row=c.execute("""SELECT k.state,r.title_key,r.duration,r.quick,l.rowid
                       FROM checks k JOIN resources r USING(url) JOIN links l USING(url)
                       WHERE k.url=?""",(url,)).fetchone()
        if not row or row[0]!="pending":
            return True
        _,title,seconds,quick,seq=row
        if not title or not seconds or quick==2:
            return False
        candidates=c.execute("""SELECT r.url FROM resources r JOIN checks k USING(url)
          JOIN links l USING(url) JOIN fingerprints f USING(url)
          WHERE r.title_key=? AND COALESCE(r.duration,f.seconds) BETWEEN ? AND ?
            AND ABS(f.seconds-?)<=1.25 AND k.state IN ('clear','kept','partial')
            AND l.rowid<? ORDER BY l.rowid""",(title,seconds-1,seconds+1,seconds,seq))
        for (other,) in candidates:
            a,b=urlsplit(url),urlsplit(other)
            if a.hostname==b.hostname=="www.bilibili.com" and a.path==b.path and a.query!=b.query:
                continue
            c.execute("""UPDATE checks SET state='duplicate', related=?,
               detail='标题相同，时长相差不超过 1 秒。尚未比对音画。' WHERE url=?""",(other,url))
            c.execute("UPDATE resources SET quick=1 WHERE url=?",(url,))
            return True
    return False


def local_file(root, url, attached):
    if attached:
        return Path(attached)
    u=urlsplit(url)
    if u.hostname=="www.bilibili.com" and not u.query and re.fullmatch(r"/video/BV\w{10}",u.path):
        path=root/"inputs"/(u.path.split("/")[-1]+".mp4")
        if path.is_file() and not path.is_symlink():
            return path
    return None


class Metadata:
    def __init__(self,db,root):
        self.db,self.root=db,root
        self.lock=threading.Lock()
        self.cache={}

    def resolve(self,url,local,archive=False):
        from .source_media import streams,page
        with self.lock:
            cached=self.cache.pop(url,None)
            if cached and cached[0]+120>time.monotonic() and not local:
                return cached[1]
            if local:
                with closing(sqlite3.connect(self.db)) as c:
                    row=c.execute("SELECT filename FROM uploads WHERE url=? ORDER BY rowid DESC LIMIT 1",(url,)).fetchone()
                title,seconds=probe(local)
                remember(self.db,url,title or Path(row[0] if row else local).stem,seconds)
                return None
            formats=streams(*page(url),archive=True) if archive else streams(*page(url))
            remember(self.db,url,formats[0].get("page_title"),formats[0].get("duration"))
            return formats

    def ahead(self,stop):
        # Do not let a long download hold up quick checks for later links.
        while not stop.wait(.6):
            try:
                with closing(sqlite3.connect(self.db)) as c:
                    row=c.execute("""SELECT k.url,k.local_path FROM checks k JOIN resources r USING(url)
                      WHERE k.state='pending' AND r.title IS NULL AND k.rowid >
                      (SELECT MIN(rowid) FROM checks WHERE state='pending') ORDER BY k.rowid LIMIT 1""").fetchone()
                if not row:
                    continue
                url,attached=row
                try:
                    formats=self.resolve(url,local_file(self.root,url,attached))
                    if not check(self.db,url) and formats:
                        with self.lock:
                            if len(self.cache)>=16:
                                self.cache.pop(next(iter(self.cache)))
                            self.cache[url]=(time.monotonic(),formats)
                except Exception:
                    # The normal queue will retry and report the concrete error.
                    with closing(sqlite3.connect(self.db)) as c,c:
                        c.execute("UPDATE resources SET title='' WHERE url=? AND title IS NULL",(url,))
            except sqlite3.Error:
                continue
