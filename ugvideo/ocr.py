"""PP-OCR detection and width-bucketed CTC recognition on unscaled, horizontal UI text."""

from concurrent.futures import ProcessPoolExecutor
from collections import defaultdict
from itertools import chain
import cv2
import numpy as np
import onnxruntime as ort
from .io import records, write_rows
from .scan import scale, crop


def session(path):
    options = ort.SessionOptions()
    options.intra_op_num_threads = 1
    options.inter_op_num_threads = 1
    options.add_session_config_entry("session.intra_op.allow_spinning", "0")
    return ort.InferenceSession(str(path), options, providers=["CPUExecutionProvider"])


def predict(net, x):
    return net.run(None, {net.get_inputs()[0].name: x})[0]


def text_boxes(net, roi):
    h, w = roi.shape[:2]
    zoom = min(1.5, 1024 / max(h, w))
    dw, dh = (max(32, round(zoom * k / 32) * 32) for k in (w, h))
    scaled = cv2.resize(roi, (dw, dh)).astype(np.float32)
    x = (scaled / 255 - np.array([0.485, 0.456, 0.406], np.float32)) / np.array(
        [0.229, 0.224, 0.225], np.float32
    )
    heat = predict(net, x.transpose(2, 0, 1)[None])[0, 0]
    contours, _ = cv2.findContours(
        (heat > 0.32).astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE
    )
    boxes = []
    for c in contours:
        x, y, a, b = cv2.boundingRect(c)
        if a < 2 or b < 3 or b > 60 or heat[y : y + b, x : x + a].mean() < 0.4:
            continue
        # DB outputs shrunken text kernels. Horizontal GUI labels need no perspective warp.
        pad = min(b * 0.69, 11 * zoom)
        box = (
            max(0, int((x - pad) * w / dw)),
            max(0, int((y - pad * 0.8) * h / dh)),
            min(w, round((x + a + pad) * w / dw)),
            min(h, round((y + b + pad * 0.8) * h / dh)),
        )
        boxes.append(box)
    return sorted(boxes, key=lambda b: (b[1], b[0]))


def decode(pred, chars):
    ids = pred.argmax(1)
    keep = (ids != 0) & np.r_[True, ids[1:] != ids[:-1]]
    if not keep.any():
        return "", 0.0
    return "".join(chars[i] for i in ids[keep]).strip(), round(float(pred.max(1)[keep].mean()), 3)


def read_lines(net, chars, images):
    groups = defaultdict(list)
    result = [None] * len(images)
    for i, img in enumerate(images):
        h, w = img.shape[:2]
        width = max(8, min(1504, round(48 * w / h)))
        groups[(width + 63) // 64 * 64].append((i, img, width))
    for width, items in groups.items():
        # Bound logits memory for large Chinese alphabets.
        for k in range(0, len(items), 16):
            part = items[k : k + 16]
            x = np.zeros((len(part), 3, 48, width), np.float32)
            for j, (_, im, w) in enumerate(part):
                x[j, :, :, :w] = cv2.resize(im, (w, 48)).transpose(2, 0, 1).astype(np.float32) / 127.5 - 1
            preds = predict(net, x)
            for (i, _, _), pred in zip(part, preds, strict=True):
                result[i] = decode(pred, chars)
    return result


def caption_rect(im, box):
    # Hard subtitles have a white core and a black outline over content.
    x0, y0, _, _ = box
    gray = cv2.cvtColor(crop(im, box), cv2.COLOR_BGR2GRAY)
    n = max(3, round(gray.shape[0] * 0.115))
    high = (gray > 202).astype(np.uint8)
    low = (gray < 58).astype(np.uint8)
    m = cv2.dilate(low, np.ones((n, n), np.uint8)) & high
    idx = np.flatnonzero(m.sum(axis=0) > gray.shape[0] * 0.08)
    if len(idx) < 8:
        return None
    parts = np.split(idx, np.flatnonzero(np.diff(idx) > gray.shape[0] * 0.49) + 1)
    center = gray.shape[1] / 2
    a = max(parts, key=lambda z: len(z) - abs((z[0] + z[-1]) / 2 - center) * 0.6)
    if a[-1] - a[0] < gray.shape[0] * 0.38 or abs((a[0] + a[-1]) / 2 - center) > gray.shape[1] * 0.12:
        return None
    return (
        x0 + max(0, int(a[0]) - n),
        y0 + n // 2,
        x0 + min(gray.shape[1], int(a[-1]) + n),
        box[3] - n // 2,
    )


def swan_modal(im):
    # Light Windows dialog on the center of the dark machine view. Do not read moving geometry as labels.
    g = cv2.cvtColor(im, cv2.COLOR_BGR2GRAY)
    return float((g > 229).mean()) > 0.18 and float((g[0:40] > 245).mean()) < 0.95


def boxes(im, row, cfg, previous):
    size = (im.shape[1], im.shape[0])

    def region(key):
        return scale(cfg["regions"][key], size, cfg["reference"])

    app = row["app"]
    cap = caption_rect(im, region("caption"))
    if cap:
        yield "caption", cap, False
    if app == "nx":
        yield "module", scale([986, 0, 1255, 26], size), False
        if row["width"]:
            yield "title", region("nx_header"), False
            yield "panel", scale([362, 233, 360 + row["width"], 916], size), True
        if (
            "tree" in row["signals"]
            or "layout" in row["signals"]
            or row["t"] - previous.get("tree", -60) > 12
        ):
            yield "tree", region("navigator"), True
        if "ribbon" in row["signals"] or "layout" in row["signals"]:
            yield "ribbon", region("ribbon"), True
    elif app == "swan":
        b = region("swan_dialog")
        if swan_modal(crop(im, b)):
            yield "dialog", b, True
        if (
            "layout" in row["signals"]
            or "console" in row["signals"]
            or row["t"] - previous.get("console", -60) > 10
        ):
            yield "console", region("swan_panel"), True
    else:
        yield "window", scale([0, 0, 1060, 138], size), True
        yield "dialog", scale([425, 179, 1410, 910], size), True


def same(a, b):
    if a.shape != b.shape:
        return False
    # Reject even small local edits. Compare to the last recognized crop, never to a moving average.
    diff = cv2.absdiff(a, b)
    return cv2.countNonZero(cv2.compare(diff, 34, cv2.CMP_GT)) <= 2


class Reader:
    def __init__(self, root, rec):
        self.det = session(root / "ch_PP-OCRv5_det_mobile.onnx")
        self.rec = session(root / rec)
        self.chars = [""] + self.rec.get_modelmeta().custom_metadata_map["character"].split("\n") + [" "]
        assert len(self.chars) == self.rec.get_outputs()[0].shape[-1]
        self.cache = {}
        self.crops = {}
        self.last = {}
        self.n_rec = 0
        self.n_det = 0

    def read(self, im, row, cfg):
        found = []
        requests = []
        new = {}
        for kind, rect, detect in boxes(im, row, cfg, self.last):
            self.last[kind] = row["t"]
            x0, y0, _, _ = rect
            region = crop(im, rect)
            g = cv2.cvtColor(region, cv2.COLOR_BGR2GRAY)
            old = self.cache.get(kind)
            if old and old[0] == rect and same(g, old[1]):
                found.extend(old[2])
                continue
            locations = text_boxes(self.det, region) if detect else [(0, 0, g.shape[1], g.shape[0])]
            self.n_det += int(detect)
            lines = []
            self.cache[kind] = (rect, g, lines)
            for box in locations:
                x, y, r, s = box
                key = (kind, x0 + x // 3 * 3, y0 + y // 3 * 3)
                small = crop(g, box)
                prev = self.crops.get(key)
                if prev is not None and same(small, prev[0]):
                    lines.append(prev[1])
                    new[key] = prev
                else:
                    line = {"zone": kind, "bbox": [x0 + x, y0 + y, x0 + r, y0 + s]}
                    lines.append(line)
                    requests.append((line, crop(region, box)))
                    new[key] = (small.copy(), line)
            found.extend(lines)
        for (line, _), (text, score) in zip(
            requests, read_lines(self.rec, self.chars, [a for _, a in requests]), strict=True
        ):
            line.update(text=text, score=score)
        self.n_rec += len(requests)
        self.crops.update(new)
        if len(self.crops) > 2200:
            self.crops = new
        return [v for v in found if v["text"] and v["score"] >= 0.45]


def worker(args):
    out, root, cfg, rows, rec = args
    cv2.setNumThreads(1)
    reader = Reader(root, rec)
    data = []
    for row in rows:
        frame = cv2.imread(str(out / row["image"]))
        data.append({"frame": row["id"], "t": row["t"], "lines": reader.read(frame, row, cfg)})
    return data, reader.n_det, reader.n_rec


def extract(out, root, cfg, jobs=6, rec="PP-OCRv6_rec_small.onnx"):
    rows = list(records(out / "frames.jsonl"))
    n = max(1, (len(rows) + jobs - 1) // jobs)
    tasks = [(out, root, cfg, rows[i : i + n], rec) for i in range(0, len(rows), n)]
    with ProcessPoolExecutor(max_workers=jobs) as pool:
        results = list(pool.map(worker, tasks))
    data = list(chain.from_iterable(batch for batch, _, _ in results))
    write_rows(out / "ocr.jsonl", data)
    return {
        "engine": "onnxruntime-cpu",
        "workers": jobs,
        "detector": "ch_PP-OCRv5_det_mobile",
        "recognizer": rec,
        "frames": len(data),
        "lines": sum(len(r["lines"]) for r in data),
        "detected_regions": sum(v for _, v, _ in results),
        "recognized_crops": sum(v for _, _, v in results),
    }
