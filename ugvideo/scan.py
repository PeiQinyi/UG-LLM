"""Track UI changes on a presentation-time clock. Decode once, retain evidence at source resolution."""

import cv2
import numpy as np
import av
from collections import Counter
from .io import write_rows, save


def scale(box, size, ref=(1920, 1080)):
    return tuple(round(c * size[i % 2] / ref[i % 2]) for i, c in enumerate(box))


def crop(im, b):
    x, y, r, s = b
    return im[y:s, x:r]


def stats(a, b):
    # Subsampled luma. Both global and maximum local changes matter for single-digit edits.
    m = cv2.compare(cv2.absdiff(a, b), 27, cv2.CMP_GT)
    h, w = m.shape
    grid = cv2.resize(m, (max(1, w // 14), max(1, h // 10)), interpolation=cv2.INTER_AREA)
    return cv2.countNonZero(m) / m.size, cv2.minMaxLoc(grid)[1] / 255


def classify(lum):
    # Dark NX ribbon vs SwanSoft's fixed two-tone console.
    if np.mean(lum[2:24, 25:300] < 95) > 0.63:
        return "nx"
    if np.mean(lum[220:355, 673:930] < 97) > 0.8 and np.mean(lum[1:24, 120:600] > 174) > 0.6:
        return "swan"
    return "other"


def nx_width(lum):
    # The panel title is a dark bar below the part tab. Width changes with command.
    strip = lum[104:114, 180:832]
    dark = (strip < 85).mean(axis=0) > 0.48
    ends = np.flatnonzero(np.convolve((~dark).astype(int), np.ones(6, dtype=int), mode="valid") == 6)
    w = int(ends[0]) if len(ends) else len(dark)
    return 2 * w if w >= 108 else 0


def reasons(lum, prev, layout, app, width, prev_width):
    areas = layout["regions"]

    def delta(key):
        b = scale(areas[key], (960, 540), layout["reference"])
        return stats(crop(lum, b), crop(prev, b))

    fired = []
    if app == "nx":
        if bool(width) != bool(prev_width) or abs(width - prev_width) > 26:
            fired.append(
                "panel_open" if width and not prev_width else "panel_close" if not width else "panel_resize"
            )
        if width and delta("nx_header")[0] > 0.017:
            fired.append("header")
        if width:
            box = (181, 115, min(940, 180 + width // 2), 456)
            f, local = stats(crop(lum, box), crop(prev, box))
            if f > 0.001 or local > 0.125:
                fired.append("panel")
        f, local = delta("navigator")
        if f > 0.004 or local > 0.29:
            fired.append("tree")
        if delta("ribbon")[0] > 0.024:
            fired.append("ribbon")
    if app == "swan":
        if delta("swan_panel")[0] > 0.015:
            fired.append("console")
        f, peak = delta("swan_dialog")
        if f > 0.035 or peak > 0.33:
            fired.append("dialog_area")
    region = "swan_view" if app == "swan" else "nx_view"
    motion = delta(region)[0]
    if motion > 0.028:
        fired.append("viewport")
    return fired, round(motion, 5)


def selected(samples, cfg):
    # Keep a pre-change state and stable samples. Suppress intermediate viewport-only motion.
    previous = None
    last = -100
    p_app, p_width = "", 0
    pending = set()
    for t, frame, lum in samples:
        app = classify(lum)
        width = nx_width(lum) if app == "nx" else 0
        switched = app != p_app
        changes, motion = (
            (["layout"], 0.0) if switched else reasons(lum, previous, cfg, app, width, p_width)
        )
        previous, p_app, p_width = lum, app, width
        gap = t - last
        pending.update(changes)
        priority = bool({"panel_open", "panel_close", "header", "panel_resize"}.intersection(changes))
        ui = pending.difference(["viewport", "dialog_area", "console"])
        if gap >= cfg["max_gap"]:
            pending.add("heartbeat")
        # At a break in motion emit a stable frame, even if there was no large final delta.
        due = cfg["min_separation"] if ui else (1.2 if app == "swan" else 1.0)
        if (
            switched
            or (priority and gap >= 0.18)
            or (
                pending
                and gap + 0.001 >= due
                and (not changes or ui or gap > 2 or motion < 0.012 or "heartbeat" in pending)
            )
        ):
            yield (
                {
                    "t": round(t, 3),
                    "app": app,
                    "width": width,
                    "signals": sorted(pending),
                    "motion": motion,
                },
                frame,
            )
            pending.clear()
            last = t


def samples(container, stream, hz):
    base = float((container.start_time or 0) / av.time_base)
    target = 0
    for frame in container.decode(stream):
        t = float(frame.pts * frame.time_base) - base
        if t + 0.0001 < target:
            continue
        target = (int((t + 0.0001) * hz) + 1) / hz
        if frame.format.name not in ("yuv420p", "yuvj420p", "nv12"):
            frame = frame.reformat(format="yuv420p")
        plane = frame.planes[0]
        y = np.ndarray((frame.height, plane.line_size), dtype=np.uint8, buffer=plane)[:, : frame.width]
        yield max(t, 0), frame, cv2.resize(y, (960, 540), interpolation=cv2.INTER_AREA)


def scan(video, out, cfg, progress=None):
    cv2.setNumThreads(1)
    (out / "frames").mkdir(exist_ok=True, parents=True)
    rows = []
    with av.open(str(video)) as c:
        s = c.streams.video[0]
        s.thread_type = "AUTO"
        s.thread_count = 5
        meta = {
            "duration": c.duration / av.time_base,
            "size": [s.width, s.height],
            "fps": float(s.average_rate),
            "layout": cfg["name"],
            "hz": cfg["hz"],
        }
        for row, frame in selected(samples(c, s, cfg["hz"]), cfg):
            if progress is not None:
                progress(row["t"],meta["duration"])
            row["id"] = f"F{len(rows):05}"
            row["image"] = "frames/" + row["id"] + ".jpg"
            im = frame.to_ndarray(format="bgr24")
            if not cv2.imwrite(str(out / row["image"]), im, [cv2.IMWRITE_JPEG_QUALITY, 93]):
                raise OSError(row["image"])
            rows.append(row)
    if not rows:
        raise ValueError(f"No video frames in {video}")
    write_rows(out / "frames.jsonl", rows)
    save(out / "video.json", meta)
    return {"frames": len(rows), "layouts": dict(Counter(r["app"] for r in rows))}
