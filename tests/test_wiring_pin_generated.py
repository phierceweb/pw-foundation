"""Generated versions: the pin ``pw-setup`` prints admits the installed release and stops at the next
breaking one — the next minor for 0.x, the next major from 1.0. ``packaging`` is the oracle."""

from __future__ import annotations

import random

import pytest
from packaging.specifiers import SpecifierSet
from packaging.version import Version

from pw_foundation import wiring

_CASES = 10_000
_SUFFIXES = ("", "", "", ".post1", "+local.7", "rc1", "a2", "b1", ".dev3")


def _versions() -> list[tuple[str, bool]]:
    """``(version, set_aside)``: from 1.0 a two-part version with a local tag is set aside: its
    pin is not a valid specifier."""
    rng = random.Random(20261219)
    out = []
    for _ in range(_CASES):
        major = rng.choice((0, 0, 0, 1, 2, 10))
        minor = rng.randint(0, 40)
        patch = rng.choice((None, 0, rng.randint(1, 30)))
        suffix = rng.choice(_SUFFIXES)
        release = f"{major}.{minor}" if patch is None else f"{major}.{minor}.{patch}"
        out.append((release + suffix, major > 0 and patch is None and suffix.startswith("+")))
    return out


def _pin_spec(monkeypatch: pytest.MonkeyPatch, version: str) -> SpecifierSet:
    monkeypatch.setattr(wiring, "_installed_version", lambda dist: version)
    pin = wiring._pin("pkg")
    assert pin.startswith('"pkg') and pin.endswith('"'), pin
    return SpecifierSet(pin[len('"pkg') : -1])


def test_generated_versions_get_a_pin_that_admits_them_and_stops_at_the_next_break(monkeypatch):
    kinds = {"final": 0, "pre": 0, "set_aside": 0}
    for raw, set_aside in _versions():
        if set_aside:
            kinds["set_aside"] += 1
            continue
        v = Version(raw)
        spec = _pin_spec(monkeypatch, raw)
        major, minor = v.release[0], v.release[1]
        breaking = Version(f"0.{minor + 1}.0") if major == 0 else Version(f"{major + 1}.0.0")
        assert not spec.contains(breaking, prereleases=True), (raw, str(spec))
        if v.is_prerelease:
            kinds["pre"] += 1
            assert spec.contains(Version(v.base_version), prereleases=True), (raw, str(spec))
        else:
            kinds["final"] += 1
            assert spec.contains(v), (raw, str(spec))
            later = Version(f"{major}.{minor}.{(v.release[2:] or (0,))[0] + 5}")
            assert spec.contains(later), (raw, str(spec))
    assert kinds["final"] > 5_000 and kinds["pre"] > 2_000 and kinds["set_aside"] < 300, kinds
