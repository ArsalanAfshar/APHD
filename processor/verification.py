from __future__ import annotations

import hashlib
from pathlib import Path


def sha256_file(path: Path, chunk_bytes: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(chunk_bytes):
            digest.update(chunk)
    return digest.hexdigest()


def verify_file(path: Path, *, max_bytes: int, expected_bytes: int | None = None) -> tuple[int, str]:
    if not path.is_file():
        raise ValueError("Downloaded media is missing")
    size = path.stat().st_size
    if size <= 0:
        raise ValueError("Downloaded media is empty")
    if size > max_bytes:
        raise ValueError(f"Media exceeds configured cap ({size} > {max_bytes} bytes)")
    if expected_bytes and expected_bytes > 0:
        # Extractor size estimates may differ slightly for segmented formats; only reject gross mismatches.
        tolerance = max(5 * 1024 * 1024, int(expected_bytes * 0.05))
        if abs(size - expected_bytes) > tolerance:
            raise ValueError(f"Downloaded size differs materially from metadata ({size} vs {expected_bytes})")
    return size, sha256_file(path)
