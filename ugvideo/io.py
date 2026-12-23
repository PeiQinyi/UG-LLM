import json
import hashlib
from pathlib import Path


def load(p):
    return json.loads(Path(p).read_text(encoding="utf-8"))


def save(p, data):
    Path(p).write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def records(p):
    with Path(p).open(encoding="utf-8") as file:
        for line in file:
            yield json.loads(line)


def write_rows(p, rows):
    with Path(p).open("w", encoding="utf-8") as f:
        for item in rows:
            f.write(json.dumps(item, ensure_ascii=False, separators=(",", ":")) + "\n")


def digest(path):
    with Path(path).open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def clock(t, separator="."):
    secs, ms = divmod(round(1000 * t), 1000)
    return f"{secs // 3600:02}:{secs // 60 % 60:02}:{secs % 60:02}{separator}{ms:03}"
