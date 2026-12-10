"""Regression tests for the Python runtime used by GitHub Actions."""

from pathlib import Path
from unittest.mock import Mock

import pytest

from zotero_scraper.__main__ import _has_github_capacity

PROJECT_ROOT = Path(__file__).parents[2]
WORKFLOWS = (
    ".github/workflows/main.yml",
    ".github/workflows/addon-tag-review.yml",
)


@pytest.mark.parametrize("workflow", WORKFLOWS)
def test_workflow_uses_latest_python_runtime(workflow):
    """CI should run the latest Python version supported by the project."""
    content = (PROJECT_ROOT / workflow).read_text(encoding="utf-8")

    assert "runs-on: ubuntu-latest" in content
    assert "actions/checkout@v7" in content
    assert "actions/setup-python@v7" in content
    assert 'python-version: "3.15"' in content
    assert "python-version: 3.x" not in content


def test_runtime_dependencies_support_python_315():
    """The JSON parser must not depend on modules removed in Python 3.15."""
    requirements = (PROJECT_ROOT / "requirements.txt").read_text(encoding="utf-8")
    project = (PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8")

    assert "commentjson" not in requirements
    assert "commentjson" not in project
    assert "json5>=0.17.3" in requirements
    assert '"json5>=0.17.3"' in project


@pytest.mark.parametrize("rate", [None, {"remaining": 0}])
def test_rate_limit_guard_rejects_unavailable_or_exhausted_budget(rate):
    """The CLI must stop before publication without GitHub API capacity."""
    client = Mock()
    client.get_rate_limit.return_value = rate

    assert not _has_github_capacity(client, "test", Mock())


def test_main_workflow_queues_concurrent_runs():
    """Main scraping runs must serialize without cancelling an active publish."""
    content = (PROJECT_ROOT / ".github/workflows/main.yml").read_text(encoding="utf-8")

    assert "concurrency:" in content
    assert "group: ${{ github.workflow }}" in content
    assert "cancel-in-progress: false" in content
