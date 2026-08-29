"""Settings round-trip and tolerance for stale/corrupt files."""
import json

import pytest

from audiomorph.gui import settings


@pytest.fixture(autouse=True)
def isolated_config(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "config_path", lambda: tmp_path / "settings.json")


def test_round_trip():
    settings.save({"format": "FLAC", "workers": 6})
    assert settings.load() == {"format": "FLAC", "workers": 6}


def test_missing_file_is_empty():
    assert settings.load() == {}


def test_corrupt_file_is_ignored(tmp_path):
    (tmp_path / "settings.json").write_text("{not json")
    assert settings.load() == {}


def test_non_dict_is_ignored(tmp_path):
    (tmp_path / "settings.json").write_text("[1, 2, 3]")
    assert settings.load() == {}


def test_save_never_raises(monkeypatch, tmp_path):
    """Losing preferences must not break a conversion run."""
    monkeypatch.setattr(settings, "config_path",
                        lambda: tmp_path / "nope" / "\0bad" / "s.json")
    settings.save({"a": 1})          # must not raise


def test_write_is_atomic(tmp_path):
    settings.save({"first": True})
    settings.save({"second": True})
    assert settings.load() == {"second": True}
    assert not list(tmp_path.glob("*.tmp")), "temp file left behind"
