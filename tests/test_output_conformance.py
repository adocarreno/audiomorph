"""
Encoded output must match what was asked for.

E2 shipped because nothing ever re-read the file: FLAC and ALAC accepted a
32-bit request and wrote 24. These tests re-probe every output.
"""
import json
import subprocess
from pathlib import Path

import pytest

from conftest import needs_ffmpeg
from audiomorph.engine.convert import ConversionJob, run_conversion
from audiomorph.engine.ffprobe import probe_file
from audiomorph.engine.formats import DEST_FORMATS, resolve_sample_rate


def stream_info(path: Path) -> dict:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a:0", "-print_format", "json",
         "-show_streams", str(path)],
        capture_output=True, text=True, check=True,
    ).stdout
    return json.loads(out)["streams"][0]


@needs_ffmpeg
@pytest.mark.parametrize("fmt", sorted(DEST_FORMATS))
def test_every_format_encodes(fmt, tone_flac, tmp_path):
    probe = probe_file(tone_flac)
    spec = DEST_FORMATS[fmt]
    job = ConversionJob(source_path=tone_flac, dest_dir=tmp_path / fmt,
                        dest_format_key=fmt, probe=probe,
                        bit_depth=spec.default_bit_depth,
                        sample_rate=probe.sample_rate,
                        bitrate_kbps=192, embed_cover_art=False)
    dest = run_conversion(job)
    assert dest.exists() and dest.stat().st_size > 0


@needs_ffmpeg
@pytest.mark.parametrize("fmt", ["FLAC", "ALAC", "WAV", "AIFF"])
def test_delivered_bit_depth_matches_request(fmt, tone_flac, tmp_path):
    """E2 regression: every advertised depth must actually come back."""
    probe = probe_file(tone_flac)
    for depth in DEST_FORMATS[fmt].bit_depths:
        job = ConversionJob(source_path=tone_flac, dest_dir=tmp_path / f"{fmt}{depth}",
                            dest_format_key=fmt, probe=probe, bit_depth=depth,
                            sample_rate=probe.sample_rate, embed_cover_art=False)
        info = stream_info(run_conversion(job))
        got = int(info.get("bits_per_raw_sample") or info.get("bits_per_sample") or 0)
        assert got == depth, f"{fmt}: asked {depth}-bit, got {got}-bit"


@needs_ffmpeg
def test_opus_encodes_at_every_offered_rate(tone_flac, tmp_path):
    """E1 regression: 7 of 11 rates used to fail outright."""
    from audiomorph.engine.formats import STANDARD_SAMPLE_RATES
    probe = probe_file(tone_flac)
    for rate in STANDARD_SAMPLE_RATES:
        job = ConversionJob(source_path=tone_flac, dest_dir=tmp_path / f"o{rate}",
                            dest_format_key="OPUS", probe=probe,
                            sample_rate=rate, bitrate_kbps=128, embed_cover_art=False)
        dest = run_conversion(job)          # must not raise
        assert dest.exists()


@needs_ffmpeg
def test_lossless_roundtrip_is_bit_perfect(tone_flac, tmp_path):
    from audiomorph.engine.verify import verify_bit_perfect
    probe = probe_file(tone_flac)
    job = ConversionJob(source_path=tone_flac, dest_dir=tmp_path, dest_format_key="WAV",
                        probe=probe, bit_depth=probe.bit_depth,
                        sample_rate=probe.sample_rate, embed_cover_art=False)
    ok, msg = verify_bit_perfect(tone_flac, run_conversion(job))
    assert ok, msg


@needs_ffmpeg
def test_multi_track_source_converts_the_default_stream(tone_flac, tmp_path):
    """
    A file whose default audio track is not the first: the queue shows the
    default track's metadata, so that is the track that must be converted.
    """
    other = tmp_path / "other.flac"
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "sine=f=200:d=1:r=44100",
         "-c:a", "flac", str(other)], check=True)
    multi = tmp_path / "multi.mka"
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-i", str(other), "-i", str(tone_flac),
         "-map", "0:a", "-map", "1:a", "-c:a", "copy",
         "-disposition:a:0", "0", "-disposition:a:1", "default", str(multi)], check=True)

    probe = probe_file(multi)
    assert probe.audio_stream_count == 2
    assert probe.audio_index == 1, "did not prefer the default-disposition stream"

    job = ConversionJob(source_path=multi, dest_dir=tmp_path / "out",
                        dest_format_key="FLAC", probe=probe, bit_depth=16,
                        sample_rate=probe.sample_rate, embed_cover_art=False)
    info = stream_info(run_conversion(job))
    assert int(info["sample_rate"]) == probe.sample_rate
