"""Generated rule manifests: ``pw-doctor`` completes on any manifest, and its ``leftovers`` row names
exactly the rules ``pw-setup`` could have copied that no installed package ships and that are still
files in ``.ai/rules``. The truth comes from how each case was built."""

from __future__ import annotations

import json
import os
import random
import re
import shutil
from pathlib import Path

import pytest

from pw_foundation import doctor
from pw_foundation._wiring_check import _check_wiring, _leftovers_row
from pw_foundation.wiring import _ensure_wiring, installed_rules_dir

_CASES = 2_000
_SHIPPED = sorted(p.name for p in installed_rules_dir().glob("*.md"))
_PLAIN = [
    "anti-patterns.md",
    "layering.md",
    "x.md",
    "ünïcode.md",
    "with space.md",
    "[b]rk.md",
    "noext",
]
_PATHLIKE = ["sub/x.md", "../outside.md", "./dot.md", "", ".", "..", "ABSOLUTE"]
_STATES = ("missing", "file", "dir", "link-file", "link-broken", "link-dir")
_NOT_A_DICT = ("[]", '"rules"', "3", "null", "true", '[{"x.md": "0"}]')
_BROKEN = ("{not json", "", "\udcff", "[" * 50_000, "DIR", "MISSING")


@pytest.fixture(scope="module")
def project(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("leftovers") / "proj"
    (root / "src" / "proj").mkdir(parents=True)
    (root / "src" / "proj" / "__init__.py").write_text("")
    (root / "pyproject.toml").write_text('[project]\nname = "proj"\n')
    _ensure_wiring(root)
    return root


def _place(path: Path, state: str, outside: Path) -> bool:
    """Make ``state`` at ``path``; True when it is a file there afterwards."""
    if state == "missing":
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    if state == "file":
        path.write_text("a rule\n")
    elif state == "dir":
        path.mkdir()
    elif state == "link-file":
        path.symlink_to(outside / "target.md")
    elif state == "link-broken":
        path.symlink_to(outside / "nowhere.md")
    elif state == "link-dir":
        path.symlink_to(outside)
    return state in ("file", "link-file")


def _remove(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.is_dir():
        shutil.rmtree(path)


def test_generated_manifests(project: Path, tmp_path: Path, monkeypatch, capsys) -> None:
    rules = project / ".ai" / "rules"
    manifest_path = rules / ".pw-setup.json"
    original = manifest_path.read_text()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "target.md").write_text("a rule elsewhere\n")
    rng = random.Random(20261219)
    kinds = {"dict": 0, "not_a_dict": 0, "broken": 0, "expected_named": 0, "pathlike_present": 0}
    for i in range(_CASES):
        placed: list[Path] = []
        expected: set[str] = set()
        roll = rng.random()
        if roll < 0.75:
            kinds["dict"] += 1
            manifest: dict[str, str] = {n: "0" * 64 for n in rng.sample(_SHIPPED, k=3)}
            for name in rng.sample(_PLAIN + _PATHLIKE, k=rng.randint(1, 6)):
                key = str(outside / "abs.md") if name == "ABSOLUTE" else name
                manifest[key] = rng.choice(("0" * 64, "", "x"))
                target = rules / key
                state = rng.choice(_STATES)
                if name in _PATHLIKE:
                    if name == "ABSOLUTE" and state != "missing":
                        (outside / "abs.md").write_text("not a rule\n")
                        kinds["pathlike_present"] += 1
                    elif name.endswith(".md") and state != "missing" and not target.exists():
                        if _place(target, state, outside):
                            kinds["pathlike_present"] += 1
                        placed.append(target)
                    continue
                if _place(target, state, outside):
                    expected.add(key)
                placed.append(target)
            manifest_path.write_text(json.dumps(manifest))
        elif roll < 0.88:
            kinds["not_a_dict"] += 1
            manifest_path.write_text(rng.choice(_NOT_A_DICT))
        else:
            kinds["broken"] += 1
            raw = rng.choice(_BROKEN)
            manifest_path.unlink()
            if raw == "DIR":
                manifest_path.mkdir()
            elif raw == "\udcff":
                manifest_path.write_bytes(b"\xff\xfe{")
            elif raw != "MISSING":
                manifest_path.write_text(raw)
        kinds["expected_named"] += bool(expected)

        _, status, detail = _leftovers_row(project)
        named = {n for n in _PLAIN if f".ai/rules/{n} " in detail or f".ai/rules/{n}," in detail}
        assert named == expected, (
            i,
            manifest_path.read_text()[:200] if manifest_path.is_file() else "-",
            detail,
        )
        assert (status == "WARN") == bool(expected), (i, status, detail)
        assert detail.count(".ai/rules/") == len(expected), (i, detail)
        if i % 100 == 0:
            assert ("leftovers", status, detail) in _check_wiring(project)
            monkeypatch.chdir(project)
            monkeypatch.setenv("COLUMNS", "400")
            doctor.run_cli([])
            out = capsys.readouterr().out
            squeezed = re.sub(r"[\s\u2500-\u257f]", "", out)
            assert all(re.sub(r"\s", "", f".ai/rules/{n}") in squeezed for n in expected), (
                sorted(expected),
                out[-1500:],
            )

        for p in placed:
            _remove(p)
        for p in (outside / "abs.md", rules / "sub"):
            _remove(p)
        _remove(manifest_path)
        manifest_path.write_text(original)
    assert os.listdir(outside) == ["target.md"]
    assert (
        kinds["dict"] > 1_300 and kinds["expected_named"] > 500 and kinds["pathlike_present"] > 200
    )
    assert kinds["not_a_dict"] > 150 and kinds["broken"] > 150, kinds
