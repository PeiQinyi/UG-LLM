"""Local audit journal shared by the CLI and the browser."""

from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
import re
import sqlite3
from .index import search
from .io import load, records
from . import library

ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,119}")
STATES = ("pending", "approved", "corrected", "rejected")
KINDS = ("change", "window", "reason", "instruction")
OUT = Path("outputs")
DB = OUT / "reviews.sqlite3"


class Conflict(Exception):
    pass


def valid(name):
    if not isinstance(name, str) or not ID.fullmatch(name):
        raise ValueError("视频标识须以字母或数字开头，仅支持英文、数字、点、横线和下划线")
    return name


def folder(name):
    path = OUT / valid(name)
    if path.is_symlink():
        raise ValueError("不能使用链接目录")
    return path


def source(name):
    path = Path("inputs") / (valid(name) + ".mp4")
    if library.access(name).get(name, True) is None:
        raise Conflict("视频尚未通过资源库审核或已移出有效库")
    if path.is_symlink() or not path.is_file():
        raise FileNotFoundError(f"未找到本机视频 {name}.mp4")
    return path


def db():
    DB.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(DB, timeout=5)
    c.row_factory = sqlite3.Row
    c.execute("""CREATE TABLE IF NOT EXISTS history (
      source TEXT NOT NULL, id TEXT NOT NULL, rev INTEGER NOT NULL,
      evidence_hash TEXT NOT NULL, decision TEXT NOT NULL, correction TEXT NOT NULL,
      note TEXT NOT NULL, actor TEXT NOT NULL, at TEXT NOT NULL,
      PRIMARY KEY(source,id,rev))""")
    return c


def history(name, key):
    with closing(db()) as c:
        return [
            dict(r)
            for r in c.execute(
                "SELECT * FROM history WHERE source=? AND id=? ORDER BY rev DESC", (valid(name), key)
            )
        ]


def candidates(name):
    path = folder(name) / "candidates.jsonl"
    with closing(db()) as c:
        last = {
            r["id"]: dict(r)
            for r in c.execute(
                """SELECT * FROM history
            WHERE source=? AND (id,rev) IN (SELECT id,max(rev) FROM history WHERE source=? GROUP BY id)""",
                (name, name),
            )
        }
    out = []
    for e in records(path):
        old = last.get(e["id"])
        stale = bool(old and old["evidence_hash"] != e["evidence_hash"])
        status = old["decision"] if old and not stale else "pending"
        out.append(
            {
                **e,
                "review": old,
                "stale": stale,
                "state": status,
                "rev": old["rev"] if old else 0,
                "reviewed_text": old["correction"]
                if status == "corrected"
                else e["summary"]
                if status == "approved"
                else None,
            }
        )
    return out


def event(name, key):
    item = next((e for e in candidates(name) if e["id"] == key), None)
    if item is None:
        raise FileNotFoundError("候选不存在或已重新提取")
    return item


def decide(name, key, decision, revision, evidence, correction="", note="", actor="human"):
    if decision not in STATES:
        raise ValueError("未知审核状态")
    if not all(isinstance(s, str) and len(s) <= 2000 for s in (correction, note, actor)):
        raise ValueError("备注或修正文本过长")
    if decision == "corrected" and not correction.strip():
        raise ValueError("请填写修正后的完整内容")
    if decision != "corrected" and correction.strip():
        raise ValueError("只有修正时可以改写内容")
    with closing(db()) as c, c:
        c.execute("BEGIN IMMEDIATE")
        item = event(name, key)
        if item["rev"] != revision or item["evidence_hash"] != evidence:
            raise Conflict("证据或审核已更新，请刷新后核对")
        c.execute(
            "INSERT INTO history VALUES (?,?,?,?,?,?,?,?,?)",
            (
                name,
                key,
                revision + 1,
                evidence,
                decision,
                correction.strip(),
                note.strip(),
                actor.strip(),
                datetime.now(timezone.utc).isoformat(timespec="seconds"),
            ),
        )
    return event(name, key)


def find_frames(name, q, zone="all"):
    if not q.strip() or len(q) > 150:
        raise ValueError("请输入 1 至 150 个字符")
    out = folder(name)
    rows = search(records(out / "ocr.jsonl"), q, zone)
    return [{**r, "image": str(out / "frames" / (r["frame"] + ".jpg"))} for r in rows]


def bundle(name):
    root = folder(name)
    return {
        "id": name,
        "run": load(root / "run.json"),
        "video": load(root / "video.json"),
        "items": candidates(name),
        "speech": list(records(root / "asr.jsonl")),
        "frames": [
            {k: v for k, v in row.items() if k in ("t", "id", "app", "signals")}
            for row in records(root / "frames.jsonl")
        ],
    }


def catalog():
    inputs = Path("inputs")
    titles = {}
    managed = library.access(titles=titles)
    meta = load("config/sources.json") if Path("config/sources.json").exists() else {}
    result = []
    for p in sorted(inputs.glob("*.mp4")):
        if managed.get(p.stem,True) is None:
            continue
        if p.is_symlink() or not p.is_file() or not ID.fullmatch(p.stem):
            continue
        root = folder(p.stem)
        run = load(root / "run.json") if (root / "run.json").exists() else {}
        ready = bool(run and not run["pending"] and (root / "candidates.jsonl").exists())
        if p.stem in managed and ready and managed[p.stem][0] != run.get("sha256"):
            ready = False
        counts = Counter(e["state"] for e in candidates(p.stem)) if ready else {}
        result.append(
            {
                "id": p.stem,
                "title": meta.get(p.stem, {}).get("title") or titles.get(p.stem,p.stem),
                "hasFrames": bool(run and "scan" in run.get("stages",{}) and (root/"frames.jsonl").is_file()
                                   and (p.stem not in managed or managed[p.stem][0]==run.get("sha256"))),
                "ready": ready,
                "counts": counts,
                "run": run,
            }
        )
    return result


def approved(name):
    root = folder(name)
    run = load(root / "run.json")
    managed = library.access(name)
    intervals = []
    if name in managed:
        if not managed[name] or managed[name][0]!=run["sha256"]:
            raise Conflict("视频未通过资源库审核或提取版本不一致")
        intervals = managed[name][1]
    if run["pending"]:
        raise Conflict("提取未完成")
    speech = {s["id"]: s for s in records(root / "asr.jsonl")}
    for e in candidates(name):
        if e["state"] not in ("approved", "corrected"):
            continue
        # Do not export events or linked speech overlapping a repeated span.
        # Preserve the full timeline for frame and transcript review.
        def repeated(item):
            start = item.get("start",item.get("t"))
            end = item.get("end",start)
            return any(a<=start<b or (start<b and end>a) for a,b in intervals)
        if intervals and (repeated(e) or any(repeated(speech[s]) for s in e["speech"] if s in speech)):
            continue
        yield {
            "id": e["id"],
            "source": name,
            "source_sha256": run["sha256"],
            "meta": run["meta"],
            "text": e["reviewed_text"],
            "t": e["t"],
            "kind": e["kind"],
            "review": e["review"],
            "speech": [speech[s] for s in e["speech"] if s in speech],
            "machine_evidence": {
                k: v for k, v in e.items() if k not in ("reviewed_text", "state", "stale", "review", "rev")
            },
        }
