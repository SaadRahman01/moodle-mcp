"""Guards on release metadata — a version skew ships a mislabelled package."""
from __future__ import annotations

import pathlib
import re

import moodle_mcp

ROOT = pathlib.Path(__file__).resolve().parent.parent


def _pyproject_version() -> str:
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    m = re.search(r'^version\s*=\s*"([^"]+)"', text, re.M)
    assert m, "no version in pyproject.toml"
    return m.group(1)


def test_dunder_version_matches_pyproject() -> None:
    assert moodle_mcp.__version__ == _pyproject_version()


def test_changelog_documents_current_version() -> None:
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert f"[{_pyproject_version()}]" in changelog


def test_user_agent_tracks_major_minor() -> None:
    """The UA string is sent to moodledev.io; a stale one misreports the client."""
    from moodle_mcp.config import USER_AGENT

    major_minor = ".".join(_pyproject_version().split(".")[:2])
    assert f"moodle-mcp/{major_minor}" in USER_AGENT
