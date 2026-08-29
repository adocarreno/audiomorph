import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

HAS_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
needs_ffmpeg = pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg/ffprobe not on PATH")


@pytest.fixture(scope="session")
def tone_flac(tmp_path_factory):
    """A short 24-bit / 48 kHz FLAC."""
    if not HAS_FFMPEG:
        pytest.skip("ffmpeg not available")
    d = tmp_path_factory.mktemp("fixtures")
    out = d / "tone.flac"
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "sine=f=440:d=1:r=48000",
         "-af", "aformat=s32", "-c:a", "flac", "-sample_fmt", "s32",
         "-bits_per_raw_sample", "24", str(out)],
        check=True,
    )
    return out


@pytest.fixture(scope="session")
def cover_jpg(tmp_path_factory):
    if not HAS_FFMPEG:
        pytest.skip("ffmpeg not available")
    out = tmp_path_factory.mktemp("fixtures") / "cover.jpg"
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "color=c=blue:s=300x300:d=1",
         "-frames:v", "1", "-c:v", "mjpeg", str(out)],
        check=True,
    )
    return out
