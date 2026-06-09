"""FFmpeg conversion engine — no GUI dependencies; CLI-testable."""
from __future__ import annotations

import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from .formats import FORMATS, FormatSpec
from .ffprobe import ProbeResult

FFMPEG_BIN = "ffmpeg"


# ── Job definition ────────────────────────────────────────────────────────────

@dataclass
class ConversionJob:
    source_path: Path
    dest_dir: Path
    dest_format_key: str
    probe: ProbeResult

    # Lossless output options.
    bit_depth: int = 16
    sample_rate: int = 44_100

    # Lossless compression (None → use format default).
    compression_level: Optional[int] = None

    # Lossy: quality takes precedence over bitrate when both are set.
    bitrate_kbps: Optional[int] = None
    quality: Optional[float] = None

    # Post-conversion step flags.
    verify_bit_perfect: bool = False

    def dest_path(self) -> Path:
        spec = FORMATS[self.dest_format_key]
        stem = self.source_path.stem
        candidate = self.dest_dir / f"{stem}.{spec.ext}"

        # Avoid clobbering the source.
        if candidate.resolve() == self.source_path.resolve():
            candidate = self.dest_dir / f"{stem}_converted.{spec.ext}"

        # Append counter if dest already exists (e.g. two sources with same stem).
        n = 1
        base = candidate
        while candidate.exists():
            candidate = base.with_stem(f"{base.stem}_{n}")
            n += 1

        return candidate


# ── Progress ──────────────────────────────────────────────────────────────────

@dataclass
class ConversionProgress:
    out_time_ms: int = 0
    percent: float = 0.0
    speed: str = ""


ProgressCallback = Callable[[ConversionProgress], None]
LogCallback = Callable[[str], None]


# ── Public API ────────────────────────────────────────────────────────────────

def ffmpeg_available() -> bool:
    return shutil.which(FFMPEG_BIN) is not None


def build_ffmpeg_command(job: ConversionJob) -> list[str]:
    """Return the FFmpeg argument list for *job* (does not execute anything)."""
    spec: FormatSpec = FORMATS[job.dest_format_key]
    dest = job.dest_path()

    cmd: list[str] = [
        FFMPEG_BIN, "-y",
        "-i", str(job.source_path),
        "-progress", "pipe:1",   # progress key=value to stdout
        "-nostats",
        "-map_metadata", "0",    # preserve all tags
    ]

    # ── Codec ──
    if "{depth}" in spec.codec:
        # PCM family: codec name encodes the bit depth.
        codec = spec.codec.replace("{depth}", str(job.bit_depth))
    else:
        codec = spec.codec

    cmd += ["-codec:a", codec]

    # ── Lossless encoder options ──
    if spec.lossless:
        if spec.bit_depths and "{depth}" not in spec.codec:
            # FLAC and ALAC use sample_fmt to control depth.
            if spec.key == "FLAC":
                sfmt = "s16" if job.bit_depth == 16 else "s32"
                cmd += ["-sample_fmt", sfmt]
                if job.bit_depth == 24:
                    cmd += ["-bits_per_raw_sample", "24"]
            elif spec.key == "ALAC":
                sfmt = "s16p" if job.bit_depth == 16 else "s32p"
                cmd += ["-sample_fmt", sfmt]
                if job.bit_depth > 16:
                    cmd += ["-bits_per_raw_sample", str(job.bit_depth)]

        if spec.has_compression:
            level = job.compression_level if job.compression_level is not None else spec.compression_default
            cmd += ["-compression_level", str(level)]

    # ── Lossy encoder options ──
    else:
        if job.quality is not None and spec.has_quality:
            # VBR mode.
            if spec.key in ("MP3", "OGG"):
                cmd += ["-q:a", str(int(job.quality))]
            elif spec.key == "M4A":
                cmd += ["-q:a", str(round(job.quality, 2))]
            else:
                # Opus has no -q:a; fall through to bitrate.
                br = job.bitrate_kbps or spec.default_bitrate
                cmd += ["-b:a", f"{br}k"]
        else:
            # CBR / bitrate mode.
            br = job.bitrate_kbps or spec.default_bitrate
            cmd += ["-b:a", f"{br}k"]

    # ── Sample rate ──
    if job.sample_rate and job.sample_rate != job.probe.sample_rate:
        cmd += ["-ar", str(job.sample_rate)]

    # ── Container ──
    if spec.container:
        cmd += ["-f", spec.container]

    cmd.append(str(dest))
    return cmd


def run_conversion(
    job: ConversionJob,
    progress_cb: Optional[ProgressCallback] = None,
    log_cb: Optional[LogCallback] = None,
    cancel_flag: "Optional[multiprocessing.Event]" = None,
) -> Path:
    """
    Execute FFmpeg for *job*.  Returns the output path on success.
    Raises RuntimeError on failure or cancellation.
    Streams progress via *progress_cb*; never buffers the full stderr.
    """
    cmd = build_ffmpeg_command(job)
    dest = job.dest_path()
    dest.parent.mkdir(parents=True, exist_ok=True)

    if log_cb:
        log_cb("cmd: " + " ".join(cmd))

    duration_ms = max(1, int(job.probe.duration_s * 1000))

    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
    )

    # Drain stderr in a background thread to prevent pipe deadlock.
    stderr_lines: list[str] = []

    def _drain_stderr() -> None:
        assert proc.stderr is not None
        for line in proc.stderr:
            stderr_lines.append(line.rstrip("\n"))

    stderr_thread = threading.Thread(target=_drain_stderr, daemon=True)
    stderr_thread.start()

    last_speed = ""
    try:
        assert proc.stdout is not None
        for raw_line in proc.stdout:
            # Cancellation check — terminate FFmpeg and remove partial output.
            if cancel_flag is not None and cancel_flag.is_set():
                proc.terminate()
                _wait_proc(proc)
                _remove_if_exists(dest)
                raise RuntimeError("Cancelled")

            line = raw_line.rstrip("\n")
            key, _, val = line.partition("=")
            key, val = key.strip(), val.strip()

            if key == "out_time_ms" and progress_cb:
                try:
                    out_ms = int(val)
                    pct = min(100.0, out_ms / duration_ms * 100.0)
                    progress_cb(ConversionProgress(
                        out_time_ms=out_ms,
                        percent=pct,
                        speed=last_speed,
                    ))
                except (ValueError, ZeroDivisionError):
                    pass
            elif key == "speed":
                last_speed = val

    finally:
        stderr_thread.join(timeout=5)
        proc.wait()

    if proc.returncode != 0:
        _remove_if_exists(dest)
        tail = "\n".join(stderr_lines[-20:])
        raise RuntimeError(f"FFmpeg exited {proc.returncode}:\n{tail}")

    if log_cb:
        log_cb(f"Output: {dest.name}  ({_human_size(dest)})")

    return dest


# ── Helpers ───────────────────────────────────────────────────────────────────

def _wait_proc(proc: subprocess.Popen, timeout: float = 5.0) -> None:
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()


def _remove_if_exists(path: Path) -> None:
    try:
        if path.exists():
            path.unlink()
    except OSError:
        pass


def _human_size(path: Path) -> str:
    try:
        n = path.stat().st_size
    except OSError:
        return "?"
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"
