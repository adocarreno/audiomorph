"""
Cover-art discovery and embedding.

Two delivery paths, chosen per destination format via ``FormatSpec.cover_art``:

- ``"ffmpeg"``  FLAC / MP3 / M4A / ALAC — the picture is muxed as an
                ``attached_pic`` video stream while converting.
- ``"mutagen"`` OGG / Opus — FFmpeg cannot mux a picture into an Ogg
                container at all, so the art is written afterwards as a
                base64 ``METADATA_BLOCK_PICTURE`` vorbis comment.

Art is sourced from the file's own embedded picture first (compilations carry
per-track art that a folder cover would wrongly override), falling back to a
sidecar image in the source folder — cover.jpg, folder.png, front.jpeg, …

Destinations that cannot carry a picture at all (WAV, AIFF) instead get the
image copied into the output folder, so the artwork survives the conversion
even though the audio file itself cannot hold it.
"""
from __future__ import annotations

import os
import struct
from pathlib import Path
from typing import Optional

try:
    from mutagen.flac import FLAC, Picture
    from mutagen.mp3 import MP3
    from mutagen.mp4 import MP4, MP4Cover
    from mutagen.oggvorbis import OggVorbis
    from mutagen.oggopus import OggOpus
    MUTAGEN_AVAILABLE = True
except ImportError:
    MUTAGEN_AVAILABLE = False


# Sidecar file stems, in preference order (compared case-insensitively).
_ART_STEMS: tuple[str, ...] = (
    "cover", "folder", "front", "album",
    "albumart", "albumartsmall", "artwork", "art",
    "front cover", "scan", "thumb",
)

# Extensions in preference order. JPEG first: smaller and universally readable.
_ART_EXTS: tuple[str, ...] = (".jpg", ".jpeg", ".png")

# Refuse to embed anything absurd — this gets copied into every output file.
_MAX_ART_BYTES = 16 * 1024 * 1024

# One directory scan per folder, not per file (a 1000-track library is
# typically 50–100 folders).
_dir_cache: dict[Path, Optional[Path]] = {}


# ── Discovery ─────────────────────────────────────────────────────────────────

def find_sidecar_art(folder: Path) -> Optional[Path]:
    """
    Return the best cover image sitting next to the source file, or None.
    Result is cached per folder for the lifetime of the process.
    """
    cached = _dir_cache.get(folder)
    if cached is not None or folder in _dir_cache:
        return cached

    best: Optional[Path] = None
    best_rank = (len(_ART_STEMS), len(_ART_EXTS))

    try:
        entries = list(folder.iterdir())
    except OSError:
        entries = []

    for path in entries:
        ext = path.suffix.lower()
        if ext not in _ART_EXTS:
            continue

        rank_stem = _stem_rank(path.stem.lower())
        if rank_stem is None:
            continue

        rank = (rank_stem, _ART_EXTS.index(ext))
        if rank >= best_rank:
            continue

        try:
            if not path.is_file() or path.stat().st_size > _MAX_ART_BYTES:
                continue
        except OSError:
            continue

        best, best_rank = path, rank

    _dir_cache[folder] = best
    return best


def _stem_rank(stem: str) -> Optional[int]:
    """Preference index for a filename stem, or None if it isn't cover art."""
    for i, candidate in enumerate(_ART_STEMS):
        if stem == candidate:
            return i
    # Windows Media Player writes AlbumArt_{GUID}_Large.jpg and similar.
    if stem.startswith("albumart"):
        return len(_ART_STEMS) - 1
    return None


# ── Reading ───────────────────────────────────────────────────────────────────

def read_embedded_art(path: Path) -> Optional[tuple[bytes, str]]:
    """Return (image_bytes, mime) for *path*'s own embedded picture, or None."""
    if not MUTAGEN_AVAILABLE:
        return None

    ext = path.suffix.lower()
    try:
        if ext == ".flac":
            pictures = FLAC(path).pictures
            if pictures:
                pic = pictures[0]
                return pic.data, (pic.mime or _sniff_mime(pic.data))

        elif ext == ".mp3":
            tags = MP3(path).tags
            for key in list(tags.keys() if tags else []):
                if key.startswith("APIC"):
                    apic = tags[key]
                    return apic.data, (apic.mime or _sniff_mime(apic.data))

        elif ext in (".m4a", ".mp4", ".m4b"):
            tags = MP4(path).tags
            covers = tags.get("covr") if tags else None
            if covers:
                cover = covers[0]
                mime = ("image/png" if cover.imageformat == MP4Cover.FORMAT_PNG
                        else "image/jpeg")
                return bytes(cover), mime

        elif ext in (".ogg", ".opus"):
            audio = (OggVorbis if ext == ".ogg" else OggOpus)(path)
            blobs = audio.get("metadata_block_picture") or []
            if blobs:
                import base64
                pic = Picture(base64.b64decode(blobs[0]))
                return pic.data, (pic.mime or _sniff_mime(pic.data))

    except Exception:
        return None

    return None


def resolve_art(source: Path, sidecar: Optional[Path]) -> Optional[tuple[bytes, str]]:
    """
    Pick the art to embed: the source's own picture first, then *sidecar*.
    Returns (image_bytes, mime) or None.
    """
    embedded = read_embedded_art(source)
    if embedded and embedded[0]:
        return embedded

    if sidecar is not None:
        try:
            data = sidecar.read_bytes()
        except OSError:
            return None
        if data:
            return data, _sniff_mime(data)

    return None


# ── Writing (Ogg family) ──────────────────────────────────────────────────────

def embed_picture(dest: Path, data: bytes, mime: str) -> bool:
    """
    Write *data* into *dest* as a METADATA_BLOCK_PICTURE vorbis comment.
    Used for OGG and Opus, which FFmpeg cannot mux pictures into.

    Returns True if the picture was written.
    Raises RuntimeError if mutagen is unavailable or the file cannot be saved.
    """
    if not MUTAGEN_AVAILABLE:
        raise RuntimeError("mutagen is not installed — run: pip install mutagen")

    ext = dest.suffix.lower()
    if ext not in (".ogg", ".opus"):
        return False

    import base64

    width, height = _image_size(data)

    pic = Picture()
    pic.data = data
    pic.type = 3            # front cover
    pic.mime = mime
    pic.width = width
    pic.height = height
    pic.depth = 24

    try:
        audio = (OggVorbis if ext == ".ogg" else OggOpus)(dest)
        audio["metadata_block_picture"] = [
            base64.b64encode(pic.write()).decode("ascii")
        ]
        audio.save()
    except Exception as exc:
        raise RuntimeError(f"cover art embed failed on {dest.name}: {exc}") from exc

    return True


# ── Image introspection ───────────────────────────────────────────────────────

def _sniff_mime(data: bytes) -> str:
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    return "image/jpeg"


def _image_size(data: bytes) -> tuple[int, int]:
    """Best-effort (width, height); returns (0, 0) when it cannot be read."""
    try:
        if data[:8] == b"\x89PNG\r\n\x1a\n":
            width, height = struct.unpack(">II", data[16:24])
            return int(width), int(height)

        if data[:2] == b"\xff\xd8":   # JPEG
            i = 2
            end = len(data)
            while i + 9 < end:
                if data[i] != 0xFF:
                    i += 1
                    continue
                marker = data[i + 1]
                # SOF0-SOF3, SOF5-SOF7, SOF9-SOF11, SOF13-SOF15 carry dimensions.
                if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6,
                              0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                    height, width = struct.unpack(">HH", data[i + 5:i + 9])
                    return int(width), int(height)
                if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
                    i += 2
                    continue
                i += 2 + struct.unpack(">H", data[i + 2:i + 4])[0]
    except (struct.error, IndexError):
        pass

    return 0, 0


# ── Sidecar output (formats that cannot carry a picture at all) ───────────────

# One write attempt per output folder, however many tracks land in it.
_copied_dirs: dict[Path, Optional[Path]] = {}


def copy_art_to_folder(
    dest_dir: Path,
    source: Path,
    sidecar: Optional[Path],
) -> Optional[Path]:
    """
    Place the cover image beside the converted files, for destinations that
    cannot embed one (WAV, AIFF) or where embedding failed.

    Returns the path written, or None when there was no art to write or a
    copy is already present.

    Precedence is the reverse of embedding: the folder's own *sidecar* wins
    here. A folder-level image should be the album cover — picking the
    embedded art of whichever track happened to convert first would be
    arbitrary, and every track in a compilation would fight over the name.

    Safe to call concurrently: the file is claimed with O_EXCL, so parallel
    workers converting into the same folder write it exactly once.
    """
    if dest_dir in _copied_dirs:
        return None

    name: Optional[str] = None
    data: Optional[bytes] = None

    if sidecar is not None:
        try:
            data = sidecar.read_bytes()
            name = sidecar.name
        except OSError:
            data = None

    if data is None:
        embedded = read_embedded_art(source)
        if embedded and embedded[0]:
            data = embedded[0]
            name = "cover.png" if embedded[1] == "image/png" else "cover.jpg"

    if not data or not name:
        _copied_dirs[dest_dir] = None
        return None

    target = dest_dir / name
    try:
        fd = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
    except FileExistsError:
        _copied_dirs[dest_dir] = None      # already there — nothing to do
        return None
    except OSError:
        _copied_dirs[dest_dir] = None
        return None

    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
    except OSError:
        _remove_quietly(target)
        _copied_dirs[dest_dir] = None
        return None

    _copied_dirs[dest_dir] = target
    return target


def _remove_quietly(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass
