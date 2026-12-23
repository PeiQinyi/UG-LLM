"""Compare two text detectors with one fixed recognizer on the same before/after crops."""

import argparse
from pathlib import Path
import statistics
from time import perf_counter
import cv2
from ugvideo.io import load, records, save
from ugvideo.ocr import session, read_lines, text_boxes
from ugvideo.scan import scale, crop
from ugvideo.index import check_value
from ugvideo.fusion import norm


def cases(out):
    lookup = {r["id"]: r for r in records(out / "frames.jsonl")}
    for e in records(out / "candidates.jsonl"):
        if e["kind"] != "change":
            continue
        for side in ("before", "after"):
            ob = e[side]
            f = lookup[ob["frame"]]
            im = cv2.imread(str(out / f["image"]))
            rect = scale([362, 233, 360 + f["width"], 916], (im.shape[1], im.shape[0]))
            yield (crop(im, rect).copy(), rect, ob)


def trial(rows, det, rec, chars):
    detect_s, read_s = 0.0, 0.0
    labels = values = boxes_count = 0
    misses = []
    for im, (x, y, _, _), ob in rows:
        t = perf_counter()
        boxes = text_boxes(det, im)
        t1 = perf_counter()
        results = read_lines(rec, chars, [crop(im, b) for b in boxes])
        t2 = perf_counter()
        detect_s += t1 - t
        read_s += t2 - t1
        boxes_count += len(boxes)
        lines = [
            {"bbox": [l + x, b + y, r + x, d + y], "text": s, "score": score}
            for (l, b, r, d), (s, score) in zip(boxes, results, strict=True)
        ]
        check = check_value(ob, lines)
        hit = check["status"] == "match"
        values += hit
        labels += any(
            norm(line["text"]) == norm(ob["label"]) and abs(line["bbox"][1] - ob["label_bbox"][1]) < 16
            for line in lines
        )
        if not hit:
            misses.append(ob["frame"])
    return {
        "n": len(rows),
        "boxes": boxes_count,
        "labels": labels,
        "values": values,
        "misses": misses,
        "det_ms": 1000 * detect_s / len(rows),
        "rec_ms": 1000 * read_s / len(rows),
        "total_ms": 1000 * (detect_s + read_s) / len(rows),
    }


def run(out, repeats):
    cv2.setNumThreads(1)
    rows = list(cases(out))
    if not rows:
        raise ValueError("No parameter changes")
    models = load("config/models.json")
    rec = session(Path("models/ocr/PP-OCRv6_rec_small.onnx"))
    chars = [""] + rec.get_modelmeta().custom_metadata_map["character"].split("\n") + [" "]
    detectors = {
        name: session(Path("models") / group / name)
        for group in ("ocr", "mineru")
        for name in models[group]
        if "_det_" in name
    }
    stats = {key: [] for key in detectors}
    for d in detectors.values():
        trial(rows[:2], d, rec, chars)
    for r in range(repeats):
        for k in list(detectors)[:: (-1 if r % 2 else 1)]:
            stats[k].append(trial(rows, detectors[k], rec, chars))
    report = {
        "id": out.name,
        "repeats": repeats,
        "reference": "main pipeline selected change evidence",
        "engine": "cpu-onnxruntime-1thread",
        "rec": "PP-OCRv6_small_rec",
        "models": {},
    }
    for k, v in stats.items():
        times = {j: round(statistics.median(x[j] for x in v), 2) for j in ("det_ms", "rec_ms", "total_ms")}
        report["models"][k] = {**v[0], **times}
    save(Path("logs") / (out.name + "-compare.json"), report)
    print(report)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("out", type=Path)
    p.add_argument("--repeats", type=int, default=3)
    a = p.parse_args()
    run(a.out, a.repeats)
