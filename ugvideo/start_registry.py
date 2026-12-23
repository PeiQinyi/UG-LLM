"""Start the registry with project-local media dependencies on Windows."""
from hashlib import sha256
import importlib
from importlib.util import find_spec
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from . import registry


def windows_dependencies(root):
    version = f"{sys.version_info.major}{sys.version_info.minor}"
    requirements = root / "requirements" / "registry.txt"
    cache = root / ".cache"
    # Reuse the two caches from earlier Windows installations.
    previous = cache / f"repost-1-{version}"
    frames = cache / f"frame-{version}"
    if (previous / "ready").is_file() and all((frames / p).is_dir() for p in ("av", "cv2")):
        return [previous, frames]

    key = sha256(requirements.read_bytes()).hexdigest()[:12]
    dest = cache / f"registry-{version}-{key}"
    if not (dest / "ready").is_file():
        cache.mkdir(parents=True, exist_ok=True)
        print("正在安装视频登记和关键帧提取组件，首次启动可能需要几分钟。", flush=True)
        with TemporaryDirectory(dir=cache, prefix="setup-") as tmp:
            target = Path(tmp) / "packages"
            command = [sys.executable, "-m", "pip", "install", "--disable-pip-version-check",
                       "--no-compile", "--no-deps", "--only-binary=:all:", "--target", str(target),
                       "-r", str(requirements)]
            wheels = root / "wheels"
            if wheels.is_dir():
                command.extend(["--find-links", str(wheels)])
                offline = all(any(wheels.glob(p + "-*.whl")) for p in
                              ("av", "opencv_python_headless", "numpy", "yt_dlp", "imageio_ffmpeg"))
                if offline:
                    command.append("--no-index")
            if subprocess.call(command):
                raise SystemExit("组件安装失败，请检查网络、pip 和 Python 版本，或按 README 配置离线安装包。")
            (target / "ready").touch()
            try:
                target.rename(dest)
            except OSError:
                if not (dest / "ready").is_file():
                    raise
    return [dest]


def prepare():
    os.environ["YTDLP_NO_PLUGINS"] = "1"
    if sys.platform == "win32":
        sys.path[:0] = list(map(str, windows_dependencies(registry.ROOT)))
        importlib.invalidate_caches()
    if any(find_spec(name) is None for name in ("yt_dlp", "numpy")):
        raise SystemExit("请在当前 Python 环境安装 requirements/registry.txt 中的组件。")
    from .video_match import ffmpeg, Unchecked
    try:
        subprocess.run([ffmpeg(), "-version"], stdout=subprocess.DEVNULL, check=True)
    except (Unchecked, OSError, subprocess.CalledProcessError):
        raise SystemExit("无法启动 FFmpeg，请安装 FFmpeg 或 requirements/registry.txt 中的组件。") from None


if __name__ == "__main__":
    prepare()
    registry.main()
