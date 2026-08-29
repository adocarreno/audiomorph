"""Pure format-catalogue logic — no FFmpeg needed."""
from audiomorph.engine.formats import (
    FORMATS, DEST_FORMATS, resolve_sample_rate, STANDARD_SAMPLE_RATES,
)
from audiomorph.engine.ffprobe import _codec_to_format_key


class TestSampleRates:
    def test_opus_rejects_nothing_the_ui_offers(self):
        """E1: every rate the UI shows must map to one libopus accepts."""
        opus = FORMATS["OPUS"]
        for rate in STANDARD_SAMPLE_RATES:
            assert resolve_sample_rate(opus, rate) in opus.supported_rates

    def test_opus_default_44100_snaps_to_48000(self):
        assert resolve_sample_rate(FORMATS["OPUS"], 44_100) == 48_000

    def test_unconstrained_formats_pass_through(self):
        for key in ("FLAC", "WAV", "MP3"):
            assert resolve_sample_rate(FORMATS[key], 44_100) == 44_100

    def test_legal_rate_is_untouched(self):
        assert resolve_sample_rate(FORMATS["OPUS"], 24_000) == 24_000


class TestBitDepths:
    def test_flac_and_alac_do_not_advertise_32(self):
        """E2: both encoders silently write 24 when asked for 32."""
        assert 32 not in FORMATS["FLAC"].bit_depths
        assert 32 not in FORMATS["ALAC"].bit_depths

    def test_pcm_formats_keep_32(self):
        assert 32 in FORMATS["WAV"].bit_depths
        assert 32 in FORMATS["AIFF"].bit_depths

    def test_default_depth_is_offered(self):
        for spec in FORMATS.values():
            if spec.bit_depths:
                assert spec.default_bit_depth in spec.bit_depths


class TestCatalogue:
    def test_ape_is_not_a_destination(self):
        assert "APE" not in DEST_FORMATS

    def test_every_dest_format_can_encode(self):
        assert all(s.can_encode for s in DEST_FORMATS.values())

    def test_cover_art_mode_is_known(self):
        assert all(s.cover_art in ("", "ffmpeg", "mutagen") for s in FORMATS.values())

    def test_alac_maps_explicitly_not_by_coincidence(self):
        """U2: ALAC used to resolve only because upper() happened to match."""
        assert _codec_to_format_key("alac", ".m4a") == "ALAC"

    def test_pcm_maps_by_container(self):
        assert _codec_to_format_key("pcm_s16le", ".wav") == "WAV"
        assert _codec_to_format_key("pcm_s16be", ".aiff") == "AIFF"
