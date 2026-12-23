"""Run MinerU's OCR stack on evidence panels in an isolated interpreter."""

from pathlib import Path
import os
import sys
from time import perf_counter
from .io import records, write_rows, save


def verify(out, root):
    start = perf_counter()
    os.environ.setdefault("MINERU_MODEL_ONNX_DEVICE", "cpu")
    os.environ.setdefault("MINERU_HOME", str(Path(".mineru-state").resolve()))
    import numpy as np
    from PIL import Image
    from mineru.model.ocr.pp_ocr_v6_onnx import PPOCRv6ONNX

    ocr = PPOCRv6ONNX(
        str(root / "ch_PP-OCRv6_tiny_det_infer.onnx"),
        str(root / "ch_PP-OCRv6_small_rec_infer.onnx"),
        enable_merge_det_boxes=False,
        intra_op_num_threads=2,
        rec_batch_num=16,
        device="cpu",
    )
    events = list(records(out / "events.jsonl"))
    to_check = {e[side]["frame"] for e in events if e["kind"] == "change" for side in ("before", "after")}
    to_check.update(e["frame"] for e in events if e["kind"] == "window")
    rows = []
    t0 = perf_counter()
    for f in records(out / "frames.jsonl"):
        if f["id"] not in to_check:
            continue
        with Image.open(out / f["image"]) as im:
            w, h = im.size
            if f["width"]:
                box = [360, 205, 360 + f["width"], 916]
            elif f["app"] == "swan":
                box = [580, 172, 1315, 877]
            else:
                box = [0, 0, 1120, 235]
            box = [round(x * (w / 1920 if i % 2 == 0 else h / 1080)) for i, x in enumerate(box)]
            roi = np.asarray(im.crop(box).convert("RGB"))[:, :, ::-1].copy()
        lines = []
        for polygon, (txt, confidence) in ocr.ocr(roi)[0] or []:
            xs, ys = zip(*polygon)
            bbox = [
                round(box[0] + min(xs)),
                round(box[1] + min(ys)),
                round(box[0] + max(xs)),
                round(box[1] + max(ys)),
            ]
            lines.append(
                {"text": txt, "score": round(float(confidence), 3), "bbox": bbox, "zone": "mineru"}
            )
        rows.append({"frame": f["id"], "t": f["t"], "lines": lines})
    write_rows(out / "mineru.jsonl", rows)
    stats = {
        "frames": len(rows),
        "lines": sum(len(r["lines"]) for r in rows),
        "inference_s": round(perf_counter() - t0, 3),
        "seconds": round(perf_counter() - start, 3),
    }
    save(out / "mineru.stats.json", stats)
    print(stats)


if __name__ == "__main__":
    verify(Path(sys.argv[1]), Path("models/mineru"))
