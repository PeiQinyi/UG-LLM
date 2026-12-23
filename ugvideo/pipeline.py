"""Batch driver with per-stage checkpoints. No browser account data is sent to the worker."""

import argparse
import sys
from pathlib import Path
import subprocess
import time
from .io import save, load, digest
from .fusion import signature, fuse
from .index import finish


def fingerprints(source_hash, cfg, layout, workers):
    models = load("config/models.json")
    code = lambda *modules: [digest(Path("ugvideo", m + ".py")) for m in modules]
    scan = signature([source_hash, layout, code("scan", "io")])
    ocr = signature([scan, workers, models["ocr"], code("ocr")])
    asr = signature([source_hash, cfg["speech_context"], models["asr"], code("asr", "voice")])
    fusion = signature([asr, ocr, cfg, code("fusion")])
    verify = signature([fusion, models["mineru"], code("verify")])
    return {
        "scan": scan,
        "ocr": ocr,
        "asr": asr,
        "fusion": fusion,
        "mineru": verify,
        "index": signature([verify, code("index")]),
    }


def run(args):
    from .scan import scan
    from .ocr import extract

    cfg = load("config/terms.json")
    layout = load("config/layout.json")
    srcs = load("config/sources.json")
    todo = []
    start = time.perf_counter()
    for file in args.files:
        out = Path("outputs") / file.stem
        out.mkdir(exist_ok=True, parents=True)
        sha = digest(file)
        state = {"source": file.name, "sha256": sha, "meta": srcs.get(file.stem, {}), "stages": {}}
        report = out / "run.json"
        previous = load(report) if report.exists() and not args.force else {}
        if previous.get("sha256") == sha:
            state["stages"] = previous["stages"]
            if "elapsed_s" in previous:
                state["elapsed_s"] = previous["elapsed_s"]
        keys = fingerprints(sha, cfg, layout, args.workers)
        required = {
            "scan": ["video.json", "frames.jsonl", "frames/F00000.jpg"],
            "ocr": ["ocr.jsonl"],
            "asr": [
                "asr.jsonl",
                "transcript.srt",
                "transcript.txt",
                "asr.raw.jsonl",
                "audio.wav",
                "asr.stats.json",
            ],
            "fusion": ["observations.jsonl", "events.jsonl"],
            "mineru": ["mineru.jsonl", "mineru.stats.json"],
            "index": ["candidates.jsonl"],
        }
        changed = {
            stage
            for stage, code in keys.items()
            if state["stages"].get(stage, {}).get("key") != code
            or not all((out / p).exists() for p in required[stage])
        }
        if "scan" in changed:
            changed.add("ocr")
        if changed & {"ocr", "asr"}:
            changed.add("fusion")
        if "fusion" in changed:
            changed.add("mineru")
        if "mineru" in changed:
            changed.add("index")
        for k in changed:
            state["stages"].pop(k, None)
        state["updated"] = sorted(changed)
        state["pending"] = sorted(changed)
        save(report, state)
        todo.append((file, out, keys, state, changed))
    targets = [f for f, _, _, _, changed in todo if "asr" in changed]
    proc = None
    if targets:
        proc = subprocess.Popen(
            [
                sys.executable,
                "-u",
                "-m",
                "ugvideo.voice",
                "--batch",
                str(args.batch),
                "--mem",
                str(args.mem),
                *map(str, targets),
            ]
        )
    try:
        for file, out, keys, state, changed in todo:
            for name, call in [
                ("scan", lambda: scan(file, out, layout)),
                ("ocr", lambda: extract(out, Path("models/ocr"), layout, args.workers)),
            ]:
                if name in changed:
                    t = time.perf_counter()
                    result = call()
                    record(out, state, keys, name, {"seconds": round(time.perf_counter() - t, 3), **result})
        if proc and proc.wait():
            raise RuntimeError("ASR worker failed. See the extraction log.")
    finally:
        if proc and proc.poll() is None:
            proc.terminate()
            proc.wait()
    for file, out, keys, state, changed in todo:
        if "asr" in changed:
            record(out, state, keys, "asr", load(out / "asr.stats.json"))
        if "fusion" in changed:
            t = time.perf_counter()
            r = fuse(out, cfg)
            record(out, state, keys, "fusion", {"seconds": round(time.perf_counter() - t, 3), **r})
        if "mineru" in changed:
            subprocess.run([".mineru/bin/python", "-m", "ugvideo.verify", str(out)], check=True)
            record(out, state, keys, "mineru", load(out / "mineru.stats.json"))
        if "index" in changed:
            t = time.perf_counter()
            r = finish(out, state["sha256"])
            record(out, state, keys, "index", {"seconds": round(time.perf_counter() - t, 3), **r})
        if len(todo) == 1 and len(changed) == 6:
            state["elapsed_s"] = round(time.perf_counter() - start, 3)
            save(out / "run.json", state)
        print(file.name, "updated", sorted(changed), flush=True)


def record(out, state, keys, name, stats):
    state["stages"][name] = {**stats, "key": keys[name]}
    state["pending"].remove(name)
    save(out / "run.json", state)
    print(out.name, name, stats, flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("files", type=Path, nargs="+")
    p.add_argument("--workers", type=int, default=6)
    p.add_argument("--batch", type=int, default=16)
    p.add_argument("--mem", type=float, default=0.16)
    p.add_argument("--force", action="store_true")
    a = p.parse_args()
    if len({f.stem for f in a.files}) != len(a.files):
        p.error("Unique video IDs are required")
    run(a)
