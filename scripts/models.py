"""Prepare and verify the pinned model files needed by this pipeline."""

import argparse
import hashlib
import os
from pathlib import Path
import re
import subprocess
from ugvideo.io import load, digest


def files():
    pins = load("config/models.json")
    assets = load("config/hf-files.json")
    for name, revision in pins["asr"].items():
        for file, expected in assets[name].items():
            yield (
                Path("models") / name / file,
                expected,
                [
                    f"https://huggingface.co/Qwen/{name}/resolve/{revision}/{file}",
                    f"https://modelscope.cn/models/Qwen/{name}/resolve/master/{file}",
                ],
            )
    for file, expected in pins["ocr"].items():
        family = "PP-OCRv5/det" if "_det_" in file else "PP-OCRv6/rec"
        yield (
            Path("models/ocr") / file,
            expected,
            [f"https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.10.0/onnx/{family}/{file}"],
        )
    for file, expected in pins["mineru"].items():
        yield (
            Path("models/mineru") / file,
            expected,
            [
                f"https://modelscope.cn/models/OpenDataLab/MinerU-4_models_onnx/resolve/master/OCR/paddleocr/{file}"
            ],
        )


def valid(path, expected):
    if not path.is_file():
        return False
    if len(expected) == 64:
        return digest(path) == expected
    # Hugging Face publishes a Git blob ID for non-LFS files.
    return (
        hashlib.sha1(f"blob {path.stat().st_size}\0".encode() + path.read_bytes()).hexdigest() == expected
    )


def download(url, dest):
    command = ["curl", "--connect-timeout", "12", "--max-time", "1200", "-fsSL", "--retry", "2"]
    config = None
    if url.startswith("https://huggingface.co/") and (token := os.environ.get("HF_TOKEN")):
        if not re.fullmatch(r"[A-Za-z0-9_-]+", token):
            raise ValueError("HF_TOKEN 格式无效")
        command += ["--config", "-"]
        config = f'header = "Authorization: Bearer {token}"\n'
    return subprocess.run([*command, url, "-o", dest], input=config, text=True).returncode


def prepare(check):
    for path, expected, urls in files():
        if not valid(path, expected):
            if check:
                raise RuntimeError(f"缺失或哈希不符 {path}")
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(path.name + ".part")
            for url in urls:
                print("获取", url, flush=True)
                rc = download(url, tmp)
                if not rc and valid(tmp, expected):
                    tmp.replace(path)
                    break
            else:
                raise RuntimeError(f"无法获取或校验 {path}")
        print("已校验", path, flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--check", action="store_true")
    prepare(p.parse_args().check)
