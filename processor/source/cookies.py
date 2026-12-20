from __future__ import annotations

import os
from pathlib import Path


def cookiefile_from_env() -> str | None:
    """Return a configured yt-dlp cookie file path without exposing its contents."""
    raw = os.environ.get("PORN_COOKIES_FILE", "").strip()
    if not raw:
        return None
    path = Path(raw).expanduser()
    if not path.is_file():
        raise ValueError("PORN_COOKIES_FILE is set but does not point to a readable cookie file")
    return str(path)
