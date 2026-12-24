"""``AppConfig`` over generated classes and environments: a setting warns exactly when its
environment value was generated as a number that cannot be read, and falls back to its default."""

from __future__ import annotations

import json
import logging
import random
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

from pw_foundation.config import AppConfig

LOWER = "pwf_gen_lower"  # the environment reaches it, YAML does not
NAMES = [*(f"PWF_GEN_{i}" for i in range(5)), LOWER]
PRIVATE = "_PWF_GEN_PRIVATE"
KINDS = ("int", "float", "bool", "list", "str")
DEFAULTS: dict[str, list[Any]] = {
    "int": [0, 7, -3],
    "float": [0.0, 1.5, -2.0],
    "bool": [True, False],
    "list": [[], ["a"]],
    "str": ["", "text"],
}

# (text, what it reads as) for a readable number; the unreadable ones are only text.
READABLE = {
    "int": [("5", 5), (" 5 ", 5), ("+5", 5), ("-5", -5), ("1_000", 1000), ("007", 7), ("5\n", 5)],
    "float": [
        ("0.5", 0.5),
        (" 0.5\t", 0.5),
        ("+.5", 0.5),
        ("-2.", -2.0),
        ("1_0.5", 10.5),
        ("1e3", 1000.0),
        ("5", 5.0),
        ("nan", float("nan")),
        ("inf", float("inf")),
        ("-Infinity", float("-inf")),
    ],
}
UNREADABLE = {
    "int": ["", "  ", "5.0", "5s", "1e3", "nan", "inf", "0x10", "1__0", "_5", "5_", "1,000", "- 5"],
    "float": ["", "  ", "5s", "0,5", "1.2.3", "0x10", "1__0.5", "_5", "5%", "- 5", "one", "1e"],
}
OTHER = {
    "bool": [("yes", True), (" ON ", True), ("0", False), ("", False), ("5s", False)],
    "list": [("a, b", ["a", "b"]), ("", []), (" , ", []), ("5s", ["5s"])],
    "str": [("  x  ", "x"), ("", ""), ("5s", "5s"), ("nan", "nan")],
}
TYPED_YAML = {
    "int": [(4, 4)],
    "float": [(2.5, 2.5), (4, 4.0)],
    "bool": [(True, True), (False, False)],
    "list": [(["y"], ["y"])],
    "str": [("yaml", "yaml")],
}


def _text(rng: random.Random, kind: str, default: Any) -> tuple[str, Any, bool]:
    """A string value, what the setting becomes, and whether it is an unreadable number."""
    if kind in UNREADABLE and rng.random() < 0.5:
        return rng.choice(UNREADABLE[kind]), default, True
    text, value = rng.choice(READABLE[kind] if kind in READABLE else OTHER[kind])
    return text, value, False


class Case:
    """Classes to build, the environment and YAML to build from, and what must come out."""

    def __init__(self, rng: random.Random) -> None:
        self.levels: list[dict[str, Any]] = []
        self.values: dict[str, Any] = {}
        self.warnings: dict[str, tuple] = {}
        self.env: dict[str, str] = {}
        self.yaml: dict[str, Any] = {}
        self.reached: list[str] = []
        kinds: dict[str, str] = {}

        for _ in range(rng.randint(1, 3)):
            level: dict[str, Any] = {}
            for name in [n for n in NAMES if rng.random() < 0.5]:
                before = kinds.get(name)
                if before is None or rng.random() < 0.3:
                    kinds[name] = rng.choice(KINDS)
                if before is not None:
                    other = " as another kind" if kinds[name] != before else ""
                    self.reached.append(f"declared again{other}")
                level[name] = self.values[name] = rng.choice(DEFAULTS[kinds[name]])
            self.levels.append(level)
        self.reached.append(f"{len(self.levels)} classes")

        for name in NAMES:
            if name in kinds:
                self._give(rng, name, kinds[name], self.values[name])
            elif rng.random() < 0.5:
                self.env[name] = rng.choice(UNREADABLE["int"])
                self.reached.append("set but not declared")
        self.levels[0][PRIVATE] = 3
        self.env[PRIVATE] = "5s"

    def _give(self, rng: random.Random, name: str, kind: str, default: Any) -> None:
        in_yaml, in_env = rng.random() < 0.4, rng.random() < 0.6
        if in_yaml:
            if rng.random() < 0.5:
                self.yaml[name], value, bad = _text(rng, kind, default)
                self.reached += ["unreadable YAML string"] * (bad and not in_env)
            else:
                self.yaml[name], value = rng.choice(TYPED_YAML[kind])
            if name != LOWER:
                self.values[name] = value
        if in_env:
            self.env[name], self.values[name], bad = _text(rng, kind, default)
            self.reached.append(f"{'unreadable' if bad else 'readable'} {kind}")
            if bad:
                self.warnings[name] = (self.env[name], kind, default)

    def build(self, base: type, scratch: Path) -> Any:
        cls = base
        for i, level in enumerate(self.levels):
            cls = type(f"Level{i}", (cls,), dict(level))
        if self.yaml:
            scratch.write_text(json.dumps(self.yaml))  # JSON is YAML
        with pytest.MonkeyPatch.context() as patch:
            for name in NAMES:
                patch.delenv(name, raising=False)
            for name, value in self.env.items():
                patch.setenv(name, value)
            return cls(yaml_file=scratch if self.yaml else None)


REACHED = {
    *(f"readable {kind}" for kind in KINDS),
    *(f"unreadable {kind}" for kind in UNREADABLE),
    *(f"{n} classes" for n in (1, 2, 3)),
    "declared again",
    "declared again as another kind",
    "set but not declared",
    "unreadable YAML string",
}


def same(a: Any, b: Any) -> bool:
    return type(a) is type(b) and (a == b or (a != a and b != b))


class _Records(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.events: list[dict] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.events.append(dict(record.msg))


@pytest.mark.usefixtures("reset_logging")
def test_a_setting_warns_exactly_when_its_number_was_generated_unreadable(tmp_path):
    rng = random.Random(1300)
    records = _Records()
    logging.getLogger("pw_foundation").addHandler(records)
    reached: Counter[str] = Counter()
    for _ in range(3000):
        case = Case(rng)
        records.events.clear()
        cfg = case.build(AppConfig, tmp_path / "config.yaml")
        reached.update(case.reached)
        shown = (case.levels, case.env, case.yaml)
        for name in NAMES:
            assert hasattr(cfg, name) == (name in case.values), shown
        for name, value in case.values.items():
            assert same(getattr(cfg, name), value), (name, shown)
        warned = {
            e["var"]: (e["event"], e["value"], e["expected"], e["falling_back_to"])
            for e in records.events
        }
        assert len(warned) == len(records.events), shown  # one each
        assert warned == {n: ("env_var_malformed", *w) for n, w in case.warnings.items()}, shown
    assert reached.keys() == REACHED
    assert min(reached.values()) > 200, reached
