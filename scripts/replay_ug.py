"""Re-run UG diagnostics from one saved snapshot. No model inference or review writes."""

import argparse
from collections import Counter
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from ugvideo.index import finish
from ugvideo.io import load, records, write_rows
from ugvideo.review import folder


def verify_replay(root, run, events, changes):
    rows = list(records(root / "mineru.jsonl"))
    selected = {e[side]["frame"] for e in changes for side in ("before", "after")}
    frames = {r["frame"] for r in rows}
    if not selected <= frames:
        raise ValueError("Missing numeric evidence frames")
    saved = list(records(root / "candidates.jsonl"))
    with TemporaryDirectory() as tmp:
        out = Path(tmp)
        write_rows(out / "events.jsonl", events)

        def replay(subset):
            write_rows(out / "mineru.jsonl", subset)
            finish(out, run["sha256"])
            return list(records(out / "candidates.jsonl"))

        if replay(rows) != saved:
            raise ValueError("Full replay differs from stored candidates. Check versions first.")
        reduced = replay(r for r in rows if r["frame"] in selected)
    return dict(
        frames=len(frames), numeric_frames=len(selected), candidates=len(saved),
        identical_records=sum(x == y for x, y in zip(saved, reduced)),
        identical_in_order=saved == reduced,
        reduced_checks=dict(Counter(e["check"] for e in reduced if "check" in e)),
    )


def align_replay(root, changes):
    speech = {s["id"]: s for s in records(root / "asr.jsonl")}
    pairs = Counter(s for e in changes for s in e["speech"])
    examples = []
    for e in changes:
        t = e["t"]
        pool = [speech[s] for s in e["speech"]]

        def pick(distance):
            return min(pool, key=lambda s: (round(distance(s), 4), s["id"]))["id"] if pool else None

        examples.append(dict(
            t=t, field=e["title"], value=e["after"]["value"], pool=e["speech"],
            nearest_start=pick(lambda s: abs(t - s["start"])),
            nearest_interval=pick(lambda s: max(s["start"] - t, t - s["end"], 0)),
        ))
    return dict(pairs=sum(pairs.values()), distinct_sentences=len(pairs),
                shared_sentences=sum(n > 1 for n in pairs.values()), events=examples)


def plan_replay(root, jobs):
    """Run the real ROI planner and detector cache gate. Never call a model."""
    from ugvideo.ocr import boxes, crop, same, cv2

    layout = load("config/layout.json")
    rows = list(records(root / "frames.jsonl"))
    if load(root / "video.json")["layout"] != layout["name"]:
        raise ValueError("Layout does not match")
    sizes = {n: (len(rows) + n - 1) // n for n in (1, jobs)}
    state, requests, detections = {}, {}, {}
    for n in sizes:
        requests[n], detections[n] = set(), []
    for i, r in enumerate(rows):
        if r["image"] != f"frames/{r['id']}.jpg" or not r["id"].isalnum():
            raise ValueError("Unexpected frame path")
        im = cv2.imread(str(root / r["image"]))
        if im is None:
            raise FileNotFoundError(r["image"])
        for n, size in sizes.items():
            if i % size == 0:
                state[n] = {}, {}
                detections[n].append(0)
            last, cache = state[n]
            for zone, rect, detect in boxes(im, r, layout, last):
                last[zone] = r["t"]
                if zone in ("tree", "console"):
                    requests[n].add((r["id"], zone))
                if not detect:
                    continue
                gray = cv2.cvtColor(crop(im, rect), cv2.COLOR_BGR2GRAY)
                prev = cache.get(zone)
                if prev and prev[0] == rect and same(gray, prev[1]):
                    continue
                cache[zone] = rect, gray
                detections[n][-1] += 1
    return dict(
        workers=jobs, tree_console_single=len(requests[1]), tree_console_split=len(requests[jobs]),
        dropped=sorted(requests[1] - requests[jobs]), added=sorted(requests[jobs] - requests[1]),
        detector_calls_single=detections[1], detector_calls_split=detections[jobs],
    )


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("video_id")
    p.add_argument("--plan", action="store_true", help="Also replay local JPEGs with OCR dependencies")
    args = p.parse_args()
    root = folder(args.video_id)
    run = load(root / "run.json")
    if run["pending"]:
        raise ValueError("Incomplete snapshot")
    events = list(records(root / "events.jsonl"))
    changes = [e for e in events if e["kind"] == "change"]
    result = dict(video=args.video_id, source_sha256=run["sha256"], mode="cached replay, no inference",
                  verify=verify_replay(root, run, events, changes), alignment=align_replay(root, changes))
    if args.plan:
        result["plan"] = plan_replay(root, run["stages"]["ocr"]["workers"])
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
