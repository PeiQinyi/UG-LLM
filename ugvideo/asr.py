"""Batch Qwen3-ASR + forced alignment, preserving the model's unedited text."""

import subprocess
import os
from time import perf_counter
import re
from .io import write_rows, clock

RATE = 16000


def is_prompt_copy(text, context):
    plain = lambda s: re.sub(r"[\W_]+", "", s.lower())
    value = plain(text)
    return len(value) >= 16 and (
        value in plain(context) or (len(plain(context)) >= 16 and plain(context) in value)
    )


def chunks(pcm):
    """Contiguous boundaries, chosen in low-energy 200 ms windows. No cut-out silences."""
    import numpy as np

    size = RATE // 10
    levels = np.mean(pcm[: len(pcm) // size * size].reshape(-1, size) ** 2, axis=1)
    i = 0
    while len(pcm) - i * size > RATE * 29:
        lo, hi = i + 166, i + 261
        energy = levels[lo:hi] + levels[lo - 1 : hi - 1]
        j = lo + int(np.argmin(energy[::-1]) * -1 + len(energy) - 1)
        yield i * size, j * size
        i = j
    if i * size < len(pcm):
        yield i * size, len(pcm)


def phrases(raw, words):
    # Map the aligned tokens back onto *original* text, including punctuation and decimal points.
    if not raw:
        return []
    indices = []
    pos = 0
    for word in words:
        at = raw.find(word["text"], pos)
        if at < 0:
            continue
        pos = at + len(word["text"])
        indices.append((at, word))
    if not indices:
        return []
    indices[0] = (0, indices[0][1])
    first = 0
    spans = []
    for i, (at, w) in enumerate(indices):
        end = indices[i + 1][0] if i + 1 < len(indices) else len(raw)
        start, w0 = indices[first]
        duration = w["end"] - w0["start"]
        gap = indices[i + 1][1]["start"] - w["end"] if i + 1 < len(indices) else 0
        if (
            i + 1 == len(indices)
            or gap > 0.55
            or duration >= 6
            or (duration >= 1.2 and re.search(r"[。！？；!?，,]", raw[at:end]))
        ):
            spans.append({"start": w0["start"], "end": w["end"], "text": raw[start:end]})
            first = i + 1
    return spans


def create_engine(root, batch, mem):
    os.environ.setdefault("VLLM_WORKER_MULTIPROC_METHOD", "spawn")
    os.environ.setdefault("VLLM_NO_USAGE_STATS", "1")
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    os.environ.setdefault("OMP_NUM_THREADS", "3")
    os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
    import torch
    from qwen_asr import Qwen3ASRModel

    return Qwen3ASRModel.LLM(
        model=str((root / "Qwen3-ASR-1.7B").resolve()),
        forced_aligner=str((root / "Qwen3-ForcedAligner-0.6B").resolve()),
        forced_aligner_kwargs={"dtype": torch.bfloat16, "device_map": "cuda:0"},
        max_inference_batch_size=batch,
        max_new_tokens=512,
        dtype="bfloat16",
        gpu_memory_utilization=mem,
        max_model_len=2048,
        max_num_seqs=batch,
        enforce_eager=True,
        disable_log_stats=True,
    )


def transcribe(model, video, out, context=""):
    import soundfile as sf

    audio = out / "audio.wav"
    subprocess.run(
        [
            "ffmpeg",
            "-loglevel",
            "error",
            "-nostdin",
            "-y",
            "-i",
            str(video),
            "-map",
            "0:a:0",
            "-ac",
            "1",
            "-ar",
            str(RATE),
            "-c:a",
            "pcm_s16le",
            str(audio),
        ],
        check=True,
    )
    pcm, sr = sf.read(audio, dtype="float32")
    boundaries = list(chunks(pcm))
    t0 = perf_counter()
    results = model.transcribe(
        audio=[(pcm[a:b], sr) for a, b in boundaries],
        language="Chinese",
        context=context,
        return_time_stamps=True,
    )
    retries = {i: r.text for i, r in enumerate(results) if is_prompt_copy(r.text, context)}
    if retries:
        audio_retry = [(pcm[a:b], sr) for i in retries for a, b in [boundaries[i]]]
        clean = model.transcribe(audio=audio_retry, language="Chinese", context="", return_time_stamps=True)
        for i, reply in zip(retries, clean, strict=True):
            results[i] = reply
    elapsed = round(perf_counter() - t0, 3)
    raw = []
    spans = []
    for idx, ((a, b), r) in enumerate(zip(boundaries, results, strict=True)):

        def timestamp(value):
            return round(min(b / sr, max(a / sr, a / sr + float(value))), 3)

        words = [
            {"text": w.text, "start": timestamp(w.start_time), "end": timestamp(w.end_time)}
            for w in (r.time_stamps or [])
        ]
        raw.append({"chunk": idx, "start": a / sr, "end": b / sr, "text": r.text, "words": words})
        if idx in retries:
            raw[-1].update(first_pass=retries[idx], retry="prompt_copy")
            if is_prompt_copy(r.text, context):
                raw[-1]["excluded"] = "prompt_copy"
                continue
        segments = phrases(r.text, words)
        if not segments and r.text:
            segments = [{"start": a / sr, "end": b / sr, "text": r.text, "alignment": "chunk"}]
        for row in segments:
            if row["start"] >= row["end"]:
                row["alignment"] = "uncertain"
                row["end"] = min(b / sr, row["start"] + 0.04)
                row["start"] = max(a / sr, row["end"] - 0.04)
            spans.append({"id": f"A{len(spans):05}", "chunk": idx, **row})
    write_rows(out / "asr.raw.jsonl", raw)
    write_rows(out / "asr.jsonl", spans)
    (out / "transcript.txt").write_text(
        "".join(f"[{clock(s['start'])}] {s['text']}\n" for s in spans), encoding="utf-8"
    )
    (out / "transcript.srt").write_text(
        "".join(
            f"{i + 1}\n{clock(s['start'], ',')} --> {clock(max(s['end'], s['start'] + 0.04), ',')}\n{s['text']}\n\n"
            for i, s in enumerate(spans)
        ),
        encoding="utf-8",
    )
    return {
        "engine": "vllm",
        "asr": "Qwen3-ASR-1.7B",
        "aligner": "Qwen3-ForcedAligner-0.6B",
        "utterances": len(spans),
        "chunks": len(raw),
        "audio_seconds": len(pcm) / sr,
        "inference_s": elapsed,
        "prompt_retries": len(retries),
        "audio_x": round(len(pcm) / sr / elapsed, 2),
    }
