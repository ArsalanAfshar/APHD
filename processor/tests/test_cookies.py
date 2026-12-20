from __future__ import annotations

from pathlib import Path

import pytest

from processor.source.cookies import cookiefile_from_env


def test_cookiefile_unset_returns_none(monkeypatch):
    monkeypatch.delenv("PORN_COOKIES_FILE", raising=False)
    assert cookiefile_from_env() is None


def test_cookiefile_returns_existing_path(monkeypatch, tmp_path: Path):
    cookie_file = tmp_path / "cookies.txt"
    cookie_file.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
    monkeypatch.setenv("PORN_COOKIES_FILE", str(cookie_file))
    assert cookiefile_from_env() == str(cookie_file)


def test_cookiefile_rejects_missing_path(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("PORN_COOKIES_FILE", str(tmp_path / "missing.txt"))
    with pytest.raises(ValueError, match="does not point to a readable cookie file"):
        cookiefile_from_env()
