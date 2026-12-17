"""bin/check-release-changelog: main and release tags carry a released CHANGELOG."""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from importlib.machinery import SourceFileLoader
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "bin" / "check-release-changelog"
_loader = SourceFileLoader("check_release_changelog", str(SCRIPT))
_spec = importlib.util.spec_from_loader(_loader.name, _loader)
assert _spec is not None
guard = importlib.util.module_from_spec(_spec)
_loader.exec_module(guard)

RELEASED = (
    "# Changelog\n\n## v1.1.0 — 2026-12-19\n\n- a change\n\n## v1.0.0 — 2026-10-18\n\n- first\n"
)
PENDING = "# Changelog\n\n## Unreleased\n\n- a change\n\n## v1.0.0 — 2026-10-18\n\n- first\n"


def test_a_released_changelog_passes():
    assert guard.problems(RELEASED, "1.1.0") == []


def test_unreleased_in_a_bullet_is_not_a_section():
    text = RELEASED.replace("- a change", "- drops the unreleased cache")
    assert guard.problems(text, "1.1.0") == []


@pytest.mark.parametrize(
    "heading",
    ["## Unreleased", "## [Unreleased]", "## unreleased", "## UNRELEASED — pending"],
)
def test_an_unreleased_top_section_is_refused(heading):
    found = guard.problems(PENDING.replace("## Unreleased", heading), "1.0.0")
    assert f"'{heading}' is an unreleased section" in found
    assert any(p.startswith("the first ## heading is") for p in found)


@pytest.mark.parametrize("heading", ["### Unreleased", "## v1.1.1 (unreleased)"])
def test_an_unreleased_section_anywhere_is_refused(heading):
    text = RELEASED.replace("- first\n", f"- first\n\n{heading}\n\n- later\n")
    assert guard.problems(text, "1.1.0") == [f"'{heading}' is an unreleased section"]


@pytest.mark.parametrize(
    "heading",
    ["## v1.1.0", "## 1.1.0 — 2026-12-19", "## [1.1.0] — 2026-12-19", "## v1.1.0 - 2026-12-19"],
)
def test_a_top_heading_not_in_the_release_form_is_refused(heading):
    found = guard.problems(RELEASED.replace("## v1.1.0 — 2026-12-19", heading), "1.1.0")
    assert found == [f"the first ## heading is '{heading[3:]}', not 'vX.Y.Z — YYYY-MM-DD'"]


def test_a_changelog_with_no_section_is_refused():
    assert guard.problems("# Changelog\n", "1.1.0") == [
        "the first ## heading is '', not 'vX.Y.Z — YYYY-MM-DD'"
    ]


def test_the_top_section_names_pyprojects_version():
    assert guard.problems(RELEASED, "1.0.0") == [
        "the top section is v1.1.0 but pyproject.toml says 1.0.0"
    ]


def test_the_date_is_a_real_date():
    text = RELEASED.replace("2026-12-19", "2026-13-45")
    assert guard.problems(text, "1.1.0") == ["2026-13-45 is not a date"]


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def _commit(repo: Path, changelog: str, version: str) -> str:
    (repo / "CHANGELOG.md").write_text(changelog)
    (repo / "pyproject.toml").write_text(f'[project]\nname = "x"\nversion = "{version}"\n')
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "c")
    return _git(repo, "rev-parse", "HEAD")


def _run(repo: Path, **env: str) -> int:
    clean = {k: v for k, v in os.environ.items() if not k.startswith("PRE_COMMIT_")}
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--main"],
        cwd=repo,
        env={**clean, **env},
        capture_output=True,
        text=True,
    ).returncode


@pytest.fixture
def repo(tmp_path):
    _git(tmp_path, "init", "-q", "-b", "main")
    return tmp_path


def test_a_commit_on_main_is_checked_and_other_branches_are_not(repo):
    _commit(repo, PENDING, "1.0.0")
    assert _run(repo) == 1
    _git(repo, "switch", "-q", "-c", "feature")
    assert _run(repo) == 0


@pytest.mark.parametrize(
    ("remote_branch", "checked"),
    [("refs/heads/main", True), ("refs/tags/v1.1.0", True), ("refs/heads/feature", False)],
)
def test_a_push_reads_the_pushed_commit_not_the_working_tree(repo, remote_branch, checked):
    pending = _commit(repo, PENDING, "1.0.0")
    released = _commit(repo, RELEASED, "1.1.0")
    _git(repo, "switch", "-q", "-c", "feature")
    assert _run(repo, PRE_COMMIT_REMOTE_BRANCH=remote_branch, PRE_COMMIT_TO_REF=released) == 0
    rc = _run(repo, PRE_COMMIT_REMOTE_BRANCH=remote_branch, PRE_COMMIT_TO_REF=pending)
    assert rc == (1 if checked else 0)
