"""Release cache service for storing parsed release information."""

import json
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from threading import RLock
from typing import Any, Optional

from ..models.enrichment import Enrichment
from ..utils.logging import get_logger
from ..utils.scoring import DownloadStats

logger = get_logger("cache.release_cache")


@dataclass
class CachedRelease:
    """Cached release information parsed from XPI."""

    tag: str
    published_at: str
    xpi_asset_id: int
    xpi_name: str
    xpi_download_url: str
    # Parsed from XPI manifest
    addon_id: Optional[str] = None
    addon_name: Optional[str] = None
    addon_version: Optional[str] = None
    addon_description: Optional[str] = None
    min_zotero_version: Optional[str] = None
    max_zotero_version: Optional[str] = None
    update_url: Optional[str] = None
    # Parse status
    parse_success: bool = True
    parse_error: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary."""
        return {k: v for k, v in asdict(self).items() if v is not None}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CachedRelease":
        """Create from dictionary."""
        return cls(
            tag=data.get("tag", ""),
            published_at=data.get("published_at", ""),
            xpi_asset_id=data.get("xpi_asset_id", 0),
            xpi_name=data.get("xpi_name", ""),
            xpi_download_url=data.get("xpi_download_url", ""),
            addon_id=data.get("addon_id"),
            addon_name=data.get("addon_name"),
            addon_version=data.get("addon_version"),
            addon_description=data.get("addon_description"),
            min_zotero_version=data.get("min_zotero_version"),
            max_zotero_version=data.get("max_zotero_version"),
            update_url=data.get("update_url"),
            parse_success=data.get("parse_success", True),
            parse_error=data.get("parse_error"),
        )

    def is_compatible_with(self, zotero_version: str) -> bool:
        """Check if this release is compatible with a Zotero version.

        Args:
            zotero_version: Target version like "6" or "7" or "8".

        Returns:
            True if compatible (any version in the X.x series works).
        """
        from ..utils.version import compare_versions

        if not self.parse_success or not self.min_zotero_version:
            return False

        # Normalize versions - same as Zotero's logic:
        # min: replace * with 0 (lowest)
        # max: replace * with 999 (highest)
        min_ver = self.min_zotero_version.replace("*", "0")
        max_ver = (self.max_zotero_version or "999").replace("*", "999")

        # Target Zotero version range: [X.0, X.9)
        # Authors use sentinel min versions like X.9, X.9.9, X.99.99, or X.999
        # to target (X+1) beta/release builds while excluding Zotero X.
        target_min = f"{zotero_version}.0"
        target_max = f"{zotero_version}.9"
        if zotero_version == "6":
            target_max = f"{zotero_version}.2"
        elif zotero_version == "7":
            target_max = f"{zotero_version}.8"

        # Check if there's overlap between [min_ver, max_ver] and [target_min, target_max]
        # Overlap exists if: min_ver < target_max AND max_ver > target_min
        # Use strict comparison to exclude sentinel min versions (X.9, X.99.99, X.999)
        return (
            compare_versions(min_ver, target_max) < 0
            and compare_versions(max_ver, target_min) > 0
        )


@dataclass
class RepoCache:
    """Cache for a single repository."""

    last_checked: str = ""
    checked_releases: list[CachedRelease] = field(default_factory=list)
    enrichment: Enrichment | None = None
    download_stats: DownloadStats | None = None

    def to_dict(self) -> dict[str, Any]:
        """Convert to dictionary."""
        return {
            **({"enrichment": asdict(self.enrichment)} if self.enrichment else {}),
            **(
                {"download_stats": self.download_stats.to_dict()}
                if self.download_stats is not None
                else {}
            ),
            "last_checked": self.last_checked,
            "checked_releases": [r.to_dict() for r in self.checked_releases],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "RepoCache":
        """Create from dictionary."""
        releases = [
            CachedRelease.from_dict(r)
            for r in data.get("checked_releases", [])
        ]
        enrichment = None
        raw = data.get("enrichment")
        if isinstance(raw, dict):
            try:
                enrichment = Enrichment.parse(raw, raw.get("major"))
            except ValueError:
                logger.warning("Ignoring invalid cached AI metadata")
        download_stats = None
        raw_stats = data.get("download_stats")
        if isinstance(raw_stats, dict):
            try:
                download_stats = DownloadStats.from_dict(raw_stats)
            except (TypeError, ValueError):
                logger.warning("Ignoring invalid cached download statistics")
        return cls(
            enrichment=enrichment,
            download_stats=download_stats,
            last_checked=data.get("last_checked", ""),
            checked_releases=releases,
        )

    def get_checked_tags(self) -> set[str]:
        """Get set of already checked tags.

        Excludes releases that failed due to download errors,
        so they can be retried.
        """
        return {
            r.tag for r in self.checked_releases
            if not (not r.parse_success and r.parse_error == "Download failed")
        }

    def get_release_by_tag(self, tag: str) -> Optional[CachedRelease]:
        """Get cached release by tag."""
        for release in self.checked_releases:
            if release.tag == tag:
                return release
        return None

    def add_release(self, release: CachedRelease) -> None:
        """Add or update a release in cache."""
        # Remove existing release with same tag
        self.checked_releases = [
            r for r in self.checked_releases if r.tag != release.tag
        ]
        self.checked_releases.append(release)

    def remove_deleted_releases(self, current_tags: set[str]) -> list[str]:
        """Remove releases that no longer exist on GitHub.

        Args:
            current_tags: Set of tags that currently exist on GitHub.

        Returns:
            List of removed tags.
        """
        missing_tags = {
            release.tag
            for release in self.checked_releases
            if release.tag not in current_tags
        }
        return self.remove_releases(missing_tags)

    def remove_releases(self, tags: set[str]) -> list[str]:
        """Remove a known set of releases from this cache."""
        removed = [
            release.tag for release in self.checked_releases if release.tag in tags
        ]
        self.checked_releases = [
            release for release in self.checked_releases if release.tag not in tags
        ]
        return removed

    def get_best_release_for_zotero(
        self, zotero_version: str
    ) -> Optional[CachedRelease]:
        """Get the best (latest compatible) release for a Zotero version.

        Args:
            zotero_version: Target version like "6" or "7".

        Returns:
            Best compatible release or None.
        """
        compatible = [
            r for r in self.checked_releases
            if r.is_compatible_with(zotero_version)
        ]

        if not compatible:
            return None

        # Prefer the highest add-on version. For duplicate add-on versions,
        # prefer the most recently published GitHub release.
        from functools import cmp_to_key
        from ..utils.version import compare_versions

        def cmp_release(a: CachedRelease, b: CachedRelease) -> int:
            version_comparison = compare_versions(
                a.addon_version or "0", b.addon_version or "0"
            )
            if version_comparison:
                return -version_comparison

            a_published_at = a.published_at or ""
            b_published_at = b.published_at or ""
            if a_published_at > b_published_at:
                return -1
            if a_published_at < b_published_at:
                return 1
            return 0

        compatible.sort(key=cmp_to_key(cmp_release))
        return compatible[0]

    def get_latest_release(self) -> Optional[CachedRelease]:
        """Get the latest release by published_at.

        Returns:
            Latest release or None if no releases.
        """
        if not self.checked_releases:
            return None

        # Sort by published_at descending
        sorted_releases = sorted(
            self.checked_releases,
            key=lambda r: r.published_at,
            reverse=True
        )
        return sorted_releases[0]


class ReleaseCache:
    """Service for managing release cache.

    Uses a directory structure where each repo has its own JSON file:
        release_cache/
        ├── windingwind#zotero-pdf-translate.json
        ├── MuiseDestiny#zotero-gpt.json
        └── ...
    """

    def __init__(self, cache_dir: Path):
        """Initialize release cache.

        Args:
            cache_dir: Directory to store cache files.
        """
        self.cache_dir = cache_dir
        self._lock = RLock()
        self._cache: dict[str, RepoCache] = {}
        self._dirty: set[str] = set()  # Track which repos need saving
        self._observed_release_tags: dict[str, set[str]] = {}

    def _repo_to_filename(self, repo: str) -> str:
        """Convert repo name to filename."""
        # owner/name -> owner#name.json
        return repo.replace("/", "#") + ".json"

    def _filename_to_repo(self, filename: str) -> str:
        """Convert filename to repo name."""
        # owner#name.json -> owner/name
        return filename.replace(".json", "").replace("#", "/")

    def _get_repo_file(self, repo: str) -> Path:
        """Get the cache file path for a repo."""
        return self.cache_dir / self._repo_to_filename(repo)

    def _load_repo(self, repo: str) -> RepoCache:
        """Load cache for a single repo."""
        cache_file = self._get_repo_file(repo)

        if not cache_file.exists():
            return RepoCache()

        try:
            with open(cache_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            return RepoCache.from_dict(data)
        except Exception as e:
            logger.warning(f"Failed to load cache for {repo}: {e}")
            return RepoCache()

    def _save_repo(self, repo: str) -> None:
        """Save cache for a single repo."""
        if repo not in self._cache:
            return

        cache_file = self._get_repo_file(repo)
        temp_file = cache_file.with_suffix(f"{cache_file.suffix}.tmp")
        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)

            with open(temp_file, "w", encoding="utf-8") as f:
                json.dump(self._cache[repo].to_dict(), f, ensure_ascii=False, indent=2)
            temp_file.replace(cache_file)

            self._dirty.discard(repo)
        except Exception as e:
            logger.error(f"Failed to save cache for {repo}: {e}")
            try:
                temp_file.unlink(missing_ok=True)
            except OSError:
                pass
            raise

    def save(self) -> None:
        """Save all dirty (modified) repos."""
        with self._lock:
            dirty_repos = list(self._dirty)
            saved_count = 0
            for repo in dirty_repos:
                self._save_repo(repo)
                saved_count += 1

        if saved_count > 0:
            logger.info(f"Saved cache for {saved_count} repos")

    def save_all(self) -> None:
        """Save all repos in memory (regardless of dirty state)."""
        for repo in self._cache:
            self._save_repo(repo)
        logger.info(f"Saved cache for {len(self._cache)} repos")

    def get_repo_cache(self, repo: str) -> RepoCache:
        """Get cache for a repository.

        Args:
            repo: Repository in "owner/name" format.

        Returns:
            RepoCache instance (loads from file or creates empty one).
        """
        with self._lock:
            if repo not in self._cache:
                self._cache[repo] = self._load_repo(repo)
            return self._cache[repo]

    def set_enrichment(self, repo: str, enrichment: Enrichment) -> None:
        with self._lock:
            self.get_repo_cache(repo).enrichment = enrichment
            self._dirty.add(repo)

    def set_download_stats(self, repo: str, stats: DownloadStats) -> None:
        """Store aggregated download statistics for a repository."""
        with self._lock:
            cache = self.get_repo_cache(repo)
            if cache.download_stats != stats:
                cache.download_stats = stats
                self._dirty.add(repo)

    def update_repo_checked_time(self, repo: str) -> None:
        """Update the last checked time for a repository.

        Args:
            repo: Repository in "owner/name" format.
        """
        with self._lock:
            cache = self.get_repo_cache(repo)
            cache.last_checked = datetime.now(UTC).isoformat()
            self._dirty.add(repo)

    def get_unchecked_tags(
        self, repo: str, all_tags: list[str]
    ) -> list[str]:
        """Get tags that haven't been checked yet.

        Args:
            repo: Repository in "owner/name" format.
            all_tags: List of all tags from GitHub.

        Returns:
            List of unchecked tags.
        """
        cache = self.get_repo_cache(repo)
        checked = cache.get_checked_tags()
        return [tag for tag in all_tags if tag not in checked]

    def add_release(self, repo: str, release: CachedRelease) -> None:
        """Add a release to cache.

        Args:
            repo: Repository in "owner/name" format.
            release: CachedRelease instance.
        """
        with self._lock:
            cache = self.get_repo_cache(repo)
            cache.add_release(release)
            self._dirty.add(repo)

    def sync_with_github(
        self, repo: str, current_tags: set[str]
    ) -> list[str]:
        """Sync cache with GitHub, removing deleted releases.

        Args:
            repo: Repository in "owner/name" format.
            current_tags: Set of tags that currently exist on GitHub.

        Returns:
            List of removed tags.
        """
        cache = self.get_repo_cache(repo)
        removed = cache.remove_deleted_releases(current_tags)
        if removed:
            self._dirty.add(repo)
        return removed

    def set_observed_release_tags(self, repo: str, tags: set[str]) -> None:
        """Record a successful release-page response for the current run."""
        self._observed_release_tags[repo] = set(tags)

    def get_observed_release_tags(self, repo: str) -> Optional[set[str]]:
        """Return current-run release tags, or None when no page was observed."""
        return self._observed_release_tags.get(repo)

    def clear_observed_release_tags(self, repo: str) -> None:
        """Discard stale release-page evidence before a new request."""
        self._observed_release_tags.pop(repo, None)

    def remove_releases(self, repo: str, tags: set[str]) -> list[str]:
        """Remove only releases confirmed deleted by GitHub."""
        with self._lock:
            cache = self.get_repo_cache(repo)
            removed = cache.remove_releases(tags)
            if removed:
                self._dirty.add(repo)
            return removed

    def get_repos(self) -> list[str]:
        """Get all cached repository names from directory."""
        if not self.cache_dir.exists():
            return []

        repos = []
        for cache_file in self.cache_dir.glob("*.json"):
            repo = self._filename_to_repo(cache_file.name)
            repos.append(repo)
        return repos

    def prune_unconfigured_repos(self, configured_repos: set[str]) -> list[str]:
        """Remove cache files for repositories no longer in the addon config."""
        if not self.cache_dir.exists():
            return []

        removed = []
        for cache_file in self.cache_dir.glob("*.json"):
            repo = self._filename_to_repo(cache_file.name)
            if repo in configured_repos:
                continue

            try:
                cache_file.unlink()
            except OSError as exc:
                logger.warning(f"Failed to remove orphaned cache for {repo}: {exc}")
                continue

            self._cache.pop(repo, None)
            self._dirty.discard(repo)
            self._observed_release_tags.pop(repo, None)
            removed.append(repo)

        return sorted(removed)

    def get_stats(self) -> dict[str, Any]:
        """Get cache statistics."""
        repos = self.get_repos()
        total_releases = 0

        for repo in repos:
            cache = self.get_repo_cache(repo)
            total_releases += len(cache.checked_releases)

        return {
            "repos": len(repos),
            "total_releases": total_releases,
        }
