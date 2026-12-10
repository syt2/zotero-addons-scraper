"""Exercise catalog generation across separate scraper runs and disk caches."""

import json

import pytest

from zotero_scraper.cache.release_cache import CachedRelease, ReleaseCache
from zotero_scraper.config.settings import ScraperConfig
from zotero_scraper.exceptions import RateLimitError
from zotero_scraper.models.addon import AddonRelease
from zotero_scraper.models.enrichment import (
    EN_CHECK_MAX,
    ZH_CHECK_MAX,
    ZH_CHECK_MIN,
    Enrichment,
)
from zotero_scraper.services.cache_scraper import CacheScraper
from zotero_scraper.services.enrichment import latest_addon_major

FIRST = {
    "zh": "从文献库中搜索并整理阅读笔记。",
    "en": "Finds and organizes reading notes.",
    "tags": ["utility", "notes"],
}
SECOND = {
    "zh": "将阅读笔记导出到外部服务。",
    "en": "Exports notes to external services.",
    "tags": ["integration"],
}


def test_incremental_catalog(tmp_path, requests_mock, monkeypatch):
    root = tmp_path / "addons"
    root.mkdir()
    entry = root / "owner@repo"
    entry.touch()
    config = ScraperConfig(input_dir=root, output_file=tmp_path / "addon_infos.json")
    disk = tmp_path / "release_cache"
    repo = "owner/repo"

    def install(version, target):
        cache = ReleaseCache(disk)
        cache.add_release(
            repo,
            CachedRelease(
                tag="tag-" + version,
                published_at="",
                xpi_asset_id=1,
                xpi_name="test.xpi",
                xpi_download_url="https://example.org/file",
                addon_version=version,
                addon_description="XPI description",
                min_zotero_version=f"{target}.0",
                max_zotero_version=f"{target}.*",
            ),
        )
        cache.save()

    def scrape():
        scraper = CacheScraper(config, ReleaseCache(disk), ["8", "7"])
        (addon,) = scraper.scrape_all()
        assert json.loads((tmp_path / "addon_infos_8.json").read_text())[0].get(
            "aiSummary"
        ) == addon.get("aiSummary")
        return addon

    def completion(result):
        return {"choices": [{"message": {"content": json.dumps(result)}}]}

    requests_mock.get("https://api.github.com/users/owner", json={})
    requests_mock.get(
        "https://api.github.com/repos/owner/repo",
        json={"description": "Repository description"},
    )
    readme = requests_mock.get(
        "https://api.github.com/repos/owner/repo/readme",
        text="README_ONLY" + "x" * 14000,
    )
    ai = requests_mock.post(
        "https://model.test/v1/chat/completions",
        [
            {"json": completion(FIRST)},
            {"json": completion({**SECOND, "en": "x" * (EN_CHECK_MAX + 1)})},
            {"json": completion(SECOND)},
        ],
    )
    monkeypatch.setenv("AI_REVIEW_BASE_URL", "https://model.test/v1")
    monkeypatch.setenv("AI_REVIEW_MODEL", "test")
    monkeypatch.delenv("AI_REVIEW_API_KEY", raising=False)
    install("1.0", 8)
    initial = scrape()
    assert "aiSummary" not in initial and "tags" not in initial
    assert not readme.called and not ai.called

    monkeypatch.setenv("AI_REVIEW_API_KEY", "test-key")
    first = scrape()
    assert first["aiSummary"] == {k: FIRST[k] for k in ("zh", "en")}
    assert first["tags"] == ["notes", "utility"]
    assert first["description"] == "Repository description"
    source = json.loads(ai.last_request.json()["messages"][1]["content"])
    assert source["description"] == "Repository description"
    assert source["manifest_descriptions"] == ["XPI description"]
    assert source["readme"].startswith("README_ONLY") and len(source["readme"]) == 12000
    cache_file = disk / "owner#repo.json"
    assert "README_ONLY" not in cache_file.read_text()

    install("1.3.1", 8)
    entry.write_text('{"tags":["reader"]}')
    assert scrape()["tags"] == ["reader"]
    assert ai.call_count == readme.call_count == 1
    entry.write_text("")
    # Higher add-on major on an older Zotero target; do not key off releases[0].
    install("2.0", 7)
    stale = scrape()
    assert stale["aiSummary"] == first["aiSummary"] and stale["tags"] == first["tags"]
    assert json.loads(cache_file.read_text())["enrichment"]["major"] == 1
    fresh = scrape()
    assert fresh["aiSummary"]["en"] == SECOND["en"] and fresh["tags"] == SECOND["tags"]
    assert json.loads(cache_file.read_text())["enrichment"]["major"] == 2
    # Removing the higher major changes the latest release and refreshes the cache.
    cache = ReleaseCache(disk)
    cache.remove_releases(repo, {"tag-2.0"})
    cache.save()
    rolled_back = scrape()
    assert rolled_back["aiSummary"] == fresh["aiSummary"]
    assert json.loads(cache_file.read_text())["enrichment"]["major"] == 1
    monkeypatch.delenv("AI_REVIEW_API_KEY")
    assert scrape()["tags"] == fresh["tags"]
    assert ai.call_count == readme.call_count == 4
    assert entry.read_text() == ""


@pytest.mark.parametrize(
    "changes",
    [
        {"zh": "字" * (ZH_CHECK_MIN - 1)},
        {"zh": "字" * (ZH_CHECK_MAX + 1)},
        {"en": "  "},
        {"en": "a" * (EN_CHECK_MAX + 1)},
        {"tags": ["new"]},
        {"tags": []},
        {"tags": ["notes", "notes"]},
        {"tags": ["notes", "reader", "ai"]},
    ],
)
def test_reject_invalid_generation(changes):
    with pytest.raises(ValueError):
        Enrichment.parse({**FIRST, **changes}, 1)


@pytest.mark.parametrize("length", [ZH_CHECK_MIN, 80, ZH_CHECK_MAX])
def test_summary_length_limits_inclusive(length):
    data = {**FIRST, "zh": "字" * length, "en": "a" * EN_CHECK_MAX}
    result = Enrichment.parse(data, 0)
    assert result.zh == data["zh"] and result.en == data["en"]


def test_latest_major_uses_publication_date_over_historical_maximum():
    """A newer release with a lower major must drive the refresh key."""
    releases = [
        AddonRelease(
            targetZoteroVersion="8",
            tagName="v3",
            releaseDate="2025-01-01T00:00:00Z",
            xpiVersion="3.0",
        ),
        AddonRelease(
            targetZoteroVersion="8",
            tagName="v2",
            releaseDate="2026-01-01T00:00:00Z",
            xpiVersion="2.5",
        ),
    ]

    assert latest_addon_major(releases) == 2


def test_consecutive_ai_failures_trip_circuit_breaker_without_failing_scrape(
    tmp_path, requests_mock, monkeypatch
):
    """Repeated AI HTTP errors stop further AI/README calls while publishing addons."""
    root = tmp_path / "addons"
    root.mkdir()
    cache_dir = tmp_path / "release_cache"
    cache = ReleaseCache(cache_dir)

    for idx in range(8):
        (root / f"owner@repo{idx}").touch()
        cache.add_release(
            f"owner/repo{idx}",
            CachedRelease(
                tag="v1.0",
                published_at="2026-01-01T00:00:00Z",
                xpi_asset_id=1,
                xpi_name="test.xpi",
                xpi_download_url="https://example.org/file.xpi",
                addon_version="1.0",
                addon_description="XPI description",
                min_zotero_version="8.0",
                max_zotero_version="8.*",
            ),
        )
    cache.save()

    requests_mock.get("https://api.github.com/users/owner", json={"name": "Owner"})
    for idx in range(8):
        requests_mock.get(
            f"https://api.github.com/repos/owner/repo{idx}",
            json={"description": "Repo description", "stargazers_count": idx},
        )
        requests_mock.get(
            f"https://api.github.com/repos/owner/repo{idx}/readme",
            text="README text",
        )
    ai = requests_mock.post(
        "https://model.test/v1/chat/completions",
        status_code=401,
        text="Unauthorized",
    )

    monkeypatch.setenv("AI_REVIEW_BASE_URL", "https://model.test/v1")
    monkeypatch.setenv("AI_REVIEW_API_KEY", "bad-key")
    monkeypatch.setenv("AI_REVIEW_MODEL", "test")

    config = ScraperConfig(
        input_dir=root,
        output_file=tmp_path / "addon_infos.json",
        max_workers=1,
    )
    scraper = CacheScraper(config, ReleaseCache(cache_dir), ["8"])
    results = scraper.scrape_all()

    assert len(results) == 8
    assert ai.call_count == 5

    # A subsequent scrape run on the same instance starts with a fresh breaker.
    scraper.scrape_all()
    assert ai.call_count == 10


def test_github_rate_limit_during_scrape_aborts_before_writing_output(
    tmp_path, requests_mock
):
    """GitHub quota exhaustion in Step 2 must raise instead of saving degraded JSON."""
    root = tmp_path / "addons"
    root.mkdir()
    (root / "owner@repo").touch()
    cache_dir = tmp_path / "release_cache"
    cache = ReleaseCache(cache_dir)
    cache.add_release(
        "owner/repo",
        CachedRelease(
            tag="v1.0",
            published_at="2026-01-01T00:00:00Z",
            xpi_asset_id=1,
            xpi_name="test.xpi",
            xpi_download_url="https://example.org/file.xpi",
            addon_version="1.0",
            addon_description="XPI description",
            min_zotero_version="8.0",
            max_zotero_version="8.*",
        ),
    )
    cache.save()

    requests_mock.get(
        "https://api.github.com/users/owner",
        status_code=403,
        text="API rate limit exceeded",
    )
    output_file = tmp_path / "addon_infos.json"
    config = ScraperConfig(input_dir=root, output_file=output_file, max_workers=1)

    with pytest.raises(RateLimitError):
        CacheScraper(config, ReleaseCache(cache_dir), ["8"]).scrape_all()

    assert not output_file.exists()


def test_empty_object_response_skips_enrichment_without_error(
    tmp_path, requests_mock, monkeypatch
):
    """An empty JSON object indicates insufficient evidence and omits metadata."""
    root = tmp_path / "addons"
    root.mkdir()
    (root / "owner@repo").touch()
    cache_dir = tmp_path / "release_cache"
    cache = ReleaseCache(cache_dir)
    cache.add_release(
        "owner/repo",
        CachedRelease(
            tag="v1.0",
            published_at="2026-01-01T00:00:00Z",
            xpi_asset_id=1,
            xpi_name="test.xpi",
            xpi_download_url="https://example.org/file.xpi",
            addon_version="1.0",
            addon_description="Minimal",
            min_zotero_version="8.0",
            max_zotero_version="8.*",
        ),
    )
    cache.save()

    requests_mock.get("https://api.github.com/users/owner", json={})
    requests_mock.get("https://api.github.com/repos/owner/repo", json={})
    requests_mock.get("https://api.github.com/repos/owner/repo/readme", status_code=404)
    requests_mock.post(
        "https://model.test/v1/chat/completions",
        json={"choices": [{"message": {"content": "{}"}}]},
    )

    monkeypatch.setenv("AI_REVIEW_BASE_URL", "https://model.test/v1")
    monkeypatch.setenv("AI_REVIEW_API_KEY", "key")
    monkeypatch.setenv("AI_REVIEW_MODEL", "test")

    config = ScraperConfig(input_dir=root, output_file=tmp_path / "addon_infos.json")
    (addon,) = CacheScraper(config, ReleaseCache(cache_dir), ["8"]).scrape_all()

    assert "aiSummary" not in addon
    assert "tags" not in addon
