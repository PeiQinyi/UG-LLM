"""Pure transformations from timestamped observations to auditable hypotheses."""

import re
import hashlib
import json
import unicodedata
from itertools import groupby
from collections import defaultdict
from .io import records, write_rows, load


def norm(s):
    return "".join(unicodedata.normalize("NFKC", s).lower().split())


def match_terms(text, cfg):
    plain = norm(text)
    return [topic for topic, words in cfg["terms"].items() if any(norm(w) in plain for w in words)]


def center(line):
    x, y, u, v = line["bbox"]
    return (y + v) / 2


def zone(frame, name):
    return [l for l in frame["lines"] if l["zone"] == name]


def text(frame, name):
    return " ".join(l["text"] for l in zone(frame, name) if l["score"] >= 0.73)


def number(s):
    # No guessed decimal insertion. Keep the raw OCR even for rejected readings.
    s = unicodedata.normalize("NFKC", s).strip()
    if not re.fullmatch(r"[-+]?(?:0|[1-9]\d{0,4})(?:\.\d+)?", s):
        return None
    return float(s)


def extract_fields(frame, aliases, height):
    lines = [l for l in zone(frame, "panel") if l["score"] >= 0.76]
    found = {}
    for l in lines:
        key = aliases.get(norm(l["text"]))
        if not key:
            continue
        y = center(l)
        aligned = sorted(
            (x for x in lines if x["bbox"][0] > l["bbox"][2] and abs(center(x) - y) < height * 0.009),
            key=lambda x: x["bbox"][0],
        )
        digits = [r for r in aligned if number(r["text"]) is not None]
        # NX's part-stock padlock is frequently recognized as a digit to the right of the input.
        if key == "部件余量":
            digits = [r for r in digits if r["bbox"][0] < (360 + frame["width"] - 77) * height / 1080]
        if not digits:
            continue
        if key == "距离":
            above = [
                v
                for v in lines
                if 0 < y - center(v) < height * 0.05
                and abs(v["bbox"][0] - l["bbox"][0]) < height * 0.028
                and norm(v["text"]) in ("起始", "终止", "结束")
            ]
            if not above:
                continue
            key = ("起始" if norm(max(above, key=center)["text"]) == "起始" else "终止") + key
        val = digits[0]
        unit = next(
            (v["text"] for v in aligned if norm(v["text"]) in ("mm", "mm/min", "rpm", "%", "°", "r/min")),
            None,
        )
        if key.endswith("百分比"):
            unit = "%"
        found[key] = {
            "value": number(val["text"]),
            "raw": val["text"],
            "unit": unit,
            "label": l["text"],
            "bbox": val["bbox"],
            "label_bbox": l["bbox"],
            "score": min(l["score"], val["score"]),
        }
    return found


def decorate(frame, cfg, aliases, height):
    title = text(frame, "title")
    module = text(frame, "module").split(" ")[-1]
    if frame["app"] == "swan":
        module = "斯沃仿真"
        names = [l["text"] for l in zone(frame, "dialog") if l["score"] >= 0.86]
        title = next((s for s in cfg["swan_dialogs"] if s in names), "")
    if frame["app"] == "other":
        module = "其他窗口"
        title = "记事本" if "记事本" in text(frame, "window") else ""
    return {
        **frame,
        "title": title,
        "module": module,
        "caption": text(frame, "caption"),
        "fields": extract_fields(frame, aliases, height) if title and frame["app"] == "nx" else {},
    }


def stable_runs(samples):
    # Require two distinct frame observations. A lone reading cannot override stable UI.
    groups = []
    for key, grp in groupby(samples, key=lambda p: (p[1]["value"], p[1]["unit"])):
        seq = list(grp)
        if len(seq) < 2:
            continue
        if groups and groups[-1][0] == key:
            groups[-1][1].extend(seq)
        else:
            groups.append((key, seq))
    return [g[1] for g in groups]


def brief(f):
    return {"frame": f["id"], "t": f["t"]}


def target(seq, first):
    # Prefer a high-quality stable observation close to the boundary.
    f, ob = max(seq[:4] if first else seq[-4:][::-1], key=lambda p: p[1]["score"])
    return {**brief(f), **ob, "support": len(seq)}


def field_edits(block):
    by_field = defaultdict(list)
    for f in block:
        for key, v in f["fields"].items():
            by_field[key].append((f, v))
    for key, values in by_field.items():
        runs = stable_runs(values)
        for a, b in zip(runs, runs[1:]):
            before, after = target(a, False), target(b, True)
            if before["value"] == after["value"] or before["unit"] != after["unit"]:
                continue
            if b[0][0]["t"] - a[-1][0]["t"] > 5:
                continue
            unit = after["unit"] or ""
            yield {
                "kind": "change",
                "title": key,
                "window": block[0]["title"],
                "module": block[0]["module"],
                "start": before["t"],
                "end": b[-1][0]["t"],
                "t": b[0][0]["t"],
                "before": before,
                "after": after,
                "summary": f"{key}从 {before['value']:g}{unit} 变为 {after['value']:g}{unit}",
                "commit": "unknown",
                "frame": after["frame"],
            }


def panel_events(frames):
    for (app, title), g in groupby(frames, key=lambda f: (f["app"], f["title"])):
        block = list(g)
        if not title or len(block) < 2:
            continue
        f = max(block, key=lambda f: (len(f["fields"]), len(zone(f, "panel")), len(zone(f, "dialog"))))
        before = frames[max(0, block[0]["index"] - 1)]
        post = frames[min(len(frames) - 1, block[-1]["index"] + 1)]
        yield {
            "kind": "window",
            "module": f["module"],
            "window": title,
            "title": title,
            "start": block[0]["t"],
            "t": f["t"],
            "end": block[-1]["t"],
            "frame": f["id"],
            "before": brief(before),
            "after": brief(post),
            "summary": f"画面显示「{title}」窗口",
            "commit": "unknown",
            "fields": f["fields"],
        }
        if app == "nx":
            yield from field_edits(block)


def nearby(segments, start, end):
    return [s for s in segments if s["end"] >= start and s["start"] <= end]


def speech_events(frames, segments, cfg):
    # Retain a separate channel for speech even when the scene is completely stationary.
    last = -100
    for i, s in enumerate(segments):
        if s["start"] < last + 3:
            continue
        phrase = s["text"]
        reason = any(x in phrase for x in cfg["reason_markers"])
        action = any(x in phrase for x in cfg["action_markers"])
        if not (action or reason):
            continue
        context = [v for v in segments[max(0, i - 1) : i + 3] if abs(v["start"] - s["start"]) <= 5]
        topics = match_terms("".join(v["text"] for v in context), cfg)
        if not topics:
            continue
        after = min(frames, key=lambda f: abs(f["t"] - s["end"]))
        before = min(frames, key=lambda f: abs(f["t"] - s["start"] + 1))
        last = s["start"]
        yield {
            "kind": "reason" if reason else "instruction",
            "title": topics[0],
            "topics": topics,
            "module": after["module"],
            "window": after["title"],
            "t": s["start"],
            "start": context[0]["start"],
            "end": context[-1]["end"],
            "summary": "".join(v["text"] for v in context),
            "frame": after["id"],
            "before": brief(before),
            "after": brief(after),
            "commit": "unknown",
            "utterance": s["id"],
        }


def event_key(video, e):
    v = [video, e["kind"], e["title"], e["t"]]
    return hashlib.sha256(json.dumps(v, ensure_ascii=False).encode()).hexdigest()[:16]


def signature(obj):
    return hashlib.sha256(json.dumps(obj, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:20]


def fuse(out, cfg):
    meta = load(out / "video.json")
    aliases = {norm(v): k for k, vs in cfg["fields"].items() for v in vs}
    frames = []
    for i, (f, o) in enumerate(zip(records(out / "frames.jsonl"), records(out / "ocr.jsonl"), strict=True)):
        if o["frame"] != f["id"] or o["t"] != f["t"]:
            raise ValueError("Mismatched frame/OCR timelines")
        frames.append(decorate({**f, "lines": o["lines"], "index": i}, cfg, aliases, meta["size"][1]))
    speech = list(records(out / "asr.jsonl")) if (out / "asr.jsonl").exists() else []
    candidates = [*panel_events(frames), *speech_events(frames, speech, cfg)]
    events = []
    by_id = {f["id"]: f for f in frames}
    for e in sorted(candidates, key=lambda x: x["t"]):
        f = by_id[e["frame"]]
        if e["kind"] in ("reason", "instruction"):
            a, b = e["start"] - 0.05, e["end"] + 0.05
        else:
            a, b = e["t"] - 4, e["t"] + 4
        e.update(
            id=event_key(out.name, e),
            source=out.name,
            caption=f["caption"],
            speech=[s["id"] for s in nearby(speech, a, b)],
            lexicon=cfg["revision"],
        )
        if "topics" not in e:
            e["topics"] = match_terms(e["title"] + e["window"], cfg)
        e["evidence_hash"] = signature([e, f["lines"], nearby(speech, a, b)])
        events.append(e)
    write_rows(out / "observations.jsonl", ({k: v for k, v in f.items() if k != "lines"} for f in frames))
    write_rows(out / "events.jsonl", events)
    return {k: sum(e["kind"] == k for e in events) for k in ("change", "window", "reason", "instruction")}
