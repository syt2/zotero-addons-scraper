"""Validated, repository-level generated metadata; never contains source texts."""

from dataclasses import dataclass
from typing import Any

from ..config.tags import MAX_ADDON_TAGS, VALID_ADDON_TAGS, normalize_tags

ZH_TARGET_MIN = 10
ZH_TARGET_MAX = 80
EN_TARGET_MAX = 500

ZH_CHECK_MIN = 2
ZH_CHECK_MAX = ZH_TARGET_MAX * 3
EN_CHECK_MAX = EN_TARGET_MAX * 3


@dataclass(frozen=True)
class Enrichment:
    zh: str
    en: str
    tags: list[str]
    major: int | None

    @classmethod
    def parse(cls, data: dict[str, Any], major: int | None) -> "Enrichment":
        zh, en, tags = data.get("zh"), data.get("en"), data.get("tags")
        if (
            not isinstance(zh, str)
            or not ZH_CHECK_MIN <= len(zh.strip()) <= ZH_CHECK_MAX
        ):
            raise ValueError(
                f"Expected a Chinese summary of {ZH_CHECK_MIN}–{ZH_CHECK_MAX} chars"
            )
        if not isinstance(en, str) or not 1 <= len(en.strip()) <= EN_CHECK_MAX:
            raise ValueError(
                f"Expected an English summary of at most {EN_CHECK_MAX} characters"
            )
        if (
            not isinstance(tags, list)
            or not 1 <= len(tags) <= MAX_ADDON_TAGS
            or any(tag not in VALID_ADDON_TAGS for tag in tags)
            or len(set(tags)) != len(tags)
        ):
            raise ValueError("Expected one or two distinct catalog tags")
        if major is not None and (type(major) is not int or major < 0):
            raise ValueError("Invalid cached add-on major version")
        return cls(zh.strip(), en.strip(), normalize_tags(tags), major)
