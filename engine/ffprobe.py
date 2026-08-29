"""FFprobe-based file probing and pre-flight validation."""
from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from .procflags import no_window
from .formats import SUPPORTED_SOURCE_EXTENSIONS

FFPROBE_BIN = "ffprobe"


@dataclass
class ProbeResult:
    path: Path
    codec_name: str      # raw codec string from ffprobe, e.g. "flac", "pcm_s16le"
    format_key: str      # mapped AudioMorph key, e.g. "FLAC", "WAV"
    duration_s: float
    sample_rate: int
    bit_depth: int       # 0 if lossy / unknown
    channels: int
    bit_rate_kbps: int   # 0 if unknown
    has_cover_art: bool = False   # source carries an attached_pic stream
    audio_index: int = 0          # position among the file's audio streams
    audio_stream_count: int = 1


@dataclass
class ValidationResult:
    path: Path
    valid: bool
    probe: Optional[ProbeResult] = None
    reason: str = ""


def ffprobe_available() -> bool:
    return shutil.which(FFPROBE_BIN) is not None


def probe_file(path: Path) -> ProbeResult:
    """
    Probe *path* with ffprobe.
    Raises RuntimeError with a human-readable message on any failure.
    """
    if not path.exists():
        raise RuntimeError("File not found")

    cmd = [
        FFPROBE_BIN, "-v", "quiet",
        "-print_format", "json",
        "-show_streams", "-show_format",
        str(path),
    ]

    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30,
                              **no_window())
    except FileNotFoundError:
        raise RuntimeError("ffprobe not found in PATH")
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"ffprobe timed out on {path.name}")

    if proc.returncode != 0:
        detail = (proc.stderr or "").strip()[:300]
        raise RuntimeError(f"ffprobe error: {detail}" if detail else "ffprobe returned non-zero")

    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"ffprobe produced invalid JSON: {exc}") from exc

    streams = data.get("streams", [])
    fmt = data.get("format", {})

    audio_streams = [s for s in streams if s.get("codec_type") == "audio"]
    if not audio_streams:
        raise RuntimeError("No audio stream found")

    # Prefer the stream the container marks as default (video rips put the main
    # mix there and commentary tracks after it); otherwise the first. The whole
    # ProbeResult then describes the stream that will actually be converted, so
    # what the queue displays matches what comes out.
    audio_index = next(
        (i for i, st in enumerate(audio_streams)
         if (st.get("disposition") or {}).get("default") == 1),
        0,
    )
    audio = audio_streams[audio_index]

    codec_name: str = audio.get("codec_name", "unknown")

    # Duration: prefer stream-level, fall back to container-level.
    raw_dur = audio.get("duration") or fmt.get("duration") or "0"
    try:
        duration_s = float(raw_dur)
    except (ValueError, TypeError):
        duration_s = 0.0

    try:
        sample_rate = int(audio.get("sample_rate", 0))
    except (ValueError, TypeError):
        sample_rate = 0

    # bits_per_raw_sample is authoritative for lossless; bits_per_sample as fallback.
    try:
        bit_depth = int(
            audio.get("bits_per_raw_sample")
            or audio.get("bits_per_sample")
            or 0
        )
    except (ValueError, TypeError):
        bit_depth = 0

    try:
        channels = int(audio.get("channels", 2))
    except (ValueError, TypeError):
        channels = 2

    raw_br = audio.get("bit_rate") or fmt.get("bit_rate")
    try:
        bit_rate_kbps = int(int(raw_br) / 1000) if raw_br else 0
    except (ValueError, TypeError):
        bit_rate_kbps = 0

    has_cover_art = any(
        s.get("codec_type") == "video"
        and (s.get("disposition") or {}).get("attached_pic") == 1
        for s in streams
    )

    format_key = _codec_to_format_key(codec_name, path.suffix.lower())

    return ProbeResult(
        path=path,
        codec_name=codec_name,
        format_key=format_key,
        duration_s=duration_s,
        sample_rate=sample_rate,
        bit_depth=bit_depth,
        channels=channels,
        bit_rate_kbps=bit_rate_kbps,
        has_cover_art=has_cover_art,
        audio_index=audio_index,
        audio_stream_count=len(audio_streams),
    )


def validate_one(path: Path) -> ValidationResult:
    """
    Validate a single path. Never raises — failures come back as a
    ValidationResult with valid=False and a human-readable reason, so a
    thread pool can map over it without losing files to an exception.
    """
    ext = path.suffix.lower().lstrip(".")
    if ext not in SUPPORTED_SOURCE_EXTENSIONS:
        return ValidationResult(
            path=path, valid=False,
            reason=f"Unsupported extension '{path.suffix}'",
        )
    try:
        return ValidationResult(path=path, valid=True, probe=probe_file(path))
    except Exception as exc:
        return ValidationResult(path=path, valid=False, reason=str(exc))


def validate_files(paths: list[Path]) -> list[ValidationResult]:
    """Serial validation. Kept for CLI/tests; the GUI uses validate_one in a pool."""
    return [validate_one(p) for p in paths]


# ── Internal helpers ──────────────────────────────────────────────────────────

_CODEC_TO_KEY: dict[str, str] = {
    "flac":    "FLAC",
    "ape":     "APE",
    "alac":    "ALAC",
    "aac":     "M4A",
    "mp3":     "MP3",
    "vorbis":  "OGG",
    "opus":    "OPUS",
}


def _codec_to_format_key(codec_name: str, ext: str) -> str:
    if codec_name in _CODEC_TO_KEY:
        return _CODEC_TO_KEY[codec_name]
    if codec_name.startswith("pcm_"):
        return "AIFF" if ext in (".aiff", ".aif", ".aifc") else "WAV"
    return codec_name.upper()
