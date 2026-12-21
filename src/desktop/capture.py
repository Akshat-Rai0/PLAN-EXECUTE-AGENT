"""Screen capture for the desktop agent.

Captures a full screenshot via macOS `screencapture`, downscales to a
<=1280px JPEG (q70) with `sips`, and computes a 64-bit difference hash
for cheap change detection between frames.
"""

import subprocess
import tempfile
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from PIL import Image

CMD_TIMEOUT = 15
DHASH_SIZE = 9  # 9x8 grayscale → 64-bit difference hash
# ~15% of the 64 dhash bits may flip from JPEG noise/compression alone;
# below this a change is treated as noise, above it as a real screen change.
DIFF_THRESHOLD = 10


@dataclass
class Frame:
    path: str            # JPEG path on disk
    width: int
    height: int
    timestamp: float
    dhash: int           # perceptual hash for change detection


def _run(cmd: list[str], timeout: int = CMD_TIMEOUT) -> subprocess.CompletedProcess:
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if proc.returncode != 0:
        raise RuntimeError(
            f"{' '.join(cmd[:2])} failed ({proc.returncode}): {proc.stderr.strip()}"
        )
    return proc


def _dhash(image_path: str) -> int:
    """64-bit difference hash. Requires Pillow — a cryptographic fallback
    would break the hamming-distance contract in frames_differ."""
    with Image.open(image_path) as img:
        gray = img.convert("L").resize((DHASH_SIZE, DHASH_SIZE - 1))
        pixels = list(gray.getdata())
    bits = 0
    for row in range(DHASH_SIZE - 1):
        for col in range(DHASH_SIZE - 1):
            bits = (bits << 1) | int(
                pixels[row * DHASH_SIZE + col] > pixels[row * DHASH_SIZE + col + 1]
            )
    return bits


def _jpeg_dimensions(jpeg_path: str) -> tuple[int, int]:
    out = _run(["sips", "-g", "pixelWidth", "-g", "pixelHeight", jpeg_path])
    width = height = 0
    for line in out.stdout.splitlines():
        key, _, val = line.partition(":")
        if key.strip() == "pixelWidth":
            width = int(val.strip())
        elif key.strip() == "pixelHeight":
            height = int(val.strip())
    if not width or not height:
        raise RuntimeError(f"sips failed to read dimensions: {out.stderr.strip()}")
    return width, height


def capture_frame(work_dir: str) -> Frame:
    """Capture the screen — or the next replay frame when a source is set."""
    if _FRAME_SOURCE is not None:
        return _FRAME_SOURCE.next_frame(work_dir)
    return _capture_live(work_dir)


def _capture_live(work_dir: str) -> Frame:
    work = Path(work_dir)
    work.mkdir(parents=True, exist_ok=True)
    timestamp = time.time()
    jpeg_path = work / f"frame_{timestamp:.6f}_{uuid.uuid4().hex[:8]}.jpg"

    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
        tmp_png = tmp.name
    try:
        try:
            _run(["screencapture", "-x", tmp_png])
        except RuntimeError as e:
            raise RuntimeError(
                f"{e} — if this mentions screen capture, grant Screen "
                "Recording permission to your terminal in System Settings "
                "> Privacy & Security."
            ) from e
        _run([
            "sips", "-Z", "1280", "-s", "format", "jpeg",
            "-s", "formatOptions", "70", tmp_png, "--out", str(jpeg_path),
        ])
    finally:
        Path(tmp_png).unlink(missing_ok=True)

    if not jpeg_path.exists() or jpeg_path.stat().st_size == 0:
        raise RuntimeError(f"screencapture/sips produced no JPEG at {jpeg_path}")
    if not jpeg_path.read_bytes()[:2] == b"\xff\xd8":
        raise RuntimeError(f"sips output is not a valid JPEG: {jpeg_path}")

    width, height = _jpeg_dimensions(str(jpeg_path))
    return Frame(
        path=str(jpeg_path),
        width=width,
        height=height,
        timestamp=timestamp,
        dhash=_dhash(str(jpeg_path)),
    )


def frames_differ(a: Frame, b: Frame) -> bool:
    """True if two frames are perceptually different."""
    diff = bin(a.dhash ^ b.dhash).count("1")
    return diff > DIFF_THRESHOLD


# -- replay source ------------------------------------------------------------
# Deterministic screen for tests: feed recorded frames instead of live
# capture. set_frame_source() swaps what capture_frame() returns.

_FRAME_SOURCE = None


class ReplaySource:
    """Cycles through image files in a directory (sorted by name).

    Each call to next_frame() yields the next image converted to a
    <=1280px JPEG in work_dir; wraps around at the end.
    """

    def __init__(self, directory: str):
        d = Path(directory)
        if not d.is_dir():
            raise ValueError(f"replay dir not found: {directory}")
        self._files = sorted(
            p for p in d.iterdir()
            if p.suffix.lower() in (".jpg", ".jpeg", ".png")
        )
        if not self._files:
            raise ValueError(f"replay dir has no images: {directory}")
        self._i = 0

    def next_frame(self, work_dir: str) -> Frame:
        src = self._files[self._i % len(self._files)]
        self._i += 1
        work = Path(work_dir)
        work.mkdir(parents=True, exist_ok=True)
        timestamp = time.time()
        jpeg_path = work / f"replay_{timestamp:.6f}_{uuid.uuid4().hex[:8]}.jpg"
        _run([
            "sips", "-Z", "1280", "-s", "format", "jpeg",
            "-s", "formatOptions", "70", str(src), "--out", str(jpeg_path),
        ])
        width, height = _jpeg_dimensions(str(jpeg_path))
        return Frame(
            path=str(jpeg_path), width=width, height=height,
            timestamp=timestamp, dhash=_dhash(str(jpeg_path)),
        )


def set_frame_source(src) -> None:
    """Install a ReplaySource (or any object with next_frame(work_dir)).
    Pass None to restore live screencapture."""
    global _FRAME_SOURCE
    _FRAME_SOURCE = src


def is_replay() -> bool:
    return _FRAME_SOURCE is not None
