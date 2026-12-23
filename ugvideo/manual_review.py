"""Human decisions on flagged pairs. Store the evidence and every revision."""
from contextlib import closing
from datetime import datetime
import json
import sqlite3

LABELS = {"duplicate": "确认重复", "keep": "保留两条", "partial": "部分重复",
          "defer": "暂不处理", "reopen": "重新审核"}
STATES = {"duplicate": "duplicate", "keep": "kept", "partial": "partial",
          "defer": "review", "reopen": "review"}


def migrate(c):
    c.execute("""CREATE TABLE IF NOT EXISTS manual_reviews (
        seq INTEGER PRIMARY KEY, url TEXT NOT NULL, related TEXT NOT NULL,
        action TEXT NOT NULL, intervals TEXT NOT NULL, note TEXT NOT NULL, created TEXT NOT NULL
    )""")
    c.execute("CREATE INDEX IF NOT EXISTS review_log ON manual_reviews(url,seq)")
    c.execute("""CREATE VIEW IF NOT EXISTS latest_review AS
                 SELECT * FROM manual_reviews m WHERE seq=(SELECT max(seq) FROM manual_reviews r
                   WHERE r.url=m.url)""")


def pairs(db):
    with closing(sqlite3.connect(db, timeout=10)) as c:
        c.row_factory = sqlite3.Row
        result = []
        rows = c.execute("""
          SELECT l.rowid id,r.rowid ref,k.state,k.detail,
            l.name bname,l.url burl,l.submitted_at bdate,b.seconds bseconds,
            r.name aname,r.url aurl,r.submitted_at adate,a.seconds aseconds,
            COALESCE(m.seq,0) revision,m.action,m.intervals,m.note,m.created
          FROM checks k JOIN links l ON l.url=k.url JOIN links r ON r.url=k.related
            JOIN fingerprints a ON a.url=r.url JOIN fingerprints b ON b.url=l.url
            LEFT JOIN latest_review m ON m.url=k.url
          WHERE k.state!='deleted' AND (k.state IN ('review','duplicate') OR m.seq IS NOT NULL)
          ORDER BY k.state='review' DESC,CASE WHEN m.action='defer' THEN 1 ELSE 0 END,
                   CASE WHEN k.state='review' THEN COALESCE(m.seq,0) ELSE -m.seq END,l.rowid
        """)
        for row in rows:
            data = dict(row)
            data["intervals"] = json.loads(row["intervals"] or "[]")
            result.append(data)
        return {"items": result, "pending": sum(r["state"] == "review" for r in result)}


def tickets(db, row_id):
    with closing(sqlite3.connect(db, timeout=10)) as c:
        return c.execute("""SELECT a.ticket,b.ticket FROM links l JOIN checks b USING(url)
                            JOIN checks a ON a.url=b.related
                            WHERE l.rowid=? AND b.state='review'""", (row_id,)).fetchone()


def clean_ranges(value, seconds):
    if not isinstance(value, list) or not 1 <= len(value) <= 100:
        raise ValueError("请标记至少一个重复区间。")
    for span in value:
        if (not isinstance(span, list) or len(span) != 2 or
                any(type(t) not in (int, float) or not 0 <= t <= seconds for t in span)
                or span[0] >= span[1]):
            raise ValueError("请检查重复区间的起止时间。")
    ordered = sorted(value)
    if any(a[1] > b[0] for a, b in zip(ordered, ordered[1:])):
        raise ValueError("重复区间互相重叠，请合并后提交。")
    if sum(b - a for a, b in ordered) >= seconds:
        raise ValueError("区间覆盖了整段视频，请选择确认重复或调整区间。")
    return ordered


class Conflict(ValueError):
    pass


def record(db, body):
    if not isinstance(body, dict):
        raise ValueError("无效的审核记录。")
    if any(type(body.get(k)) is not int or not 0 <= body[k] < 2**63 for k in ("id", "ref", "revision")):
        raise ValueError("缺少审核版本，请刷新页面。")
    action = body.get("action")
    note = body.get("note", "")
    if not isinstance(action, str) or action not in STATES or not isinstance(note, str) or len(note) > 500:
        raise ValueError("请选择审核结论，备注最多 500 个字。")
    with closing(sqlite3.connect(db, timeout=15)) as c, c:
        c.execute("BEGIN IMMEDIATE")
        row = c.execute("""SELECT b.url,a.url,b.state,f.seconds,COALESCE(m.seq,0),a.ticket,b.ticket
                 FROM links l JOIN checks b USING(url) JOIN fingerprints f USING(url)
                 JOIN links r ON b.related=r.url JOIN checks a ON a.url=r.url
                 LEFT JOIN latest_review m ON m.url=l.url WHERE l.rowid=? AND r.rowid=?""",
                        (body["id"], body["ref"])).fetchone()
        if not row or row[4] != body["revision"]:
            raise Conflict("该记录已变化，请刷新页面。")
        url, related, state, seconds, revision, aticket, bticket = row
        if state=="deleted" or (action == "reopen" and (state == "review" or (not revision and state != "duplicate"))) or (
                action != "reopen" and state != "review"):
            raise Conflict("该记录当前不可操作，请刷新页面。")
        ranges = clean_ranges(body.get("intervals"), seconds) if action == "partial" else []
        if ranges and sum(b - a for a,b in ranges) + 1e-8 >= seconds * .80:
            action = "duplicate"
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        c.execute("""INSERT INTO manual_reviews(url,related,action,intervals,note,created)
                     VALUES (?,?,?,?,?,?)""", (url, related, action, json.dumps(ranges), note.strip(), now))
        c.execute("UPDATE checks SET state=? WHERE url=?", (STATES[action], url))
        return aticket, bticket


def display_ranges(raw):
    def stamp(t):
        n = round(t * 100)
        return f"{n // 360000:02d}:{n // 6000 % 60:02d}:{n // 100 % 60:02d}.{n % 100:02d}"
    return " / ".join(f"{stamp(a)}–{stamp(b)}" for a, b in json.loads(raw or "[]"))
