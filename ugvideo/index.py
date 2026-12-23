"""Search cached OCR by text, presenting one representative per contiguous hit."""

from .fusion import records, norm, number, signature, write_rows


def search(rows, query, zone="all", gap=3.0):
    target = norm(query)
    if not target:
        return []
    groups = []
    active = {}
    for i, r in enumerate(rows):
        matches = [
            v for v in r["lines"] if (zone == "all" or zone == v["zone"]) and target in norm(v["text"])
        ]
        picks = {}
        for v in matches:
            area = v["zone"]
            if area not in picks or v["score"] > picks[area]["score"]:
                picks[area] = v
        for area, pick in picks.items():
            hit = {"t": r["t"], "frame": r["frame"], **pick}
            prev, track = active.get(area, (-2, []))
            if i != prev + 1 or hit["t"] - track[-1]["t"] > gap:
                track = []
                groups.append(track)
            track.append(hit)
            active[area] = (i, track)
    results = []
    for g in groups:
        mid = (g[0]["t"] + g[-1]["t"]) / 2
        best = max(g, key=lambda v: (v["score"], -abs(v["t"] - mid)))
        results.append({**best, "start": g[0]["t"], "end": g[-1]["t"], "hits": len(g)})
    return results


def check_value(obs, lines):
    x, y, r, s = obs["bbox"]

    def overlap(line):
        a, b, c, d = line["bbox"]
        return max(0, min(r, c) - max(a, x)) * max(0, min(s, d) - max(b, y)) / max(1, (r - x) * (s - y))

    candidate = max(lines, key=overlap, default=None)
    if candidate is None or overlap(candidate) < 0.28:
        return {"status": "unread"}
    v = number(candidate["text"])
    return {
        "status": "unread" if v is None else "match" if v == obs["value"] else "conflict",
        "text": candidate["text"],
        "bbox": candidate["bbox"],
        "score": candidate["score"],
    }


def finish(out, source_hash):
    checks = {r["frame"]: r["lines"] for r in records(out / "mineru.jsonl")}
    jobs = []
    for e in records(out / "events.jsonl"):
        if e["kind"] == "change":
            for side in ("before", "after"):
                ob = e[side]
                ob["mineru"] = check_value(ob, checks.get(ob["frame"], []))
            states = [e[s]["mineru"]["status"] for s in ("before", "after")]
            e["check"] = "conflict" if "conflict" in states else "unread" if "unread" in states else "match"
        e["evidence_hash"] = signature([e, source_hash])
        jobs.append(e)
    write_rows(out / "candidates.jsonl", jobs)
    return {"candidates": len(jobs), "cross_checked": sum(e.get("check") == "match" for e in jobs)}
