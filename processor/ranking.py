from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any


def rank_media(info: dict[str, Any], *, reliability: float = 1.0, now: datetime | None = None) -> float:
    """Configurable baseline score: log popularity, freshness, and source reliability."""
    now = now or datetime.now(timezone.utc)
    views = max(0, int(info.get("view_count") or 0))
    views_score = min(1.0, math.log1p(views) / math.log1p(10_000_000))
    raw_date = str(info.get("release_timestamp") or info.get("timestamp") or "")
    freshness = 0.0
    try:
        published = datetime.fromtimestamp(float(raw_date), tz=timezone.utc)
        age_days = max(0.0, (now - published).total_seconds() / 86400)
        freshness = math.exp(-age_days / 30.0)
    except (ValueError, TypeError, OverflowError):
        upload_date = str(info.get("upload_date") or "")
        try:
            published = datetime.strptime(upload_date, "%Y%m%d").replace(tzinfo=timezone.utc)
            age_days = max(0.0, (now - published).total_seconds() / 86400)
            freshness = math.exp(-age_days / 30.0)
        except ValueError:
            pass
    reliability = min(1.0, max(0.0, reliability))
    return round(0.5 * views_score + 0.3 * freshness + 0.2 * reliability, 6)
