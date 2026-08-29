"""Mutagen-based ReplayGain stripping across container types."""
from __future__ import annotations

from pathlib import Path

try:
    from mutagen.apev2 import APEv2File
    from mutagen.flac import FLAC
    from mutagen.mp3 import MP3
    from mutagen.mp4 import MP4
    from mutagen.oggvorbis import OggVorbis
    from mutagen.oggopus import OggOpus
    MUTAGEN_AVAILABLE = True
except ImportError:
    MUTAGEN_AVAILABLE = False


# Vorbis-comment tag names to strip (case-insensitive compare).
_VORBIS_RG_LOWER: frozenset[str] = frozenset({
    "replaygain_track_gain",
    "replaygain_track_peak",
    "replaygain_album_gain",
    "replaygain_album_peak",
    "replaygain_reference_loudness",
    "replaygain_track_range",
    "replaygain_album_range",
    "r128_track_gain",
    "r128_album_gain",
})

# iTunes freeform atom keys (exact match, case-insensitive).
_MP4_RG_LOWER: frozenset[str] = frozenset({
    "----:com.apple.itunes:replaygain_track_gain",
    "----:com.apple.itunes:replaygain_track_peak",
    "----:com.apple.itunes:replaygain_album_gain",
    "----:com.apple.itunes:replaygain_album_peak",
    "----:com.apple.itunes:replaygain_reference_loudness",
    "----:com.apple.itunes:itunenorm",
})


def strip_replaygain(path: Path) -> tuple[bool, list[str]]:
    """
    Strip all ReplayGain (and R128) tags from *path* using mutagen.

    Returns (any_stripped: bool, list_of_tag_names_removed).
    Raises RuntimeError if mutagen is not installed or the file cannot be opened.
    """
    if not MUTAGEN_AVAILABLE:
        raise RuntimeError(
            "mutagen is not installed — run: pip install mutagen"
        )

    ext = path.suffix.lower()
    try:
        if ext == ".flac":
            return _strip_vorbis(FLAC(path), path)
        if ext == ".mp3":
            return _strip_id3(path)
        if ext == ".ogg":
            return _strip_vorbis(OggVorbis(path), path)
        if ext == ".opus":
            return _strip_vorbis(OggOpus(path), path)
        if ext == ".m4a":
            return _strip_mp4(path)
        # WAV / AIFF: ReplayGain rarely present in these containers; skip.
        return False, []
    except Exception as exc:
        raise RuntimeError(f"mutagen failed on {path.name}: {exc}") from exc


# ── Per-container helpers ─────────────────────────────────────────────────────

def _strip_vorbis(audio, path: Path) -> tuple[bool, list[str]]:
    to_remove = [
        k for k in audio.keys()
        if k.lower() in _VORBIS_RG_LOWER
        or k.lower().startswith("replaygain_")
        or k.lower().startswith("r128_")
    ]
    for k in to_remove:
        del audio[k]
    if to_remove:
        audio.save()
    return bool(to_remove), to_remove


def _strip_id3(path: Path) -> tuple[bool, list[str]]:
    """
    Strip ReplayGain from an MP3.

    It arrives three ways in the wild and all three must go, or the tool
    reports success while players still apply gain:
      - TXXX frames  (foobar2000, most taggers)
      - RVA2 frames  (the ID3v2.4 relative-volume frame)
      - APEv2 tags   (mp3gain) — a separate block mutagen.mp3 cannot even see
    """
    removed: list[str] = []

    audio = MP3(path)
    if audio.tags is not None:
        to_remove = [
            key for key in list(audio.tags.keys())
            if (
                key.startswith("TXXX:") and (
                    "replaygain" in key.lower() or "r128" in key.lower()
                )
            ) or key.startswith("RVA2")
        ]
        for key in to_remove:
            del audio.tags[key]
        if to_remove:
            audio.save()
        removed += to_remove

    removed += _strip_apev2(path)
    return bool(removed), removed


def _strip_apev2(path: Path) -> list[str]:
    """Remove APEv2 ReplayGain keys (mp3gain writes these alongside ID3)."""
    try:
        audio = APEv2File(path)
    except Exception:   # APENoHeaderError and anything else unreadable
        return []

    if audio is None or audio.tags is None:
        return []

    to_remove = [
        key for key in list(audio.tags.keys())
        if "replaygain" in key.lower()
        or "mp3gain" in key.lower()
        or key.lower().startswith("r128_")
    ]
    if not to_remove:
        return []

    for key in to_remove:
        del audio.tags[key]
    try:
        audio.save()
    except Exception:
        return []
    return [f"APEv2:{k}" for k in to_remove]


def _strip_mp4(path: Path) -> tuple[bool, list[str]]:
    audio = MP4(path)
    if audio.tags is None:
        return False, []

    to_remove: list[str] = []
    for key in list(audio.tags.keys()):
        low = key.lower()
        if low in _MP4_RG_LOWER or (
            key.startswith("----:") and (
                "replaygain" in low or "r128" in low or "itunenorm" in low
            )
        ):
            to_remove.append(key)

    for key in to_remove:
        del audio.tags[key]
    if to_remove:
        audio.save()
    return bool(to_remove), to_remove
