"""Audio format specifications and capability matrix."""
from __future__ import annotations

from dataclasses import dataclass, field

# Standard sample rates (Hz) in ascending order.
STANDARD_SAMPLE_RATES: tuple[int, ...] = (
    8_000, 11_025, 16_000, 22_050, 32_000,
    44_100, 48_000, 88_200, 96_000, 176_400, 192_000,
)


@dataclass(frozen=True)
class FormatSpec:
    key: str            # canonical identifier used throughout the app
    label: str          # display name shown in the UI
    ext: str            # output file extension (without dot)
    lossless: bool
    can_encode: bool    # False for APE (FFmpeg decode-only)

    # FFmpeg codec name. May contain '{depth}' for WAV/AIFF PCM variants.
    codec: str
    # FFmpeg muxer/container; None → FFmpeg infers from extension.
    container: str | None = None

    # Sample rates the encoder accepts. Empty → any standard rate.
    # libopus rejects everything outside its own list outright.
    supported_rates: tuple[int, ...] = ()

    # PCM bit depths the encoder actually delivers (empty → not selectable).
    # Only list depths verified to survive encoding: FFmpeg's flac and alac
    # encoders both silently write 24-bit when asked for 32.
    bit_depths: tuple[int, ...] = ()
    default_bit_depth: int = 16

    # Lossless encoder compression level.
    has_compression: bool = False
    compression_min: int = 0
    compression_max: int = 12
    compression_default: int = 5

    # Lossy CBR bitrate (kbps).
    has_bitrate: bool = False
    bitrate_options: tuple[int, ...] = ()
    default_bitrate: int = 256

    # Lossy VBR quality.
    has_quality: bool = False
    quality_label: str = "VBR Quality"
    quality_min: float = 0.0
    quality_max: float = 10.0
    quality_default: float = 5.0
    quality_step: float = 1.0
    # True when a lower value means higher quality (e.g. MP3 -q:a 0 is best).
    quality_inverted: bool = False

    # How cover art reaches this format:
    #   ""         not supported by the container (WAV) or dropped by the muxer (AIFF)
    #   "ffmpeg"   muxed as an attached_pic video stream during conversion
    #   "mutagen"  written afterwards; FFmpeg cannot mux pictures into Ogg
    cover_art: str = ""


# ── Format catalogue ──────────────────────────────────────────────────────────

_CATALOGUE: list[FormatSpec] = [
    FormatSpec(
        key="WAV", label="WAV", ext="wav",
        lossless=True, can_encode=True,
        codec="pcm_s{depth}le", container="wav",
        bit_depths=(16, 24, 32), default_bit_depth=16,
    ),
    FormatSpec(
        key="FLAC", label="FLAC", ext="flac",
        lossless=True, can_encode=True,
        codec="flac", container="flac",
        bit_depths=(16, 24), default_bit_depth=16,
        has_compression=True, compression_min=0, compression_max=12, compression_default=5,
        cover_art="ffmpeg",
    ),
    FormatSpec(
        key="APE", label="APE (Monkey's Audio)", ext="ape",
        lossless=True, can_encode=False,   # FFmpeg cannot encode APE
        codec="ape",
        bit_depths=(16, 24), default_bit_depth=16,
    ),
    FormatSpec(
        key="AIFF", label="AIFF", ext="aiff",
        lossless=True, can_encode=True,
        codec="pcm_s{depth}be", container="aiff",
        bit_depths=(16, 24, 32), default_bit_depth=16,
    ),
    FormatSpec(
        key="ALAC", label="ALAC (Apple Lossless)", ext="m4a",
        lossless=True, can_encode=True,
        codec="alac", container="ipod",
        bit_depths=(16, 24), default_bit_depth=16,
        has_compression=True, compression_min=0, compression_max=2, compression_default=1,
        cover_art="ffmpeg",
    ),
    FormatSpec(
        key="M4A", label="M4A (AAC)", ext="m4a",
        lossless=False, can_encode=True,
        codec="aac", container="ipod",
        has_bitrate=True,
        bitrate_options=(64, 96, 128, 160, 192, 224, 256, 320),
        default_bitrate=256,
        has_quality=True,
        quality_label="VBR Quality (0.1 – 2.0)",
        quality_min=0.1, quality_max=2.0, quality_default=1.0, quality_step=0.1,
        cover_art="ffmpeg",
    ),
    FormatSpec(
        key="MP3", label="MP3", ext="mp3",
        lossless=False, can_encode=True,
        codec="libmp3lame", container="mp3",
        has_bitrate=True,
        bitrate_options=(64, 96, 128, 160, 192, 224, 256, 320),
        default_bitrate=320,
        has_quality=True,
        quality_label="VBR Quality  (0 = best … 9 = worst)",
        quality_min=0, quality_max=9, quality_default=0, quality_step=1,
        quality_inverted=True,
        cover_art="ffmpeg",
    ),
    FormatSpec(
        key="OGG", label="OGG (Vorbis)", ext="ogg",
        lossless=False, can_encode=True,
        codec="libvorbis", container="ogg",
        has_bitrate=True,
        bitrate_options=(64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 500),
        default_bitrate=192,
        has_quality=True,
        quality_label="VBR Quality  (−1 … 10)",
        quality_min=-1, quality_max=10, quality_default=5, quality_step=1,
        cover_art="mutagen",
    ),
    FormatSpec(
        key="OPUS", label="Opus", ext="opus",
        lossless=False, can_encode=True,
        codec="libopus", container="opus",
        supported_rates=(48_000, 24_000, 16_000, 12_000, 8_000),
        has_bitrate=True,
        bitrate_options=(16, 24, 32, 48, 64, 96, 128, 160, 192, 256, 320, 510),
        default_bitrate=128,
        cover_art="mutagen",
    ),
]

# Public dict: all formats by key.
FORMATS: dict[str, FormatSpec] = {f.key: f for f in _CATALOGUE}

# Encodeable formats only (destination picker).
DEST_FORMATS: dict[str, FormatSpec] = {k: v for k, v in FORMATS.items() if v.can_encode}

# Map file extension → list of possible format keys (for source heuristics).
_EXT_TO_KEYS: dict[str, list[str]] = {}
for _spec in _CATALOGUE:
    _EXT_TO_KEYS.setdefault(_spec.ext, []).append(_spec.key)
# Common extension aliases.
for _alias in ("aif", "aifc"):
    _EXT_TO_KEYS[_alias] = _EXT_TO_KEYS.get("aiff", [])

# Decode-only containers common in real libraries. FFmpeg reads all of
# these; they were rejected at validation purely for not being listed.
for _alias, _key in (
    ("wv", "WAVPACK"), ("aac", "M4A"), ("m4b", "M4A"), ("oga", "OGG"),
    ("mka", "MKA"), ("tta", "TTA"), ("caf", "WAV"), ("wma", "WMA"),
    ("dsf", "DSF"), ("dff", "DFF"), ("shn", "SHN"), ("mpc", "MPC"),
):
    _EXT_TO_KEYS.setdefault(_alias, [_key])

SUPPORTED_SOURCE_EXTENSIONS: frozenset[str] = frozenset(_EXT_TO_KEYS)


def ext_to_format_keys(ext: str) -> list[str]:
    """Return format keys that match a file extension (without dot)."""
    return _EXT_TO_KEYS.get(ext.lower().lstrip("."), [])


def resolve_sample_rate(spec: FormatSpec, requested: int) -> int:
    """
    Snap *requested* to a rate *spec*'s encoder will accept.

    libopus errors out on anything outside its list rather than resampling,
    so 44.1 kHz — the UI default — used to fail every Opus job. Picking the
    nearest legal rate (preferring the higher one on a tie) keeps the request
    honest instead of failing at encode time.
    """
    if not spec.supported_rates or requested in spec.supported_rates:
        return requested
    return min(spec.supported_rates, key=lambda r: (abs(r - requested), -r))
