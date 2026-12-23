"""Compact audio and picture sequences for full-length repost detection."""
from dataclasses import dataclass
from hashlib import file_digest
from pathlib import Path
import shutil
import subprocess
import tempfile
import zlib

import numpy as np

MAX_SECONDS = 7200
FPS, WIDTH, HEIGHT = 4, 24, 14
BANDS = [80, 180, 300, 460, 660, 910, 1200, 1550, 2000, 2600, 3600]
AUDIO_FPS = 8


class Unchecked(Exception):
    """Only messages safe for the submitter should be used here."""


def ffmpeg():
    binary = shutil.which("ffmpeg")
    if binary:
        return binary
    try:
        from imageio_ffmpeg import get_ffmpeg_exe
        return get_ffmpeg_exe()
    except (ImportError, RuntimeError):
        raise Unchecked("缺少 FFmpeg，请老师安装查重组件。") from None


@dataclass
class Print:
    digest: str
    picture: np.ndarray
    sound: np.ndarray

    @property
    def seconds(self):
        return len(self.picture) / FPS

    def packed(self):
        return (self.digest, self.seconds, zlib.compress(self.picture.tobytes(), 2),
                zlib.compress(self.sound.tobytes(), 2))

    @classmethod
    def unpack(cls, digest, frames, sound):
        picture = np.frombuffer(zlib.decompress(frames), np.uint8).reshape(-1, HEIGHT, WIDTH)
        audio = np.frombuffer(zlib.decompress(sound), np.int8).reshape(-1, len(BANDS) - 1)
        return cls(digest, picture, audio)


def audio_features(pcm):
    # Differences of spectral energy resist changes of volume and codec.
    hop = 8000 // AUDIO_FPS
    size = 2 * hop
    if len(pcm) < 4 * hop:
        return np.zeros((0, len(BANDS) - 1), np.int8)
    windows = np.lib.stride_tricks.sliding_window_view(pcm, size)[::hop]
    hann = np.hanning(size).astype(np.float32)
    edges = np.array(BANDS) * size // 8000
    energy = []
    for start in range(0, len(windows), 256):
        spectrum = np.abs(np.fft.rfft(windows[start:start+256] * hann)) ** 2
        power = np.add.reduceat(spectrum, edges, axis=1)[:, :-1]
        energy.append(np.log1p(power / 1e7))
    energy = np.vstack(energy)
    delta = np.clip(energy[2:] - energy[:-2], -5, 5)
    norms = np.linalg.norm(delta, axis=1, keepdims=True)
    delta = np.where(norms > 1.3, delta / np.maximum(1.0, norms), 0)
    return np.rint(delta * 120).astype(np.int8)


def fingerprint(video, audio=None):
    """Only regular local files, never an ffmpeg input URL or a playlist."""
    video = Path(video).resolve(strict=True)
    with video.open("rb") as f:
        digest = file_digest(f, "sha256").hexdigest()
    if audio:
        # A DASH video stream does not identify its accompanying soundtrack.
        with Path(audio).open("rb") as f:
            digest += file_digest(f, "sha256").hexdigest()
    base = [ffmpeg(), "-nostdin", "-v", "error", "-max_error_rate", "0.01", "-threads", "2",
            "-protocol_whitelist", "file,pipe", "-format_whitelist", "mov,matroska,webm,flv,avi,mpegts,mpeg,aac,mp3,wav"]
    common = ["-t", str(MAX_SECONDS+2), "-threads", "1"]
    def decode(path, options, output):
        try:
            return subprocess.run([*base, "-i", str(path), *common, *options, str(output)],
                                  capture_output=True, timeout=600, check=False)
        except subprocess.TimeoutExpired:
            raise Unchecked("解码时间过长，请用本地文件补查。") from None

    with tempfile.TemporaryDirectory(prefix="ug-match-") as folder:
        frames = Path(folder) / "frames.raw"
        pcm = Path(folder) / "audio.raw"
        v = decode(video, ["-map", "0:v:0", "-vf",
                           f"fps={FPS},scale={WIDTH}:{HEIGHT}:flags=area,format=gray",
                           "-f", "rawvideo"], frames)
        if v.returncode or not frames.stat().st_size:
            raise Unchecked("无法读取视频画面，请用完整视频文件补查。")
        picture = np.fromfile(frames, np.uint8).reshape(-1, HEIGHT, WIDTH)
        if len(picture) > MAX_SECONDS * FPS:
            raise Unchecked("视频超过 2 小时，未完成内容比对。")
        a = decode(audio or video, ["-map", "0:a:0", "-ac", "1", "-ar", "8000",
                                    "-f", "s16le"], pcm)
        if a.returncode:
            if audio or b"matches no streams" not in a.stderr:
                raise Unchecked("无法读取视频音轨，请用本地文件补查。")
            sound = audio_features([])
        else:
            sound = audio_features(np.fromfile(pcm, "<i2"))
    return Print(digest, picture, sound)


def overlap(a, b, offset):
    left, right = max(offset, 0), max(-offset, 0)
    n = max(0, min(len(a) - left, len(b) - right))
    return a[left:left+n], b[right:right+n]


def alignment(a, b, limit):
    # Cross-correlation over time, adding the evidence in all feature bands.
    n = 1 << (len(a) + len(b) - 1).bit_length()
    fa = np.fft.rfft(a, n=n, axis=0)
    fb = np.fft.rfft(b, n=n, axis=0)
    correlation = np.fft.irfft((fa * fb.conj()).sum(axis=1), n=n)
    shifts = np.arange(-limit, limit + 1)
    return int(shifts[correlation[shifts].argmax()])


def soundtrack(a, b, limit):
    if min(len(a), len(b)) < 4 * AUDIO_FPS:
        return 0, 0.0
    x, y = a.astype(np.float32) / 120, b.astype(np.float32) / 120
    lag = alignment(x, y, min(limit * AUDIO_FPS, max(len(a), len(b)) - 1))
    x, y = overlap(x, y, lag)
    active = np.any(x != 0, axis=1) | np.any(y != 0, axis=1)
    if active.sum() < max(32, len(x) * .30):
        return 0, 0.0
    return lag, float(np.sum(x * y) / active.sum())


def screen(frames):
    # Ignore the outer edges where platform logos and letterboxing often appear.
    f = frames[:, 1:-1, 2:-2].astype(np.float32)
    return f.reshape(len(f), -1)


def image_scores(a, b, offset, mask=False):
    x, y = overlap(a, b, offset)
    if not len(x):
        return 0., 0.
    errors = np.abs(x - y).mean(axis=1)
    xc = x - x.mean(axis=1, keepdims=True)
    yc = y - y.mean(axis=1, keepdims=True)
    norm = np.sqrt((xc**2).sum(axis=1) * (yc**2).sum(axis=1))
    corr = (xc * yc).sum(axis=1) / np.maximum(1., norm)
    same = ((errors < 14) & (corr > .86)) | (errors < 4)
    # A common NX toolbar, a static title slide or music alone is not enough.
    dx = x - x.mean(axis=0)
    dy = y - y.mean(axis=0)
    scale = np.linalg.norm(dx) * np.linalg.norm(dy)
    movement = float(np.sum(dx * dy) / scale) if scale > x.size * 4 else 0.
    return (same if mask else float(same.mean())), movement


@dataclass(frozen=True)
class Match:
    state: str
    evidence: str


def aligned_features(a, b, with_lag=False):
    longest = max(a.seconds, b.seconds)
    limit = max(round(longest * .25), int(abs(a.seconds-b.seconds)) + 5)
    lag, sound = soundtrack(a.sound, b.sound, limit)
    x, y = screen(a.picture), screen(b.picture)
    if sound >= .45:
        shift = round(lag * FPS / AUDIO_FPS)
    else:
        # In the absence of reliable audio, align low-resolution block changes.
        def blocks(m):
            t = m.reshape(len(m), 3, 4, 5, 4).mean(axis=(2, 4)).reshape(len(m), 15)
            return t - t.mean(axis=0)
        shift = alignment(blocks(x), blocks(y), min(limit * FPS, max(len(x),len(y))-1))
    # Fractional-second trims can lie between audio and picture sample times.
    if sound >= .45:
        shift = max(range(shift-1, shift+2), key=lambda d: sum(image_scores(x, y, d)))
    return (x,y,shift,sound,lag) if with_lag else (x,y,shift,sound)


def matching_frames(a, b, shift, lag, same):
    """Estimate matched seconds on the new submission, not aligned duration."""
    if abs(shift * AUDIO_FPS / FPS - lag) > 3 or not same.any():
        return 0
    x,y = overlap(a.sound, b.sound, lag)
    if len(x) < AUDIO_FPS:
        return 0
    x,y = x.astype(np.float32)/120, y.astype(np.float32)/120
    active = np.any(x != 0, axis=1) | np.any(y != 0, axis=1)
    bins = np.arange(len(x)) // AUDIO_FPS
    count = np.bincount(bins, weights=active)
    sound = np.bincount(bins, weights=(x*y).sum(axis=1)) / np.maximum(count, 1)
    voiced = (count >= 2) & (sound >= .38)
    voiced[1:-1] |= (count[1:-1] < 2) & voiced[:-2] & voiced[2:]
    blocks = np.arange(len(same)) // FPS
    visual = np.bincount(blocks, weights=same) / np.bincount(blocks)
    n = min(len(visual),len(voiced))
    return int(np.minimum(FPS, len(same)-np.arange(n)*FPS)[voiced[:n] & (visual[:n] >= .75)].sum())


def compare(a, b):
    if a.digest == b.digest:
        return Match("duplicate", "文件内容完全相同")
    shortest = min(a.seconds,b.seconds)
    if shortest < 4:
        return None
    x, y, shift, sound, lag = aligned_features(a, b, with_lag=True)
    same, motion = image_scores(x, y, shift, mask=True)
    if not isinstance(same, np.ndarray):
        return None
    picture = float(same.mean())
    matched = matching_frames(a, b, shift, lag, same)
    # A short shared section can give a reliable audio lag even if most of
    # the picture differs. Use this second alignment only to request review.
    if sound >= .06 and sound < .45 and matched < 12*FPS:
        candidate = round(lag*FPS/AUDIO_FPS)
        if candidate != shift:
            local, _ = image_scores(x,y,candidate,mask=True)
            if isinstance(local,np.ndarray):
                matched = max(matched,matching_frames(a,b,candidate,lag,local))
    coverage = matched / len(x)
    evidence = (f"新视频音画重复估计 {coverage:.1%}，画面匹配 {picture:.0%}，"
                f"音轨相关度 {max(0, min(1, sound)):.2f}，画面变化相关度 {motion:.2f}")
    if shortest >= 12 and coverage >= .80 and sound >= .64 and picture >= .79 and motion >= .62:
        return Match("duplicate", evidence)
    if (matched >= 12*FPS or (len(same) >= .70 * shortest * FPS and
            ((sound >= .54 and picture >= .42) or (picture >= .88 and motion >= .72)))):
        return Match("review", evidence)
    return None
