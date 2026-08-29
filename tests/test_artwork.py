"""Cover-art discovery, embedding and the copy fallback."""
import pytest

from conftest import needs_ffmpeg
from audiomorph.engine import artwork
from audiomorph.engine.convert import ConversionJob, run_conversion
from audiomorph.engine.ffprobe import probe_file
from audiomorph.engine.formats import FORMATS


class TestSidecarDiscovery:
    def test_prefers_cover_over_folder(self, tmp_path):
        for name in ("folder.jpg", "cover.jpg", "front.jpg"):
            (tmp_path / name).write_bytes(b"\xff\xd8ff")
        artwork._dir_cache.clear()
        assert artwork.find_sidecar_art(tmp_path).name == "cover.jpg"

    def test_matches_windows_media_player_names(self, tmp_path):
        (tmp_path / "AlbumArt_{ABC-123}_Large.jpg").write_bytes(b"\xff\xd8ff")
        artwork._dir_cache.clear()
        assert artwork.find_sidecar_art(tmp_path) is not None

    def test_ignores_unrelated_images(self, tmp_path):
        (tmp_path / "band_photo.jpg").write_bytes(b"\xff\xd8ff")
        artwork._dir_cache.clear()
        assert artwork.find_sidecar_art(tmp_path) is None

    def test_empty_folder(self, tmp_path):
        artwork._dir_cache.clear()
        assert artwork.find_sidecar_art(tmp_path) is None

    def test_result_is_cached(self, tmp_path, monkeypatch):
        (tmp_path / "cover.jpg").write_bytes(b"\xff\xd8ff")
        artwork._dir_cache.clear()
        calls = []
        real = type(tmp_path).iterdir
        monkeypatch.setattr(type(tmp_path), "iterdir",
                            lambda self: (calls.append(1), real(self))[1])
        for _ in range(50):
            artwork.find_sidecar_art(tmp_path)
        assert len(calls) == 1, "directory rescanned per lookup"


class TestFolderCopy:
    @needs_ffmpeg
    def test_written_once_and_never_overwrites(self, tmp_path, cover_jpg):
        src_dir = tmp_path / "src"; src_dir.mkdir()
        out = tmp_path / "out"; out.mkdir()
        sidecar = src_dir / "cover.jpg"
        sidecar.write_bytes(cover_jpg.read_bytes())
        artwork._copied_dirs.clear()

        first = artwork.copy_art_to_folder(out, src_dir / "a.flac", sidecar)
        assert first is not None and first.exists()

        artwork._copied_dirs.clear()          # simulate another worker process
        again = artwork.copy_art_to_folder(out, src_dir / "b.flac", sidecar)
        assert again is None, "existing image was overwritten"

    def test_no_art_available(self, tmp_path):
        artwork._copied_dirs.clear()
        assert artwork.copy_art_to_folder(tmp_path, tmp_path / "x.flac", None) is None


class TestImageIntrospection:
    def test_png_dimensions(self):
        import struct
        png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 8 + struct.pack(">II", 640, 480)
        assert artwork._image_size(png) == (640, 480)

    def test_garbage_is_not_fatal(self):
        assert artwork._image_size(b"not an image") == (0, 0)

    def test_mime_sniffing(self):
        assert artwork._sniff_mime(b"\x89PNG\r\n\x1a\n") == "image/png"
        assert artwork._sniff_mime(b"\xff\xd8\xff") == "image/jpeg"


@needs_ffmpeg
@pytest.mark.parametrize("fmt", ["FLAC", "MP3", "M4A", "ALAC", "OGG", "OPUS"])
def test_sidecar_art_reaches_every_capable_format(fmt, tone_flac, cover_jpg, tmp_path):
    src_dir = tmp_path / "album"; src_dir.mkdir()
    src = src_dir / "track.flac"; src.write_bytes(tone_flac.read_bytes())
    (src_dir / "cover.jpg").write_bytes(cover_jpg.read_bytes())
    artwork._dir_cache.clear()

    probe = probe_file(src)
    spec = FORMATS[fmt]
    rate = 48_000 if fmt == "OPUS" else probe.sample_rate
    job = ConversionJob(source_path=src, dest_dir=tmp_path / fmt, dest_format_key=fmt,
                        probe=probe, bit_depth=spec.default_bit_depth or 16,
                        sample_rate=rate, bitrate_kbps=192, embed_cover_art=True)
    cover = artwork.find_sidecar_art(src_dir)
    dest = run_conversion(job, cover=cover)
    if spec.cover_art == "mutagen":
        data, mime = artwork.resolve_art(src, cover)
        artwork.embed_picture(dest, data, mime)

    assert artwork.read_embedded_art(dest) is not None, f"{fmt}: art did not survive"
