"""Tests for popularity scoring, download statistics caching, and ranking."""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock

from zotero_scraper.cache.release_cache import CachedRelease, ReleaseCache, RepoCache
from zotero_scraper.clients.github import RepoInfo
from zotero_scraper.config.settings import ScraperConfig
from zotero_scraper.models.addon import AddonInfo
from zotero_scraper.services.cache_builder import ReleaseCacheBuilder
from zotero_scraper.services.cache_scraper import CacheScraper
from zotero_scraper.services.version_outputs import split_addon_infos_by_zotero_version
from zotero_scraper.utils.scoring import (
    DownloadStats,
    calculate_popularity_score,
    summarize_release_downloads,
)

NOW = datetime(2026, 12, 16, 0, 0, 0, tzinfo=timezone.utc)


def _iso_days_ago(days: int) -> str:
    return (NOW - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")


def test_summarize_release_downloads_filters_xpi_and_tracks_bounds() -> None:
    """Only .xpi assets count, and date bounds ignore input ordering."""
    releases = [
        {
            "tag_name": "v1.0.0",
            "published_at": _iso_days_ago(400),
            "assets": [
                {"name": "addon.XPI", "download_count": 500},
                {"name": "update.json", "download_count": 9999},
            ],
        },
        {
            "tag_name": "v2.0.0",
            "published_at": _iso_days_ago(10),
            "assets": [
                {"name": "addon-v2.xpi", "download_count": 1200},
                {"name": "source.zip", "download_count": 300},
            ],
        },
        {
            "tag_name": "v1.5.0",
            "published_at": _iso_days_ago(100),
            "assets": [
                {"name": "addon-v1.5.xpi", "download_count": 800},
            ],
        },
    ]

    stats = summarize_release_downloads(releases, now=NOW)

    assert stats.total_downloads == 2500
    assert stats.recent_downloads_180d == 2000
    assert stats.latest_release_at == _iso_days_ago(10)
    assert stats.oldest_release_at == _iso_days_ago(400)


def test_summarize_release_downloads_handles_empty_list() -> None:
    stats = summarize_release_downloads([], now=NOW)
    assert stats == DownloadStats()


def test_calculate_popularity_score_matches_calibrated_formula() -> None:
    """Verify formula output against calibrated high-popularity benchmark."""
    stats = DownloadStats(
        total_downloads=9428679,
        recent_downloads_180d=1602748,
        latest_release_at=_iso_days_ago(27),
        oldest_release_at=_iso_days_ago(914),
    )

    score = calculate_popularity_score(12438, stats, archived=False, now=NOW)

    assert score == 92.45


def test_calculate_popularity_score_smooths_new_addons_over_30_days() -> None:
    """A 1-day-old addon should use a 30-day minimum window to prevent spikes."""
    one_day_stats = DownloadStats(
        total_downloads=300,
        recent_downloads_180d=300,
        latest_release_at=_iso_days_ago(1),
        oldest_release_at=_iso_days_ago(1),
    )
    thirty_day_stats = DownloadStats(
        total_downloads=300,
        recent_downloads_180d=300,
        latest_release_at=_iso_days_ago(1),
        oldest_release_at=_iso_days_ago(30),
    )

    assert calculate_popularity_score(50, one_day_stats, now=NOW) == (
        calculate_popularity_score(50, thirty_day_stats, now=NOW)
    )


def test_calculate_popularity_score_external_mirror_uses_historical_floor() -> None:
    """Active repo with 0 recent GitHub downloads still retains 30% historical rate."""
    stats = DownloadStats(
        total_downloads=1976141,
        recent_downloads_180d=0,
        latest_release_at=_iso_days_ago(43),
        oldest_release_at=_iso_days_ago(1404),
    )

    with_history = calculate_popularity_score(5374, stats, now=NOW)
    without_downloads = calculate_popularity_score(
        5374, None, fallback_release_date=_iso_days_ago(43), now=NOW
    )

    assert with_history > without_downloads
    assert with_history == 71.92


def test_calculate_popularity_score_decays_stale_and_archived_repos() -> None:
    """Stale releases decay smoothly and archived repos are halved."""
    fresh = calculate_popularity_score(
        1000,
        DownloadStats(10000, 5000, _iso_days_ago(30), _iso_days_ago(400)),
        now=NOW,
    )
    mildly_stale = calculate_popularity_score(
        1000,
        DownloadStats(10000, 0, _iso_days_ago(270), _iso_days_ago(600)),
        now=NOW,
    )
    very_stale = calculate_popularity_score(
        1000,
        DownloadStats(10000, 0, _iso_days_ago(1500), _iso_days_ago(2000)),
        now=NOW,
    )
    archived = calculate_popularity_score(
        1000,
        DownloadStats(10000, 5000, _iso_days_ago(30), _iso_days_ago(400)),
        archived=True,
        now=NOW,
    )

    assert fresh > mildly_stale > very_stale
    assert abs(archived - fresh * 0.5) <= 0.01


def test_calculate_popularity_score_zero_inputs_returns_zero() -> None:
    assert calculate_popularity_score(0, None, now=NOW) == 0.0


def test_repo_cache_persists_download_stats(temp_dir: Path) -> None:
    """ReleaseCache should persist download_stats and skip redundant dirty marks."""
    cache = ReleaseCache(temp_dir)
    stats = DownloadStats(
        total_downloads=4200,
        recent_downloads_180d=900,
        latest_release_at="2026-12-10T00:00:00Z",
        oldest_release_at="2025-01-01T00:00:00Z",
    )

    cache.set_download_stats("owner/repo", stats)
    assert "owner/repo" in cache._dirty
    cache.save()
    assert "owner/repo" not in cache._dirty

    # Setting identical stats does not re-dirty the repo
    cache.set_download_stats("owner/repo", stats)
    assert "owner/repo" not in cache._dirty

    reloaded = ReleaseCache(temp_dir).get_repo_cache("owner/repo")
    assert reloaded.download_stats == stats


def test_repo_cache_ignores_malformed_download_stats() -> None:
    repo_cache = RepoCache.from_dict(
        {
            "last_checked": "2026-12-10T00:00:00Z",
            "download_stats": {"total_downloads": "not-a-number"},
            "checked_releases": [],
        }
    )
    assert repo_cache.download_stats is None


def test_addon_info_serializes_score_including_zero_and_version_split() -> None:
    """AddonInfo should keep score=0.0 and version splitting should preserve it."""
    zero_addon = AddonInfo(repo="owner/zero", name="Zero", score=0.0)
    data = zero_addon.to_dict()
    assert data["score"] == 0.0
    assert AddonInfo.from_dict(data).score == 0.0

    addons = [
        {
            "repo": "owner/high",
            "score": 88.5,
            "releases": [{"targetZoteroVersion": "7", "tagName": "v1"}],
        },
        {
            "repo": "owner/low",
            "score": 42.1,
            "releases": [{"targetZoteroVersion": "7", "tagName": "v1"}],
        },
    ]
    split = split_addon_infos_by_zotero_version(addons, ["7"])
    assert [item["score"] for item in split["7"]] == [88.5, 42.1]


def test_cache_builder_updates_download_stats_without_new_releases(
    temp_dir: Path,
) -> None:
    """Existing cached releases should still refresh download_stats on each run."""
    cache = ReleaseCache(temp_dir)
    cache.add_release(
        "owner/repo",
        CachedRelease(
            tag="v1.0.0",
            published_at=_iso_days_ago(5),
            xpi_asset_id=101,
            xpi_name="addon.xpi",
            xpi_download_url="https://example.com/addon.xpi",
            addon_id="addon@example.com",
            addon_version="1.0.0",
            min_zotero_version="7.0",
            max_zotero_version="7.*",
        ),
    )
    cache.save()

    config = ScraperConfig(
        input_dir=temp_dir / "addons",
        output_file=temp_dir / "out.json",
    )
    builder = ReleaseCacheBuilder(config, cache)
    builder.github = Mock()
    builder.github.get_releases.return_value = [
        {
            "tag_name": "v1.0.0",
            "published_at": _iso_days_ago(5),
            "assets": [
                {
                    "id": 101,
                    "name": "addon.xpi",
                    "browser_download_url": "https://example.com/addon.xpi",
                    "download_count": 1234,
                }
            ],
        }
    ]
    builder._check_latest_release_update_url = Mock(return_value=False)

    stats = builder._process_repo("owner/repo")

    assert stats["new_releases"] == 0
    saved_stats = cache.get_repo_cache("owner/repo").download_stats
    assert saved_stats is not None
    assert saved_stats.total_downloads == 1234
    assert saved_stats.recent_downloads_180d == 1234


def test_cache_scraper_ranks_recommended_and_regular_by_score_and_handles_fallback(
    temp_dir: Path,
) -> None:
    """Recommended addons come first (sorted by score), then others by score."""
    input_dir = temp_dir / "addons"
    input_dir.mkdir()
    output_file = temp_dir / "published" / "addon_infos.json"
    cache = ReleaseCache(temp_dir / "release_cache")

    repo_specs = {
        # Recommended with high score (high downloads + stars)
        "rec/high-score": {
            "config": {"tags": ["reader"], "recommended": True},
            "stars": 1000,
            "archived": False,
            "stats": DownloadStats(
                500000, 400000, _iso_days_ago(5), _iso_days_ago(180)
            ),
        },
        # Recommended: higher stars but archived/stale -> lower score
        "rec/low-score": {
            "config": {"tags": ["notes"], "recommended": True},
            "stars": 3000,
            "archived": True,
            "stats": DownloadStats(5000, 0, _iso_days_ago(800), _iso_days_ago(1200)),
        },
        # Non-recommended with low stars but huge recent downloads
        "org/high-downloads": {
            "config": {"tags": ["ai"]},
            "stars": 60,
            "archived": False,
            "stats": DownloadStats(
                400000, 350000, _iso_days_ago(1), _iso_days_ago(180)
            ),
        },
        # Non-recommended with more stars but stale
        "org/stale-stars": {
            "config": {"tags": ["utility"]},
            "stars": 2000,
            "archived": False,
            "stats": DownloadStats(20000, 0, _iso_days_ago(1200), _iso_days_ago(1500)),
        },
        # Non-recommended whose get_repo fails, rescued by fallback
        "org/fallback-item": {
            "config": {"tags": ["metadata"]},
            "stars": None,
            "archived": False,
            "stats": DownloadStats(50000, 20000, _iso_days_ago(10), _iso_days_ago(200)),
        },
    }

    for repo, spec in repo_specs.items():
        (input_dir / repo.replace("/", "@")).write_text(
            json.dumps(spec["config"]), encoding="utf-8"
        )
        cache.add_release(
            repo,
            CachedRelease(
                tag="v1.0.0",
                published_at=spec["stats"].latest_release_at,
                xpi_asset_id=1,
                xpi_name="addon.xpi",
                xpi_download_url="https://example.com/addon.xpi",
                addon_id=f"{repo}@example.com",
                addon_name=repo,
                addon_version="1.0.0",
                min_zotero_version="7.0",
                max_zotero_version="7.*",
            ),
        )
        cache.set_download_stats(repo, spec["stats"])

    config = ScraperConfig(
        input_dir=input_dir,
        output_file=output_file,
        previous_info_urls=["https://example.com/prev.json"],
        max_workers=1,
    )
    scraper = CacheScraper(config, cache, target_zotero_versions=["7"])
    scraper.github = Mock()
    scraper.github.get_user.return_value = None

    def fake_get_repo(owner: str, name: str):
        spec = repo_specs[f"{owner}/{name}"]
        if spec["stars"] is None:
            return None
        return RepoInfo(
            description=f"{owner}/{name}",
            stargazers_count=spec["stars"],
            archived=spec["archived"],
        )

    scraper.github.get_repo.side_effect = fake_get_repo
    scraper.enricher = Mock()

    def fake_fallback(current: list[dict], url: str) -> list[dict]:
        for item in current:
            if item["repo"] == "org/fallback-item":
                # Simulate previous JSON without score (transition period)
                item["stars"] = 500
        return current

    scraper.fallback = Mock()
    scraper.fallback.apply_fallback.side_effect = fake_fallback

    results = scraper.scrape_all()
    order = [item["repo"] for item in results]

    # Recommended first, ordered by score (rec/high-score > rec/low-score)
    assert order[:2] == ["rec/high-score", "rec/low-score"]
    # Non-recommended ordered by score: high-downloads > fallback-item > stale-stars
    assert order[2:] == ["org/high-downloads", "org/fallback-item", "org/stale-stars"]

    # Every item has a numeric score in both main and versioned output files
    for item in results:
        assert isinstance(item["score"], float)
        assert item["score"] > 0

    version_output = json.loads(
        (output_file.parent / "addon_infos_7.json").read_text(encoding="utf-8")
    )
    assert [item["repo"] for item in version_output] == order
    assert all(isinstance(item["score"], float) for item in version_output)


def test_cache_scraper_preserves_previous_fallback_score(temp_dir: Path) -> None:
    """When get_repo fails and fallback supplies a prior score, keep it."""
    input_dir = temp_dir / "addons"
    input_dir.mkdir()
    (input_dir / "org@fallback-keep").write_text(
        json.dumps({"tags": ["ai"]}), encoding="utf-8"
    )
    cache = ReleaseCache(temp_dir / "release_cache")
    cache.add_release(
        "org/fallback-keep",
        CachedRelease(
            tag="v1.0.0",
            published_at=_iso_days_ago(5),
            xpi_asset_id=1,
            xpi_name="addon.xpi",
            xpi_download_url="https://example.com/addon.xpi",
            addon_id="fallback@example.com",
            addon_name="Fallback",
            addon_version="1.0.0",
            min_zotero_version="7.0",
            max_zotero_version="7.*",
        ),
    )

    config = ScraperConfig(
        input_dir=input_dir,
        output_file=temp_dir / "out" / "addon_infos.json",
        previous_info_urls=["https://example.com/prev.json"],
        max_workers=1,
    )
    scraper = CacheScraper(config, cache, target_zotero_versions=["7"])
    scraper.github = Mock()
    scraper.github.get_user.return_value = None
    scraper.github.get_repo.return_value = None
    scraper.enricher = Mock()

    def fake_fallback(current: list[dict], url: str) -> list[dict]:
        current[0]["stars"] = 500
        current[0]["score"] = 77.77
        return current

    scraper.fallback = Mock()
    scraper.fallback.apply_fallback.side_effect = fake_fallback

    results = scraper.scrape_all()
    assert results[0]["score"] == 77.77


def test_summarize_release_downloads_skips_drafts_and_xpi_mime() -> None:
    """Draft releases must be skipped; XPI MIME type counts even without .xpi suffix."""
    releases = [
        {
            "tag_name": "v2.0.0-draft",
            "draft": True,
            "created_at": _iso_days_ago(1),
            "assets": [{"name": "draft.xpi", "download_count": 99999}],
        },
        {
            "tag_name": "v1.0.0",
            "published_at": _iso_days_ago(20),
            "assets": [
                {
                    "name": "package-without-ext",
                    "content_type": "application/x-xpinstall",
                    "download_count": 321,
                }
            ],
        },
    ]

    stats = summarize_release_downloads(releases, now=NOW)
    assert stats.total_downloads == 321
    assert stats.recent_downloads_180d == 321
    assert stats.latest_release_at == _iso_days_ago(20)


def test_calculate_popularity_score_uses_newer_fallback_release_date() -> None:
    """Newer fallback_release_date overrides stale stats for freshness."""
    stale_stats = DownloadStats(
        total_downloads=1000,
        recent_downloads_180d=0,
        latest_release_at=_iso_days_ago(900),
        oldest_release_at=_iso_days_ago(1000),
    )
    score_stale = calculate_popularity_score(100, stale_stats, now=NOW)
    score_with_newer_release = calculate_popularity_score(
        100,
        stale_stats,
        fallback_release_date=_iso_days_ago(5),
        now=NOW,
    )
    assert score_with_newer_release > score_stale


def test_repo_cache_rejects_boolean_or_non_string_download_stats() -> None:
    """Boolean counts or non-string timestamps in download_stats should be rejected."""
    bool_cache = RepoCache.from_dict(
        {"download_stats": {"total_downloads": True}, "checked_releases": []}
    )
    list_date_cache = RepoCache.from_dict(
        {"download_stats": {"latest_release_at": ["bad"]}, "checked_releases": []}
    )
    assert bool_cache.download_stats is None
    assert list_date_cache.download_stats is None


def test_cache_scraper_deterministic_tie_break_and_nan_fallback(
    temp_dir: Path,
) -> None:
    """Tied score/stars order deterministically by repo; NaN fallback is recomputed."""
    input_dir = temp_dir / "addons"
    input_dir.mkdir()
    cache = ReleaseCache(temp_dir / "release_cache")

    for repo in ["zeta/addon", "Alpha/addon", "beta/addon"]:
        (input_dir / repo.replace("/", "@")).write_text("{}", encoding="utf-8")
        cache.add_release(
            repo,
            CachedRelease(
                tag="v1.0.0",
                published_at=_iso_days_ago(10),
                xpi_asset_id=1,
                xpi_name="addon.xpi",
                xpi_download_url="https://example.com/addon.xpi",
                addon_id=f"{repo}@example.com",
                addon_name=repo,
                addon_version="1.0.0",
                min_zotero_version="7.0",
                max_zotero_version="7.*",
            ),
        )

    config = ScraperConfig(
        input_dir=input_dir,
        output_file=temp_dir / "out" / "addon_infos.json",
        previous_info_urls=["https://example.com/prev.json"],
        max_workers=4,
    )
    scraper = CacheScraper(config, cache, target_zotero_versions=["7"])
    scraper.github = Mock()
    scraper.github.get_user.return_value = None
    scraper.github.get_repo.return_value = None
    scraper.enricher = Mock()

    def fake_fallback(current: list[dict], url: str) -> list[dict]:
        for item in current:
            item["stars"] = 10
            item["score"] = float("nan")
        return current

    scraper.fallback = Mock()
    scraper.fallback.apply_fallback.side_effect = fake_fallback

    results = scraper.scrape_all()
    assert [r["repo"] for r in results] == [
        "Alpha/addon",
        "beta/addon",
        "zeta/addon",
    ]
    assert all(isinstance(r["score"], float) and r["score"] > 0 for r in results)
