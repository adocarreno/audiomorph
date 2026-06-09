"""Application bootstrap: FFmpeg detection, appearance, window launch."""
from __future__ import annotations

import shutil
import sys

import customtkinter as ctk


def run() -> int:
    ctk.set_appearance_mode("System")
    ctk.set_default_color_theme("blue")

    from .main_window import MainWindow

    ffmpeg_ok = _check_ffmpeg()

    app = MainWindow(ffmpeg_ok=ffmpeg_ok)

    if not ffmpeg_ok:
        # Show the blocking dialog after the window is ready.
        from .dialogs import FFmpegMissingDialog
        app.after(200, lambda: FFmpegMissingDialog(app))

    app.mainloop()
    return 0


def _check_ffmpeg() -> bool:
    return shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None
