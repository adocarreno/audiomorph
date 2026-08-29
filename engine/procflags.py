"""
Subprocess flags shared by every FFmpeg/ffprobe call.

Without these, each spawn pops a console window on Windows. A 1000-file run
means one flash per probe plus one to three per job — thousands of windows
stealing focus, which makes large queues unusable there.
"""
from __future__ import annotations

import subprocess
import sys


def no_window() -> dict:
    """Keyword arguments that suppress the console window on Windows."""
    if sys.platform != "win32":
        return {}

    startupinfo = subprocess.STARTUPINFO()
    startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    return {
        "startupinfo": startupinfo,
        "creationflags": subprocess.CREATE_NO_WINDOW,
    }
