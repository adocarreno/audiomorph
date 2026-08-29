"""FFmpeg conversion engine — no GUI dependencies; CLI-testable."""
from __future__ import annotations

import collections
import os
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from .procflags import no_window
from .formats import FORMATS, FormatSpec, resolve_sample_rate
from .ffprobe import ProbeResult

FFMPEG_BIN = "ffmpeg"

# Give up on a conversion that has produced no progress for this long.
# A stalled network mount or a damaged file would otherwise block the
# worker forever and the run could never finish.
_STALL_TIMEOUT_S = 300.0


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
    embed_cover_art: bool = True

    # When set, the output mirrors source_path's location relative to this
    # root instead of landing flat in dest_dir. Without it a 1000-file
    # library collapses into one directory and album structure is lost.
    source_root: Optional[Path] = None

    def out_dir(self) -> Path:
        """Destination folder for this job, mirroring the source tree if asked."""
        if self.source_root is None:
            return self.dest_dir
        try:
            rel = self.source_path.parent.relative_to(self.source_root)
        except ValueError:
            return self.dest_dir
        return self.dest_dir / rel

    def base_dest_path(self) -> Path:
        """
        The name this job would like, before collision handling.

        Pure — no filesystem writes. Use reserve_dest() to actually claim a
        name; two workers calling this concurrently get the same answer.
        """
        spec = FORMATS[self.dest_format_key]
        stem = self.source_path.stem
        candidate = self.out_dir() / f"{stem}.{spec.ext}"

        # Avoid clobbering the source.
        try:
            if candidate.resolve() == self.source_path.resolve():
                candidate = self.out_dir() / f"{stem}_converted.{spec.ext}"
        except OSError:
            pass

        return candidate


def reserve_dest(job: ConversionJob) -> Path:
    """
    Claim an output path for *job* and return it.

    `while candidate.exists()` is not enough: two workers converting
    "Disc 1/01 - Intro.flac" and "Disc 2/01 - Intro.flac" both see the same
    name free and both hand it to FFmpeg, so one conversion is silently lost
    while both report success. O_EXCL makes the claim atomic across processes.

    Leaves a zero-byte placeholder, which FFmpeg's -y then overwrites. Callers
    must remove it if the conversion fails.
    """
    base = job.base_dest_path()
    base.parent.mkdir(parents=True, exist_ok=True)

    candidate = base
    n = 1
    while True:
        try:
            fd = os.open(candidate, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError:
            candidate = base.with_stem(f"{base.stem}_{n}")
            n += 1
            if n > 10_000:
                raise RuntimeError(f"cannot find a free output name for {base.name}")
            continue
        os.close(fd)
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


def build_ffmpeg_command(
    job: ConversionJob,
    cover: Optional[Path] = None,
    dest: Optional[Path] = None,
) -> list[str]:
    """
    Return the FFmpeg argument list for *job* (does not execute anything).

    *cover* is a sidecar image found next to the source. It is only used
    when the destination format takes art through FFmpeg and the source
    has no embedded picture of its own.
    """
    spec: FormatSpec = FORMATS[job.dest_format_key]
    if dest is None:
        # No reservation made (command-building tests); fall back to the plain name.
        dest = job.base_dest_path()

    # ── Cover art routing ──
    # "mutagen" formats (Ogg family) are handled after conversion; FFmpeg
    # cannot mux a picture into an Ogg container.
    art_via_ffmpeg = job.embed_cover_art and spec.cover_art == "ffmpeg"
    keep_source_art = art_via_ffmpeg and job.probe.has_cover_art
    add_sidecar_art = art_via_ffmpeg and not keep_source_art and cover is not None

    cmd: list[str] = [FFMPEG_BIN, "-y", "-i", str(job.source_path)]
    if add_sidecar_art:
        cmd += ["-i", str(cover)]

    cmd += [
        "-progress", "pipe:1",   # progress key=value to stdout
        "-nostats",
        "-map_metadata", "0",    # preserve all tags
    ]

    # ── Stream selection ──
    # Map the exact stream the probe described. FFmpeg's automatic choice
    # picks the "best" stream, which can differ from the one whose format
    # and duration the queue is showing.
    cmd += ["-map", f"0:a:{job.probe.audio_index}"]
    if keep_source_art:
        cmd += ["-map", "0:v?"]
    elif add_sidecar_art:
        cmd += ["-map", "1:v"]
    else:
        # Containers that cannot carry a picture (WAV) fail outright if one
        # is mapped, so drop it explicitly.
        cmd += ["-vn"]

    if keep_source_art or add_sidecar_art:
        cmd += ["-c:v", "copy", "-disposition:v", "attached_pic"]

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

    # ── Dither ──
    # swresample defaults to dither_method=0, i.e. none, so reducing depth
    # truncates and adds quantisation distortion. Only meaningful when the
    # source depth is known and we are actually going down.
    if (spec.lossless and job.probe.bit_depth
            and job.bit_depth and job.bit_depth < job.probe.bit_depth):
        cmd += ["-dither_method", "triangular"]

    # ── Sample rate ──
    target_rate = resolve_sample_rate(spec, job.sample_rate) if job.sample_rate else 0
    if target_rate and target_rate != job.probe.sample_rate:
        cmd += ["-ar", str(target_rate)]

    # ── Container ──
    if spec.container:
        cmd += ["-f", spec.container]

    # FFmpeg writes ID3v2.4 by default, which Windows Explorer and a number of
    # hardware players cannot read. 2.3 is the compatible choice for MP3.
    if spec.key == "MP3":
        cmd += ["-id3v2_version", "3"]

    cmd.append(str(dest))
    return cmd


def run_conversion(
    job: ConversionJob,
    progress_cb: Optional[ProgressCallback] = None,
    log_cb: Optional[LogCallback] = None,
    cancel_flag: "Optional[multiprocessing.Event]" = None,
    cover: Optional[Path] = None,
    dest: Optional[Path] = None,
) -> Path:
    """
    Execute FFmpeg for *job*.  Returns the output path on success.
    Raises RuntimeError on failure or cancellation.
    Streams progress via *progress_cb*; never buffers the full stderr.
    """
    if dest is None:
        dest = reserve_dest(job)
    cmd = build_ffmpeg_command(job, cover=cover, dest=dest)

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
        **no_window(),
    )

    # Drain stderr in a background thread to prevent pipe deadlock.
    # Only the tail is ever reported, so don't retain the whole stream.
    stderr_lines: collections.deque[str] = collections.deque(maxlen=50)

    def _drain_stderr() -> None:
        assert proc.stderr is not None
        for line in proc.stderr:
            stderr_lines.append(line.rstrip("\n"))

    stderr_thread = threading.Thread(target=_drain_stderr, daemon=True)
    stderr_thread.start()

    last_speed = ""
    last_output = time.monotonic()
    try:
        assert proc.stdout is not None
        for raw_line in proc.stdout:
            last_output = time.monotonic()
            # Cancellation check — terminate FFmpeg and remove partial output.
            if cancel_flag is not None and cancel_flag.is_set():
                proc.terminate()
                _wait_proc(proc)
                _remove_if_exists(dest)
                raise RuntimeError("Cancelled")

            if time.monotonic() - last_output > _STALL_TIMEOUT_S:
                proc.terminate()
                _wait_proc(proc)
                _remove_if_exists(dest)
                raise RuntimeError(
                    f"FFmpeg produced no progress for {_STALL_TIMEOUT_S:.0f}s — "
                    f"giving up on {job.source_path.name}"
                )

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
        tail = "\n".join(list(stderr_lines)[-20:])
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
