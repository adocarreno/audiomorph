"""
Persisted UI preferences.

Format, depth, rate, worker count and output folder reset on every launch
otherwise, which makes repeat batch work tedious. Stored as JSON in the
platform's config directory; a missing or corrupt file is simply ignored.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

_APP = "AudioMorph"


def config_path() -> Path:
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return base / _APP / "settings.json"


def load() -> dict[str, Any]:
    """Return stored settings, or {} if there are none or they are unreadable."""
    try:
        with config_path().open(encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save(values: dict[str, Any]) -> None:
    """Write settings. Never raises — losing preferences must not break a run."""
    try:
        path = config_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        with tmp.open("w", encoding="utf-8") as fh:
            json.dump(values, fh, indent=2)
        tmp.replace(path)          # atomic; never leaves a half-written file
    except Exception:
        # OSError for the usual failures, but a pathological path raises
        # ValueError before it ever reaches the filesystem. Either way,
        # preferences are not worth failing a run over.
        pass
