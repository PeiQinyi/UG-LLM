"""Replay saved OCR in PTS order. The comparison is against offline candidates only."""

import argparse
import json
from collections import defaultdict
from dataclasses import dataclass
from math import isfinite
from statistics import median

from ugvideo.io import records
from ugvideo.review import folder


@dataclass
class Track:
    unit: str | None
    baseline: float | None = None
    reading: float | None = None
    first_seen: float = 0
    first_frame: str = ""
    last_seen: float = 0


def changes(observations, confirmations=2, max_gap=5.0):
    """Only count distinct observations. A missing field supplies no new evidence."""
    if confirmations not in (1, 2) or not isfinite(max_gap) or max_gap <= 0:
        raise ValueError("Expected one or two readings and a positive gap")
    window = previous_t = None
    tracks = {}
    for row in observations:
        t = row["t"]
        if not isfinite(t) or (previous_t is not None and t <= previous_t):
            raise ValueError("Frame times must increase strictly")
        previous_t = t
        current = row["app"], row["title"]
        if current != window:
            tracks.clear()
            window = current
        if not row["title"]:
            continue
        for field, ob in row["fields"].items():
            value, unit = ob["value"], ob["unit"]
            track = tracks.get(field)
            if track is None or track.unit != unit or t - track.last_seen > max_gap:
                tracks[field] = track = Track(unit)
            track.last_seen = t
            repeated = track.reading == value
            if not repeated:
                track.reading = value
                track.first_seen = t
                track.first_frame = row["id"]
            # Both policies require two equal readings to initialize a field.
            if track.baseline is None:
                if repeated:
                    track.baseline = value
                continue
            if value == track.baseline or (confirmations == 2 and not repeated):
                continue
            before, track.baseline = track.baseline, value
            yield {
                "app": row["app"],
                "window": row["title"],
                "field": field,
                "unit": unit,
                "before": before,
                "after": value,
                "first_seen": track.first_seen,
                "available_at": t,
                "first_frame": track.first_frame,
                "available_frame": row["id"],
                "commit": "unknown",
            }


def compare(detected, references):
    # The project only extracts numeric fields for NX. Match the exact first PTS,
    # not the later representative frame chosen by the offline fusion stage.
    remaining = defaultdict(list)
    for event in references:
        before, after = event["before"], event["after"]
        key = (
            "nx",
            event["window"],
            event["title"],
            before["unit"],
            before["value"],
            after["unit"],
            after["value"],
            event["t"],
        )
        remaining[key].append(event["id"])
    candidates = []
    delays = []
    for candidate in detected:
        key = tuple(
            candidate[k] for k in ("app", "window", "field", "unit", "before", "unit", "after", "first_seen")
        )
        match = remaining[key].pop() if remaining.get(key) else None
        candidates.append(dict(candidate, offline_id=match))
        delays.append(round(candidate["available_at"] - candidate["first_seen"], 6))
    missing = [ref for group in remaining.values() for ref in group]
    matched = len(references) - len(missing)
    return {
        "count": len(candidates),
        "matched": matched,
        "unmatched": len(candidates) - matched,
        "missing_offline_ids": missing,
        "candidates": candidates,
        "median_wait_s": median(delays) if delays else None,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("video")
    parser.add_argument("--max-gap", type=float, default=5.0)
    args = parser.parse_args()
    root = folder(args.video)
    detected = {
        mode: list(changes(records(root / "observations.jsonl"), count, args.max_gap))
        for mode, count in (("first_reading", 1), ("two_readings", 2))
    }
    references = [e for e in records(root / "events.jsonl") if e["kind"] == "change"]
    report = dict(
        video=args.video,
        max_gap_s=args.max_gap,
        offline_candidates=len(references),
        note="PTS replay only. OCR computation time excluded. Offline candidates are weak references.",
        **{mode: compare(rows, references) for mode, rows in detected.items()},
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
