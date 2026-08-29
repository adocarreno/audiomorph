"""FFmpeg command construction — pure, no subprocess."""
from pathlib import Path

import pytest

from audiomorph.engine.convert import ConversionJob, build_ffmpeg_command
from audiomorph.engine.ffprobe import ProbeResult


def probe(**kw):
    base = dict(path=Path("/src/a.flac"), codec_name="flac", format_key="FLAC",
                duration_s=10.0, sample_rate=44_100, bit_depth=16,
                channels=2, bit_rate_kbps=900, has_cover_art=False,
                audio_index=0, audio_stream_count=1)
    base.update(kw)
    return ProbeResult(**base)


def job(fmt="FLAC", **kw):
    kw.setdefault("probe", probe())
    return ConversionJob(source_path=Path("/src/a.flac"), dest_dir=Path("/out"),
                         dest_format_key=fmt, **kw)


def flag_value(cmd, flag):
    return cmd[cmd.index(flag) + 1] if flag in cmd else None


class TestSampleRate:
    def test_opus_never_gets_an_illegal_rate(self):
        """E1: -ar 44100 made libopus fail outright."""
        cmd = build_ffmpeg_command(job("OPUS", sample_rate=44_100))
        assert flag_value(cmd, "-ar") == "48000"

    def test_no_ar_when_rate_already_matches(self):
        cmd = build_ffmpeg_command(job("FLAC", sample_rate=44_100))
        assert "-ar" not in cmd


class TestDither:
    def test_dither_applied_when_reducing_depth(self):
        """E3: swresample defaults to no dither, so 24->16 truncated."""
        cmd = build_ffmpeg_command(job("FLAC", bit_depth=16, probe=probe(bit_depth=24)))
        assert flag_value(cmd, "-dither_method") == "triangular"

    def test_no_dither_when_depth_unchanged(self):
        cmd = build_ffmpeg_command(job("FLAC", bit_depth=24, probe=probe(bit_depth=24)))
        assert "-dither_method" not in cmd

    def test_no_dither_when_source_depth_unknown(self):
        cmd = build_ffmpeg_command(job("FLAC", bit_depth=16, probe=probe(bit_depth=0)))
        assert "-dither_method" not in cmd


class TestCoverArt:
    def test_source_art_is_carried_and_stream_copied(self):
        cmd = build_ffmpeg_command(job("FLAC", probe=probe(has_cover_art=True)))
        assert "0:v?" in cmd and "attached_pic" in cmd
        assert flag_value(cmd, "-c:v") == "copy"

    def test_sidecar_used_when_source_has_none(self):
        cmd = build_ffmpeg_command(job("MP3"), cover=Path("/src/cover.jpg"))
        assert "/src/cover.jpg" in cmd and "1:v" in cmd

    def test_source_art_wins_over_sidecar(self):
        cmd = build_ffmpeg_command(job("FLAC", probe=probe(has_cover_art=True)),
                                   cover=Path("/src/cover.jpg"))
        assert "/src/cover.jpg" not in cmd
        assert "0:v?" in cmd

    def test_wav_drops_art_explicitly(self):
        """WAV errors if a picture is mapped into it."""
        cmd = build_ffmpeg_command(job("WAV", probe=probe(has_cover_art=True)),
                                   cover=Path("/src/cover.jpg"))
        assert "-vn" in cmd and "attached_pic" not in cmd

    def test_ogg_defers_to_the_mutagen_path(self):
        cmd = build_ffmpeg_command(job("OGG"), cover=Path("/src/cover.jpg"))
        assert "attached_pic" not in cmd and "-vn" in cmd

    def test_disabled_means_no_art_anywhere(self):
        cmd = build_ffmpeg_command(job("FLAC", embed_cover_art=False,
                                       probe=probe(has_cover_art=True)),
                                   cover=Path("/src/cover.jpg"))
        assert "attached_pic" not in cmd


class TestOutputLayout:
    def test_tree_preserved_when_root_given(self):
        j = ConversionJob(source_path=Path("/lib/Artist/Album/01.flac"),
                          dest_dir=Path("/out"), dest_format_key="MP3",
                          probe=probe(), source_root=Path("/lib"))
        assert j.out_dir() == Path("/out/Artist/Album")

    def test_flat_without_root(self):
        j = ConversionJob(source_path=Path("/lib/Artist/Album/01.flac"),
                          dest_dir=Path("/out"), dest_format_key="MP3", probe=probe())
        assert j.out_dir() == Path("/out")

    def test_unrelated_source_falls_back_to_flat(self):
        j = ConversionJob(source_path=Path("/elsewhere/01.flac"),
                          dest_dir=Path("/out"), dest_format_key="MP3",
                          probe=probe(), source_root=Path("/lib"))
        assert j.out_dir() == Path("/out")


class TestStreamSelection:
    def test_maps_the_stream_the_probe_described(self):
        """A file whose default audio track is not the first must still match."""
        cmd = build_ffmpeg_command(job("FLAC", probe=probe(audio_index=2,
                                                           audio_stream_count=3)))
        assert "0:a:2" in cmd

    def test_single_stream_files_map_the_first(self):
        assert "0:a:0" in build_ffmpeg_command(job("FLAC"))
