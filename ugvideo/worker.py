"""Explicit input allowlist, SSH batch execution and publication of checked local snapshots."""

import sys
if sys.platform == "win32":
    import msvcrt
else:
    import fcntl
import json
import os
from pathlib import Path
import re
import shlex
from importlib.util import find_spec
import subprocess
import tempfile
import time
from .io import digest, load, records
from .review import valid, source, folder, Conflict
from . import library

LOGS = Path("logs")
STATE = LOGS / "job.json"
SSH = ["ssh", "-o", "LogLevel=ERROR", "-o", "BatchMode=yes", "-o", "ConnectTimeout=12"]
WORKER_CONFIGS = (
    "config/layout.json",
    "config/models.json",
    "config/sources.json",
    "config/terms.json",
)


def remote_settings():
    settings_file = Path("config/remote.json")
    local = load(settings_file) if settings_file.is_file() else {}
    if not isinstance(local, dict):
        raise ValueError("本机远端配置需要是 JSON 对象")

    def setting(key, variable, default=""):
        return os.environ.get(variable) or local.get(key, default)

    host = str(setting("host", "UG_REMOTE_HOST"))
    root = str(setting("path", "UG_REMOTE_ROOT")).rstrip("/")
    if not host or not root:
        raise ValueError("请设置 UG_REMOTE_HOST 和 UG_REMOTE_ROOT")
    if (
        not re.fullmatch(r"(?:[A-Za-z0-9][A-Za-z0-9_.-]*@)?[A-Za-z0-9][A-Za-z0-9_.-]*", host)
        or not re.fullmatch(r"/[A-Za-z0-9_./-]+", root)
        or any(part in {".", ".."} for part in root.split("/"))
    ):
        raise ValueError("请使用有效的 SSH 主机名和远端绝对路径")
    try:
        workers = int(setting("workers", "UG_OCR_WORKERS", 6))
        batch = int(setting("batch", "UG_ASR_BATCH", 16))
        memory = float(setting("memory_fraction", "UG_ASR_MEMORY_FRACTION", 0.16))
    except (TypeError, ValueError) as exc:
        raise ValueError("请检查 OCR 进程数、ASR 批大小和显存比例") from exc
    if min(workers, batch) < 1 or not 0 < memory < 1:
        raise ValueError("并发数和批大小须为正整数，显存比例须在 0 和 1 之间")
    return {
        "host": host,
        "path": root,
        "gpu": str(setting("gpu", "UG_REMOTE_GPU", "0")),
        "workers": workers,
        "batch": batch,
        "memory_fraction": memory,
    }


def identity(arg):
    p = Path(arg)
    if p.suffix == ".mp4":
        name = valid(p.stem)
        if p.resolve() != source(name).resolve():
            raise ValueError("请将原视频放到 inputs/ 下，并指定 inputs/<ID>.mp4")
    else:
        name = valid(arg)
    source(name)
    return name


def fetch(bvid):
    if not re.fullmatch(r"BV[a-zA-Z0-9]{10}", bvid):
        raise ValueError("请只传入 B 站 BV 号")
    dest = Path("inputs") / (bvid + ".mp4")
    dest.parent.mkdir(exist_ok=True)
    if dest.exists():
        raise Conflict(f"{dest} 已存在")
    exe = Path(sys.executable).with_name("yt-dlp")
    subprocess.run(
        [
            str(exe) if exe.exists() else "yt-dlp",
            "--ignore-config",
            "--no-playlist",
            "--no-overwrites",
            "--impersonate",
            "Edge",
            "--cookies-from-browser",
            "edge",
            "--no-update",
            "--no-progress",
            "-f",
            "30080+30280/bv[ext=mp4][height<=1080][vcodec^=avc]+ba[ext=m4a]/b[ext=mp4]",
            "--merge-output-format",
            "mp4",
            "-o",
            str(dest),
            "https://www.bilibili.com/video/" + bvid + "/",
        ],
        check=True,
        stdout=sys.stderr,
    )
    return {"video": bvid, "file": str(source(bvid))}


def status():
    if not STATE.exists():
        return {}
    job = load(STATE)
    if job.get("running") and sys.platform != "win32":
        try:
            os.kill(job["pid"], 0)
        except ProcessLookupError:
            job.update(running=False, phase="上次任务已中断，可继续处理")
    return job


def evidence_paths(rows):
    return {
        f"frames/{frame}.jpg"
        for r in rows
        for frame in (r["frame"], r["before"]["frame"], r["after"]["frame"])
    }


def restore_frames(video, root, frames):
    """Recreate non-evidence frames from original local PTS, without re-running detection."""
    import av
    import cv2

    missing = {f["t"]: f["image"] for f in frames if not (root / f["image"]).exists()}
    if not missing:
        return 0
    count = len(missing)
    (root / "frames").mkdir(exist_ok=True)
    with av.open(str(video)) as c:
        stream = c.streams.video[0]
        codec = stream.codec_context
        codec.thread_type = "AUTO"
        codec.thread_count = 4
        base = float((c.start_time or 0) / av.time_base)
        for frame in c.decode(stream):
            timecode = round(max(0, float(frame.pts * frame.time_base) - base), 3)
            image = missing.pop(timecode, None)
            if not image:
                continue
            if not cv2.imwrite(
                str(root / image), frame.to_ndarray(format="bgr24"), [cv2.IMWRITE_JPEG_QUALITY, 93]
            ):
                raise OSError(image)
            if not missing:
                break
    return count - len(missing)


def publish(name, remote, run, full=False):
    dest = folder(name)
    dest.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent, prefix=".fetch-") as tmp:
        new = Path(tmp) / "new"
        new.mkdir()
        args = ["-rt", "-e", shlex.join(SSH)]

        def transfer(*options):
            run(["rsync", *args, *options, remote + "/outputs/" + name + "/", str(new) + "/"])

        transfer("--exclude=frames/", "--exclude=audio.wav")
        report = load(new / "run.json")
        if report["pending"] or report["sha256"] != digest(source(name)):
            raise ValueError("源视频与提取结果不匹配")
        for required in ("asr.jsonl", "ocr.jsonl", "candidates.jsonl", "video.json"):
            if not (new / required).is_file():
                raise FileNotFoundError(required)
        frames = list(records(new / "frames.jsonl"))
        paths = {f["image"] for f in frames}
        if any(not re.fullmatch(r"frames/F[0-9]{5,9}\.jpg", p) for p in paths):
            raise ValueError("无效的帧路径")
        evidence = evidence_paths(records(new / "candidates.jsonl"))
        if not evidence <= paths:
            raise ValueError("候选时间线与帧索引不符")
        previous = load(dest / "run.json") if (dest / "run.json").exists() else {}
        old_meta = load(dest / "local.json") if (dest / "local.json").exists() else {}
        previous_native = set(old_meta.get("native", paths))
        native = set()
        (new / "frames").mkdir(exist_ok=True)

        def unchanged(stage):
            return previous.get("stages", {}).get(stage, {}).get("key") == report["stages"][stage]["key"]

        full = full or not (find_spec("av") and find_spec("cv2"))
        if unchanged("scan"):
            for p in paths:
                if (dest / p).is_file() and (p in previous_native or (p not in evidence and not full)):
                    os.link(dest / p, new / p)
                    if p in previous_native:
                        native.add(p)
        if unchanged("asr") and (dest / "audio.wav").is_file():
            os.link(dest / "audio.wav", new / "audio.wav")

        def fetch_paths(needed):
            if not needed:
                return
            manifest = Path(tmp) / "files"
            manifest.write_text("\n".join(sorted(needed)) + "\n")
            transfer("--files-from=" + str(manifest))
            native.update(needed & paths)

        wanted = (paths if full else evidence) - native
        if full and not (new / "audio.wav").exists():
            wanted.add("audio.wav")
        fetch_paths(wanted)
        if not full and paths != native:
            restore_frames(source(name), new, frames)
        fetch_paths({p for p in paths if not (new / p).is_file()})
        if not evidence <= native or any(not (new / p).is_file() for p in paths):
            raise ValueError("原始证据不完整")
        (new / "local.json").write_text(
            json.dumps({"native": sorted(native), "rebuilt": len(paths - native)})
        )
        backup = Path(tmp) / "prev"
        if dest.exists():
            dest.rename(backup)
        try:
            new.rename(dest)
        except Exception:
            if backup.exists():
                backup.rename(dest)
            raise
    return report


def execute(files, force=False, full=False):
    names = [identity(f) for f in files]
    managed = library.access()
    for name in names:
        if name in managed and (not managed[name] or digest(source(name)) != managed[name][0]):
            raise Conflict("资源库视频已变化，请核对后再提取")
    if not names or len(names) != len(set(names)):
        raise ValueError("需要一个或多个不同的视频 ID")
    cfg = remote_settings()
    host, root = cfg["host"], cfg["path"]
    remote = host + ":" + root
    LOGS.mkdir(exist_ok=True)
    with (LOGS / "run.lock").open("a") as lock, (LOGS / "run.log").open("a", buffering=1) as log:
        try:
            if sys.platform == "win32":
                lock.seek(0)
                try:
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                except OSError as exc:
                    raise Conflict("已有批次在运行") from exc
            else:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Conflict("已有批次在运行")
        start = time.time()

        def update(phase, running=True):
            info = {
                "videos": names,
                "phase": phase,
                "running": running,
                "pid": os.getpid(),
                "start": start,
                "updated": time.time(),
            }
            temp = STATE.with_suffix(".new")
            temp.write_text(json.dumps(info, ensure_ascii=False))
            temp.replace(STATE)
            print(phase, file=sys.stderr, flush=True)
            print(time.strftime("%F %T"), phase, names, file=log)

        def run(cmd):
            subprocess.run(cmd, check=True, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)

        try:
            update("同步代码与视频")
            run(
                [
                    "rsync",
                    "-rtR",
                    "-e",
                    shlex.join(SSH),
                    *(p.as_posix() for p in sorted(Path("ugvideo").glob("*.py"))),
                    *WORKER_CONFIGS,
                    remote + "/",
                ]
            )
            paths = [source(n).as_posix() for n in names]
            run(["rsync", "-rt", "--checksum", "-e", shlex.join(SSH), *paths, remote + "/inputs/"])
            update("远端提取与复读")
            command = [
                "env",
                "CUDA_VISIBLE_DEVICES=" + str(cfg["gpu"]),
                "HF_HUB_OFFLINE=1",
                "VLLM_NO_USAGE_STATS=1",
                "OMP_NUM_THREADS=3",
                "flock",
                "-n",
                "logs/worker.lockfile",
                ".venv/bin/python",
                "-u",
                "-m",
                "ugvideo.pipeline",
                "--workers",
                str(cfg["workers"]),
                "--mem",
                str(cfg["memory_fraction"]),
                "--batch",
                str(cfg["batch"]),
            ]
            if force:
                command.append("--force")
            run([*SSH, host, "cd " + shlex.quote(root) + " && " + shlex.join(command + paths)])
            update("取回并校验原始证据")
            data = {name: publish(name, remote, run, full) for name in names}
            update("处理完成", False)
            return data
        except BaseException:
            update("处理失败，请检查 logs/run.log", False)
            raise
