# AudioMorph

Cross-platform batch audio transcoder with bit-perfect verification, built on
FFmpeg.

## Requirements

- Python 3.10+
- FFmpeg and ffprobe on `PATH` (`brew install ffmpeg`, `winget install ffmpeg`,
  `sudo apt install ffmpeg`)

## Running it

```bash
pip install .
audiomorph
```

That gives you an `audiomorph` command that works from any directory. To run
from a checkout without installing, any of these work:

```bash
python3 -m audiomorph        # from the parent directory
python3 audiomorph           # from the parent directory
python3 __main__.py          # from inside the checkout
```

`python3 -m audiomorph` only resolves when the parent directory is on
`sys.path`, which is why it has to be run from there; install the package if
you want it available everywhere.

## What it does

- **Formats** — WAV, FLAC, AIFF, ALAC, M4A/AAC, MP3, OGG Vorbis, Opus out;
  those plus APE, WavPack, TTA, Musepack and others in.
- **Bit-perfect verification** — decodes source and output to PCM with
  normalised frame boundaries and compares per-frame MD5, so a lossless
  round-trip can be proven rather than assumed.
- **Cover art** — embedded from the file's own picture, falling back to a
  `cover` / `folder` / `front` image in the source folder. Formats that cannot
  carry one (WAV, AIFF) get the image copied into the output folder instead.
- **ReplayGain stripping** — removes TXXX, RVA2 and APEv2 tags so playback
  levels are untouched.
- **Concurrency** — one process per worker, cancellable mid-run, with the
  queue safe at thousands of files.

Settings persist between sessions in the platform config directory.

## Development

```bash
python3 -m pytest tests -q
```

69 tests, under five seconds. The engine layer (`engine/`) has no GUI
dependencies and is testable on its own; the pure tests run without FFmpeg
installed, and the conformance tests skip themselves if it is missing.
