"""Popularity scoring utilities for ranking Zotero add-ons."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from ..config.constants import ContentTypes

RECENT_WINDOW_DAYS = 180
MIN_SPAN_DAYS = 30
FRESH_DAYS = 180
MILD_DECAY_END_DAYS = 365
MILD_DECAY_FLOOR = 0.85
DECAY_HALF_LIFE_DAYS = 730
MIN_FRESHNESS = 0.30
ARCHIVED_MULTIPLIER = 0.5
HISTORICAL_RATE_FLOOR_RATIO = 0.3
STAR_WEIGHT = 0.45
DOWNLOAD_WEIGHT = 0.55


def _coerce_non_negative_int(value: Any, *, strict: bool = False) -> int:
    """Convert numeric input to a non-negative integer."""
    if value is None:
        return 0
    if isinstance(value, bool):
        if strict:
            raise TypeError("Boolean is not a valid integer metric")
        return 0
    if isinstance(value, int):
        return max(0, value)
    if isinstance(value, float):
        if not math.isfinite(value):
            if strict:
                raise ValueError("Non-finite float is not a valid integer metric")
            return 0
        return max(0, int(value))
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return 0
        try:
            return max(0, int(stripped))
        except ValueError:
            if strict:
                raise
            return 0
    if strict:
        raise TypeError(f"Unsupported integer metric type: {type(value).__name__}")
    return 0


def _coerce_optional_str(value: Any) -> str:
    """Validate optional string fields during deserialization."""
    if value is None:
        return ""
    if not isinstance(value, str):
        raise TypeError(f"Expected str or None, got {type(value).__name__}")
    return value


@dataclass(frozen=True)
class DownloadStats:
    """Aggregated XPI download statistics from recent GitHub releases."""

    total_downloads: int = 0
    recent_downloads_180d: int = 0
    latest_release_at: str = ""
    oldest_release_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Serialize stats to JSON-friendly dict."""
        return {
            "total_downloads": self.total_downloads,
            "recent_downloads_180d": self.recent_downloads_180d,
            "latest_release_at": self.latest_release_at,
            "oldest_release_at": self.oldest_release_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> DownloadStats:
        """Deserialize stats from dict."""
        return cls(
            total_downloads=_coerce_non_negative_int(
                data.get("total_downloads", 0), strict=True
            ),
            recent_downloads_180d=_coerce_non_negative_int(
                data.get("recent_downloads_180d", 0), strict=True
            ),
            latest_release_at=_coerce_optional_str(data.get("latest_release_at")),
            oldest_release_at=_coerce_optional_str(data.get("oldest_release_at")),
        )


def parse_iso_datetime(value: str | None) -> datetime | None:
    """Parse an ISO-8601 timestamp string into a UTC-aware datetime."""
    if not value or not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _is_xpi_asset(asset: dict[str, Any]) -> bool:
    """Return True if a GitHub release asset represents a Zotero XPI package."""
    asset_name = asset.get("name")
    if isinstance(asset_name, str) and asset_name.lower().endswith(".xpi"):
        return True
    return asset.get("content_type") == ContentTypes.XPI


def summarize_release_downloads(
    releases: Sequence[dict[str, Any]],
    now: datetime | None = None,
) -> DownloadStats:
    """Aggregate `.xpi` download counts and release date bounds from GitHub releases."""
    current_time = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    cutoff = current_time - timedelta(days=RECENT_WINDOW_DAYS)

    total_downloads = 0
    recent_downloads_180d = 0
    latest_dt: datetime | None = None
    latest_str = ""
    oldest_dt: datetime | None = None
    oldest_str = ""

    for release in releases:
        if not isinstance(release, dict) or release.get("draft") is True:
            continue

        pub_str = release.get("published_at") or release.get("created_at") or ""
        pub_dt = parse_iso_datetime(pub_str if isinstance(pub_str, str) else None)

        assets = release.get("assets")
        xpi_downloads = 0
        if isinstance(assets, list):
            for asset in assets:
                if not isinstance(asset, dict) or not _is_xpi_asset(asset):
                    continue
                xpi_downloads += _coerce_non_negative_int(
                    asset.get("download_count", 0)
                )

        total_downloads += xpi_downloads

        if pub_dt is not None:
            normalized_str = (
                pub_str if isinstance(pub_str, str) else pub_dt.isoformat()
            )
            if latest_dt is None or pub_dt > latest_dt:
                latest_dt = pub_dt
                latest_str = normalized_str
            if oldest_dt is None or pub_dt < oldest_dt:
                oldest_dt = pub_dt
                oldest_str = normalized_str
            if pub_dt >= cutoff:
                recent_downloads_180d += xpi_downloads

    return DownloadStats(
        total_downloads=total_downloads,
        recent_downloads_180d=recent_downloads_180d,
        latest_release_at=latest_str,
        oldest_release_at=oldest_str,
    )


def calculate_popularity_score(
    stars: Any,
    download_stats: DownloadStats | None = None,
    *,
    archived: bool = False,
    fallback_release_date: str | None = None,
    now: datetime | None = None,
) -> float:
    """Calculate a popularity score from stars, download velocity, and freshness."""
    current_time = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    safe_stars = _coerce_non_negative_int(stars)

    stats_latest_dt = parse_iso_datetime(
        download_stats.latest_release_at if download_stats else None
    )
    fallback_dt = parse_iso_datetime(fallback_release_date)
    if stats_latest_dt is not None and fallback_dt is not None:
        latest_dt: datetime | None = max(stats_latest_dt, fallback_dt)
    else:
        latest_dt = stats_latest_dt or fallback_dt

    oldest_dt = parse_iso_datetime(
        download_stats.oldest_release_at if download_stats else None
    )

    last_release_days = (
        max(0, (current_time - latest_dt).days) if latest_dt is not None else 9999
    )
    span_days = (
        max(1, (current_time - oldest_dt).days) if oldest_dt is not None else 1
    )

    if download_stats is not None:
        recent_window = min(max(span_days, MIN_SPAN_DAYS), RECENT_WINDOW_DAYS)
        recent_rate = max(0, download_stats.recent_downloads_180d) / recent_window
        all_rate = max(0, download_stats.total_downloads) / max(
            span_days, MIN_SPAN_DAYS
        )
        effective_rate = max(recent_rate, HISTORICAL_RATE_FLOOR_RATIO * all_rate)
    else:
        effective_rate = 0.0

    base = STAR_WEIGHT * math.log1p(safe_stars) + DOWNLOAD_WEIGHT * math.log1p(
        effective_rate
    )

    if last_release_days <= FRESH_DAYS:
        freshness = 1.0
    elif last_release_days <= MILD_DECAY_END_DAYS:
        freshness = 1.0 - (1.0 - MILD_DECAY_FLOOR) * (
            last_release_days - FRESH_DAYS
        ) / (MILD_DECAY_END_DAYS - FRESH_DAYS)
    else:
        freshness = max(
            MIN_FRESHNESS,
            MILD_DECAY_FLOOR
            * math.exp(
                -(last_release_days - MILD_DECAY_END_DAYS) / DECAY_HALF_LIFE_DAYS
            ),
        )

    if archived:
        freshness *= ARCHIVED_MULTIPLIER

    return round(base * freshness * 10, 2)
