"""
Bit-perfect verification via FFmpeg framemd5.

Strategy: decode both files to raw PCM with a fixed frame size
(asetnsamples=4096) before computing framemd5.  This normalises the
frame boundaries so that lossless files with different native block sizes
(e.g. WAV vs FLAC) produce directly comparable per-frame hashes.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

from .procflags import no_window

FFMPEG_BIN = "ffmpeg"

# Fixed frame size for normalisation — large enough to be efficient,
# small enough to produce multiple frames even for short files.
_FRAME_SAMPLES = 4096


def compute_framemd5(path: Path) -> list[str]:
    """
    Decode *path* to PCM with fixed-size frames and return per-frame MD5 hashes.
    Raises RuntimeError on failure.
    """
    cmd = [
        FFMPEG_BIN, "-v", "error",
        "-i", str(path),
        "-map", "0:a",
        # Normalise to fixed frame size so cross-container hashes are comparable.
        "-af", f"asetnsamples=n={_FRAME_SAMPLES}:pad=0",
        "-f", "framemd5",
        "-",
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=600,
                              **no_window())
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"framemd5 timed out on {path.name}")
    except FileNotFoundError:
        raise RuntimeError("ffmpeg not found in PATH")

    if proc.returncode != 0:
        raise RuntimeError(f"framemd5 failed: {proc.stderr.strip()[-300:]}")

    hashes: list[str] = []
    for line in proc.stdout.splitlines():
        # Data lines: stream#,dts,pts,duration,size,hash
        if not line or line.startswith("#"):
            continue
        parts = line.split(",")
        if len(parts) >= 6:
            hashes.append(parts[-1].strip())
    return hashes


def verify_bit_perfect(source: Path, dest: Path) -> tuple[bool, str]:
    """
    Compare decoded audio framemd5 hashes of *source* and *dest*.
    Returns (match: bool, human-readable message).
    Never claims a match without actually running the comparison.
    """
    try:
        src_hashes = compute_framemd5(source)
    except RuntimeError as exc:
        return False, f"Source framemd5 error: {exc}"

    try:
        dst_hashes = compute_framemd5(dest)
    except RuntimeError as exc:
        return False, f"Destination framemd5 error: {exc}"

    if not src_hashes:
        return False, "Source produced no frames — cannot verify"
    if not dst_hashes:
        return False, "Destination produced no frames — cannot verify"

    if len(src_hashes) != len(dst_hashes):
        return False, (
            f"Frame count mismatch: source={len(src_hashes)}, "
            f"dest={len(dst_hashes)} — audio length or sample rate differ"
        )

    mismatches = sum(1 for a, b in zip(src_hashes, dst_hashes) if a != b)
    if mismatches == 0:
        return True, f"Bit-perfect ✓  ({len(src_hashes)} frames × {_FRAME_SAMPLES} samples)"
    return False, f"Mismatch: {mismatches}/{len(src_hashes)} frames differ"
