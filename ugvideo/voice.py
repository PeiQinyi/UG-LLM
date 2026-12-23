"""Single long-lived GPU worker for all selected video files."""

from time import perf_counter
from pathlib import Path
from .io import save, load
from .asr import create_engine, transcribe


def run(files, root, outdir, batch=16, mem=0.16):
    started = perf_counter()
    model = create_engine(root, batch, mem)
    init = round(perf_counter() - started, 3)
    print("Initialized", init, flush=True)
    context = load("config/terms.json")["speech_context"]
    for video in files:
        out = outdir / video.stem
        out.mkdir(parents=True, exist_ok=True)
        start = perf_counter()
        stats = transcribe(model, video, out, context)
        stats.update(seconds=round(perf_counter() - start, 3), startup_s=init, batch=batch)
        save(out / "asr.stats.json", stats)
        print(video.name, stats, flush=True)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument("video", type=Path, nargs="+")
    parser.add_argument("--batch", type=int, default=16)
    parser.add_argument("--mem", type=float, default=0.16)
    args = parser.parse_args()
    run(args.video, Path("models"), Path("outputs"), args.batch, args.mem)
