from __future__ import annotations

import hashlib
import shutil
from pathlib import Path

import pytest

from processor.downloader import GIB, require_disk_space
from processor.ranking import rank_media
from processor.verification import verify_file


def test_sha256_and_size_verification(tmp_path: Path):
    path = tmp_path / "fixture.mp4"
    data = b"authorized fixture" * 100
    path.write_bytes(data)
    size, digest = verify_file(path, max_bytes=10_000)
    assert size == len(data)
    assert digest == hashlib.sha256(data).hexdigest()


def test_verification_rejects_oversize_and_missing_file(tmp_path: Path):
    path = tmp_path / "file.bin"
    path.write_bytes(b"123456")
    with pytest.raises(ValueError, match="exceeds"):
        verify_file(path, max_bytes=5)
    with pytest.raises(ValueError, match="missing"):
        verify_file(tmp_path / "absent", max_bytes=10)


def test_disk_budget_requires_three_copies_plus_reserve(tmp_path: Path, monkeypatch):
    usage = shutil.disk_usage(tmp_path)
    monkeypatch.setattr("processor.downloader.shutil.disk_usage", lambda _: usage._replace(free=3 * GIB + 3 * 1024))
    assert require_disk_space(tmp_path, 1024) >= 3 * 1024
    monkeypatch.setattr("processor.downloader.shutil.disk_usage", lambda _: usage._replace(free=3 * GIB + 3 * 1024 - 1))
    with pytest.raises(OSError, match="Insufficient runner disk"):
        require_disk_space(tmp_path, 1024)


def test_ranking_prefers_popular_recent_items():
    low = rank_media({"view_count": 1, "upload_date": "20000101"}, reliability=0.7)
    high = rank_media({"view_count": 1_000_000, "upload_date": "20991231"}, reliability=0.9)
    assert 0 <= low <= 1
    assert 0 <= high <= 1
    assert high > low
