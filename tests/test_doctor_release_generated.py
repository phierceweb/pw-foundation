"""Generated CHANGELOGs for ``release.versions``. Each case's expected row comes from the blocks
the file was built from, never from reading the file back."""

from __future__ import annotations

import random

from pw_foundation import _doctor_release
from pw_foundation._doctor_release import release_checks

_CASES = 10_000

_UNRELEASED = (
    "## Unreleased",
    "## [Unreleased]",
    "## unreleased",
    "## UNRELEASED",
    "## Unreleased — next",
    "## Next (unreleased)",
    "## Unreleased   ",
)
_VERSION = (
    "## v{v}",
    "## [{v}]",
    "## {v}",
    "## v{v} — 2026-01-02",
    "## [{v}] — 2026-01-02",
    "## {v} (2026-01-02)",
)
_VERSION_UNRELEASED = ("## {v} — unreleased", "## [{v}] (Unreleased)", "## v{v} UNRELEASED")
_OTHER = ("## Notes", "## Upgrading", "## api_unreleased removal", "## unreleased_api removal")
# None of these is a ``## `` heading at the start of a line.
_BODY = (
    "- a change",
    "",
    "Unreleased work is not listed here.",
    "- drops the unreleased cache",
    "### Unreleased",
    "# Unreleased",
    "#### unreleased",
    "##Unreleased",
    "    ## Unreleased",
    "text ## Unreleased",
    "### v9.9.9",
    "a\x0c## Unreleased",
    "b\u2028## Unreleased",
    "c\x0b## 9.9.9",
    "d\x85## [Unreleased]",
)


def _version(rng: random.Random) -> str:
    base = f"{rng.randint(0, 3)}.{rng.randint(0, 30)}"
    if rng.random() < 0.85:
        base += f".{rng.randint(0, 20)}"
    return base + rng.choice(("", "", "", "", "rc1", "a2"))


def _case(rng: random.Random) -> tuple[str | None, str | None, str, str | None]:
    """``(pyproject version, changelog text, expected status, heading the WARN names)``."""
    lines = ["# Changelog", *(rng.choice(_BODY) for _ in range(rng.randint(0, 3)))]
    first_version: str | None = None
    flagged: str | None = None
    for _ in range(rng.choice((0, 1, 2, 2, 3, 3, 4))):
        kind = rng.choice(("version",) * 5 + ("unreleased",) * 3 + ("both", "other", "other"))
        v = _version(rng)
        if kind == "unreleased":
            heading = rng.choice(_UNRELEASED)
        elif kind == "version":
            heading = rng.choice(_VERSION).format(v=v)
        elif kind == "both":
            heading = rng.choice(_VERSION_UNRELEASED).format(v=v)
        else:
            heading = rng.choice(_OTHER)
        if first_version is None:
            if kind in ("unreleased", "both") and flagged is None:
                flagged = heading.rstrip()
            if kind in ("version", "both"):
                first_version = v
        lines += [heading, *(rng.choice(_BODY) for _ in range(rng.randint(0, 3)))]
    text = rng.choice(("\n", "\n", "\n", "\r\n")).join(lines) + rng.choice(("\n", ""))
    changelog = None if rng.random() < 0.02 else text
    if changelog is None:
        first_version = None

    roll = rng.random()
    if roll < 0.05:
        return None, changelog, "SKIP", None
    if first_version is None:
        return _version(rng), changelog, "WARN no heading", None
    if roll < 0.30:
        other = _version(rng)
        while other == first_version:
            other = _version(rng)
        return other, changelog, "FAIL", None
    if flagged is not None:
        return first_version, changelog, "WARN unreleased", flagged
    return first_version, changelog, "PASS", None


def test_generated_changelogs_get_the_row_their_headings_call_for(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(_doctor_release, "_git", lambda *args: (0, ""))
    rng = random.Random(20261221)
    kinds = {"PASS": 0, "FAIL": 0, "SKIP": 0, "WARN no heading": 0, "WARN unreleased": 0}
    for _ in range(_CASES):
        version, changelog, expected, flagged = _case(rng)
        project = '[project]\nname = "x"\n' + (f'version = "{version}"\n' if version else "")
        (tmp_path / "pyproject.toml").write_text(project)
        (tmp_path / "CHANGELOG.md").unlink(missing_ok=True)
        if changelog is not None:
            (tmp_path / "CHANGELOG.md").write_bytes(changelog.encode())
        row = next(r for r in release_checks() if r.name == "versions")
        case = (version, changelog, row.detail)
        assert row.status == expected.split()[0], case
        if expected == "WARN unreleased":
            assert f"'{flagged}'" in row.detail, case
        if expected == "WARN no heading":
            assert "no version heading" in row.detail, case
        kinds[expected] += 1
    assert kinds["PASS"] > 2_500 and kinds["WARN unreleased"] > 1_500, kinds
    assert kinds["FAIL"] > 1_500 and kinds["WARN no heading"] > 1_000 and kinds["SKIP"] > 300, kinds
