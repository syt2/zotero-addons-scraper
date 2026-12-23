"""Scraper service that uses release cache to generate output."""

import json
import math
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Optional

from ..cache.release_cache import CachedRelease, ReleaseCache, RepoCache
from ..clients.github import GitHubClient, RepoInfo
from ..config.settings import ScraperConfig
from ..exceptions import RateLimitError
from ..models.addon import AddonInfo, AddonRelease, Author, XpiDownloadUrls
from ..utils.logging import get_logger
from ..utils.scoring import calculate_popularity_score, parse_iso_datetime
from .enrichment import CatalogEnricher
from .fallback import FallbackService
from .publisher import PublisherService
from .version_outputs import (
    compact_catalog_in_place,
    split_addon_infos_by_zotero_version,
    version_output_path,
)

logger = get_logger("services.cache_scraper")

# Target Zotero versions to generate releases for
TARGET_ZOTERO_VERSIONS = ["13", "12", "11", "10", "9", "8", "7", "6"]


class CacheScraper:
    """Scraper that uses release cache to generate addon information."""

    def __init__(
        self,
        config: ScraperConfig,
        release_cache: ReleaseCache,
        target_zotero_versions: list[str] | None = None,
    ):
        """Initialize cache-based scraper.

        Args:
            config: Scraper configuration.
            release_cache: Release cache instance.
            target_zotero_versions: Zotero major versions to generate.
                Defaults to ``TARGET_ZOTERO_VERSIONS``.
        """
        self.config = config
        self.cache = release_cache
        configured_versions = (
            target_zotero_versions
            if target_zotero_versions is not None
            else TARGET_ZOTERO_VERSIONS
        )
        self.target_zotero_versions = list(dict.fromkeys(configured_versions))
        self.version_output_files: dict[str, Path] = {}
        self.github = GitHubClient(config.github)
        self.fallback = FallbackService()
        self.enricher = CatalogEnricher()
        self.publisher = PublisherService(self.github, config.github)
        self._release_existence: dict[tuple[str, str], Optional[bool]] = {}

    def scrape_all(self) -> list[dict[str, Any]]:
        """Generate addon information from cache.

        Returns:
            List of addon info dictionaries.
        """
        self._release_existence.clear()
        self.enricher.reset()
        repos = self._load_repos_from_input()
        logger.info(f"Generating addon info for {len(repos)} repositories")

        addon_infos: list[AddonInfo] = []

        with ThreadPoolExecutor(max_workers=self.config.max_workers) as executor:
            futures = {
                executor.submit(self._process_repo, repo): repo for repo in repos
            }

            for future in as_completed(futures):
                repo = futures[future]
                try:
                    if result := future.result():
                        addon_infos.append(result)
                except RateLimitError:
                    executor.shutdown(wait=False, cancel_futures=True)
                    raise
                except Exception as e:
                    logger.error(f"Failed to process {repo}: {e}")

        # Convert to dict
        result = [info.to_dict() for info in addon_infos]

        # Apply fallback from previous versions
        for url in self.config.previous_info_urls:
            result = self.fallback.apply_fallback(result, url)

        # Fill missing scores for fallback entries using available metadata/cache
        self._ensure_scores(result)

        # Sort: recommended first, then score/stars descending, then repo name
        result.sort(
            key=lambda x: (
                not bool(x.get("recommended", False)),
                -self._numeric_score(x.get("score")),
                -self._numeric_stars(x),
                str(x.get("repo") or "").lower(),
                str(x.get("repo") or ""),
            )
        )

        compact_catalog_in_place(result)
        self._save_output(result)
        self._save_version_outputs(result)
        self.cache.save()

        return result

    def _save_version_outputs(self, data: list[dict[str, Any]]) -> None:
        """Save one filtered info file for each target Zotero version."""
        version_data = split_addon_infos_by_zotero_version(
            data,
            self.target_zotero_versions,
        )

        self.version_output_files = {}
        for zotero_version, filtered_addons in version_data.items():
            output_file = version_output_path(
                self.config.output_file,
                zotero_version,
            )
            self._write_output(filtered_addons, output_file)
            self.version_output_files[zotero_version] = output_file

    def _load_repos_from_input(self) -> list[str]:
        """Load repository list from input directory.

        Reads repo names from filenames in format: owner@repo
        Converts to owner/repo format.
        """
        repos = []

        if not self.config.input_dir.exists():
            logger.error(f"Input directory not found: {self.config.input_dir}")
            return repos

        for config_file in self.config.input_dir.iterdir():
            if config_file.is_file():
                # Parse repo from filename: owner@repo -> owner/repo
                filename = config_file.name
                if "@" in filename:
                    repo = filename.replace("@", "/")
                    repos.append(repo)

        return repos

    def _load_repo_config(self, repo: str) -> dict:
        """Load metadata for a repository from its input file.

        The file may contain JSON like {"tags": ["ai"], "recommended": true} or be empty.
        Returns empty dict if no metadata is defined.
        """
        filename = repo.replace("/", "@", 1)
        config_file = self.config.input_dir / filename
        if not config_file.exists():
            return {}
        try:
            content = config_file.read_text(encoding="utf-8").strip()
            if not content:
                return {}
            return json.loads(content)
        except Exception as e:
            logger.debug(f"Failed to parse config from {config_file}: {e}")
            return {}

    def _process_repo(self, repo: str) -> Optional[AddonInfo]:
        """Process a single repository using cache.

        Args:
            repo: Repository in "owner/name" format.

        Returns:
            AddonInfo or None if no valid releases.
        """
        parts = repo.split("/")
        if len(parts) != 2:
            logger.warning(f"Invalid repo format: {repo}")
            return None

        owner, name = parts

        # Find best release for each Zotero version
        releases: list[AddonRelease] = []
        for zotero_version in self.target_zotero_versions:
            cached_release = self._get_available_release(
                repo, owner, name, zotero_version
            )
            if cached_release:
                release = self._cached_to_addon_release(cached_release, zotero_version)
                if release:
                    releases.append(release)

        if not releases:
            logger.debug(f"{repo}: No compatible releases found")
            return None

        # Create AddonInfo
        repo_config = self._load_repo_config(repo)
        addon_info = AddonInfo(
            repo=repo,
            releases=releases,
            name=name,
            tags=repo_config.get("tags", []),
            recommended=repo_config.get("recommended", False),
        )

        # Fetch author info
        self._fetch_author_info(addon_info, owner)

        # Fetch repository info
        repo_info = self._fetch_repo_info(addon_info, owner, name)

        # Use addon info from first release
        first_release = releases[0]
        if first_release.name:
            addon_info.name = first_release.name
        if first_release.description and not addon_info.description:
            addon_info.description = first_release.description

        if repo_info is not None:
            repo_cache = self.cache.get_repo_cache(repo)
            fallback_release_date = self._latest_release_date(releases, repo_cache)
            addon_info.score = calculate_popularity_score(
                stars=repo_info.stargazers_count,
                download_stats=repo_cache.download_stats,
                archived=repo_info.archived,
                fallback_release_date=fallback_release_date,
            )

        self.enricher.apply(addon_info, self.cache, self.github)
        return addon_info

    def _get_available_release(
        self, repo: str, owner: str, name: str, zotero_version: str
    ) -> Optional[CachedRelease]:
        """Choose a compatible release, dropping only tags GitHub confirms deleted."""
        repo_cache = self.cache.get_repo_cache(repo)
        observed_tags = self.cache.get_observed_release_tags(repo)

        while cached_release := repo_cache.get_best_release_for_zotero(zotero_version):
            if observed_tags is None or cached_release.tag in observed_tags:
                return cached_release

            cache_key = (repo, cached_release.tag)
            if cache_key not in self._release_existence:
                self._release_existence[cache_key] = self.github.release_exists(
                    owner, name, cached_release.tag
                )

            if self._release_existence[cache_key] is not False:
                return cached_release

            self.cache.remove_releases(repo, {cached_release.tag})

        return None

    def _cached_to_addon_release(
        self, cached: CachedRelease, zotero_version: str
    ) -> Optional[AddonRelease]:
        """Convert CachedRelease to AddonRelease.

        Args:
            cached: Cached release data.
            zotero_version: Target Zotero version.

        Returns:
            AddonRelease or None.
        """
        if not cached.parse_success:
            return None

        xpi_download_url = XpiDownloadUrls.from_github_url(cached.xpi_download_url)

        return AddonRelease(
            targetZoteroVersion=zotero_version,
            tagName=cached.tag,
            xpiDownloadUrl=xpi_download_url,
            releaseDate=cached.published_at,
            id=cached.addon_id,
            xpiVersion=cached.addon_version,
            name=cached.addon_name,
            description=cached.addon_description,
            minZoteroVersion=cached.min_zotero_version,
            maxZoteroVersion=cached.max_zotero_version,
        )

    def _fetch_author_info(self, addon_info: AddonInfo, owner: str) -> None:
        """Fetch author info from GitHub."""
        if user_info := self.github.get_user(owner):
            addon_info.author = Author(
                name=user_info.name,
                url=user_info.html_url,
                avatar=user_info.avatar_url,
            )

    def _fetch_repo_info(
        self, addon_info: AddonInfo, owner: str, name: str
    ) -> RepoInfo | None:
        """Fetch repository info from GitHub."""
        if repo_info := self.github.get_repo(owner, name):
            if not addon_info.description and repo_info.description:
                addon_info.description = repo_info.description
            addon_info.stars = repo_info.stargazers_count
            return repo_info
        return None

    @staticmethod
    def _is_valid_score(value: Any) -> bool:
        """Return True when value is a finite int/float (excluding bool)."""
        return (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isfinite(value)
        )

    @classmethod
    def _numeric_score(cls, value: Any) -> float:
        """Return a finite numeric score or 0.0 when missing/invalid."""
        return float(value) if cls._is_valid_score(value) else 0.0

    @staticmethod
    def _numeric_stars(item: dict[str, Any]) -> int:
        """Return a safe non-negative star count from item metadata."""
        raw = item.get("stars")
        if raw is None:
            raw = item.get("star")
        if isinstance(raw, bool):
            return 0
        if isinstance(raw, int):
            return max(0, raw)
        if isinstance(raw, float) and math.isfinite(raw):
            return max(0, int(raw))
        return 0

    @staticmethod
    def _pick_latest_date(dates: list[str]) -> str | None:
        """Pick the newest valid ISO-8601 timestamp from candidate strings."""
        latest_pair = None
        for raw in dates:
            parsed = parse_iso_datetime(raw)
            if parsed is None:
                continue
            if latest_pair is None or parsed > latest_pair[0]:
                latest_pair = (parsed, raw)
        return latest_pair[1] if latest_pair else None

    def _latest_release_date(
        self, releases: list[AddonRelease], repo_cache: RepoCache
    ) -> str | None:
        """Find the newest release timestamp across selected and cached releases."""
        dates = [r.releaseDate for r in releases if r.releaseDate]
        latest_cached = repo_cache.get_latest_release()
        if latest_cached and latest_cached.published_at:
            dates.append(latest_cached.published_at)
        return self._pick_latest_date(dates)

    def _ensure_scores(self, items: list[dict[str, Any]]) -> None:
        """Populate scores for any entries missing one after fallback merging."""
        for item in items:
            if self._is_valid_score(item.get("score")):
                continue
            repo = item.get("repo")
            repo_cache = (
                self.cache.get_repo_cache(repo)
                if isinstance(repo, str) and repo
                else None
            )
            release_dates = [
                r["releaseDate"]
                for r in item.get("releases", [])
                if isinstance(r, dict) and isinstance(r.get("releaseDate"), str)
            ]
            if repo_cache is not None:
                latest_cached = repo_cache.get_latest_release()
                if latest_cached and latest_cached.published_at:
                    release_dates.append(latest_cached.published_at)
            item["score"] = calculate_popularity_score(
                stars=item.get("stars") or item.get("star") or 0,
                download_stats=repo_cache.download_stats if repo_cache else None,
                fallback_release_date=self._pick_latest_date(release_dates),
            )

    def _save_output(self, data: list[dict[str, Any]]) -> None:
        """Save output to file."""
        self._write_output(data, self.config.output_file)

    def _write_output(self, data: list[dict[str, Any]], output_file: Path) -> None:
        """Write addon info data to a JSON file."""
        output_file.parent.mkdir(parents=True, exist_ok=True)

        with open(output_file, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)

        logger.info(f"Saved {len(data)} addons to {output_file}")
