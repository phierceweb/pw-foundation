"""Generated guard plugins: each is either refused with a ``ConfigurationError`` naming the plugin
(the gate exits 2) or every reader of its rules completes, and a plugin valid by construction is
never refused. Faults inside one rule's fields are counted, not asserted."""

from __future__ import annotations

import importlib.machinery
import random
import re
import sys
import types
from pathlib import Path

import pytest

from pw_foundation.exceptions import ConfigurationError
from pw_foundation.guards import framework_rules
from pw_foundation.guards.framework import active_rules, scan_framework
from pw_foundation.guards.framework_config import FrameworkConfig, parse_framework_config
from pw_foundation.guards.framework_rules import RULES, FrameworkRule
from pw_foundation.guards.layering import check_layering
from pw_foundation.guards.structure import run_cli

_CASES = 6_000
_PLUGIN = "generated_guards_plugin"
_BASE_NAMES = [r.name for r in RULES]
_SOURCE = (
    "import requests\nimport logging\nimport os\nfrom pw_core.db import x\n"
    "def f():\n    print(os.environ['A'])\n    raise ValueError('x')\n"
)


class _Sub(FrameworkRule):
    pass


def _rule(rng: random.Random, name: str) -> FrameworkRule:
    kind = rng.choice(("import", "raise", "call", "json-write"))
    pattern = (
        re.compile(rf"\b{re.escape(name)}\b") if kind == "call" and rng.random() < 0.8 else None
    )
    cls = _Sub if rng.random() < 0.1 else FrameworkRule
    return cls(
        name=name,
        kind=kind,
        use="x.y",
        why="because",
        pattern=pattern,
        default_on=rng.random() < 0.8,
    )


def _plugin_attrs(rng: random.Random) -> tuple[dict[str, object], str]:
    """Attributes for one plugin and how it was built: valid, container (refused) or field."""
    names = [f"r{i}" for i in range(rng.randint(0, 5))]
    rules: list[object] = [_rule(rng, n) for n in names]
    how = "valid"
    fault = rng.random()
    if fault < 0.15:
        how = "container"
        rules.append(rng.choice((None, "requests", 3, object(), ("tuple",))))
    elif fault < 0.25:
        how = "container"
        rules.append(_rule(rng, rng.choice([*_BASE_NAMES, *(names or ["r0"])])))
        if not names:
            rules.append(_rule(rng, "r0"))
    elif fault < 0.32:
        how = "container"
        rules.append(
            FrameworkRule(
                name="odd", kind=rng.choice(("telepathy", "", "IMPORT")), use="u", why="w"
            )
        )
    elif fault < 0.40:
        how = "field"
        rules.append(
            rng.choice(
                (
                    FrameworkRule(name="pat", kind="call", use="u", why="w", pattern="print"),  # type: ignore[arg-type]
                    FrameworkRule(name=7, kind="import", use="u", why="w"),  # type: ignore[arg-type]
                    FrameworkRule(name="", kind="import", use="u", why="w"),
                    FrameworkRule(name="none-use", kind="import", use=None, why=None),  # type: ignore[arg-type]
                )
            )
        )
    container = rng.choices(
        (tuple, list, "set", "gen", "none", "dict", "str", "missing"),
        weights=(8, 4, 1, 1, 1, 1, 1, 2),
    )[0]
    attrs: dict[str, object] = {}
    if container in (tuple, list):
        attrs["RULES"] = container(rules)
    elif container == "missing":
        how = "valid"
    else:
        how = "container"
        attrs["RULES"] = {
            "set": set(),  # the container type alone is the fault
            "gen": (r for r in rules),
            "none": None,
            "dict": {"requests": rules},
            "str": "requests",
        }[container]
    modules = rng.choices(
        (
            ("pw_core.db",),
            ["pw_core.db", "pw_core.db.connection"],
            (),
            ("",),
            "none",
            "str",
            (1,),
            "missing",
        ),
        weights=(4, 4, 2, 1, 1, 1, 1, 3),
    )[0]
    if modules == "missing":
        pass
    elif modules in ("none", "str") or modules == (1,):
        how = "container"
        attrs["DB_MODULES"] = {"none": None, "str": "pw_core.db"}.get(modules, modules)  # type: ignore[arg-type]
    else:
        attrs["DB_MODULES"] = modules
    return attrs, how


def _install(monkeypatch: pytest.MonkeyPatch, attrs: dict[str, object]) -> None:
    mod = types.ModuleType(_PLUGIN)
    mod.__spec__ = importlib.machinery.ModuleSpec(_PLUGIN, None, origin=f"/fake/{_PLUGIN}.py")
    for k, v in attrs.items():
        setattr(mod, k, v)
    monkeypatch.setitem(sys.modules, _PLUGIN, mod)


def _readers(root: Path) -> int:
    names = framework_rules.rule_names()
    framework_rules.layering_db_modules()
    cfg = parse_framework_config({"disable": ["print"]})
    with pytest.raises(ConfigurationError):
        FrameworkConfig(disable=("no-such-rule",))
    active_rules(cfg)
    scan_framework(root / "src", cfg)
    check_layering(root / "app")
    assert all(n in names for n in _BASE_NAMES)
    return run_cli([])


def test_generated_plugins(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "m.py").write_text(_SOURCE)
    (tmp_path / "app" / "orchestrators").mkdir(parents=True)
    (tmp_path / "app" / "orchestrators" / "flow.py").write_text("from pw_core.db import x\n")
    (tmp_path / ".pw-guards.toml").write_text(
        '[tool.pw_guards]\nroot = "src"\n[tool.pw_guards.framework]\ndisable = ["print"]\n'
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(framework_rules, "_PLUGIN_MODULE", _PLUGIN)
    rng = random.Random(20261219)
    counts = {"valid": 0, "container": 0, "field": 0, "container_refused": 0}
    field_outcomes: dict[str, int] = {}
    for i in range(_CASES):
        attrs, how = _plugin_attrs(rng)
        _install(monkeypatch, attrs)
        counts[how] += 1
        try:
            code = _readers(tmp_path)
        except ConfigurationError as e:
            assert how != "valid", (i, attrs, e)
            assert _PLUGIN in str(e), (i, e)
            capsys.readouterr()
            assert run_cli([]) == 2, (i, attrs)
            out = capsys.readouterr().out
            assert _PLUGIN in out and "malformed config" not in out, (i, out)
            counts["container_refused"] += how == "container"
            if how == "field":
                field_outcomes["refused"] = field_outcomes.get("refused", 0) + 1
            continue
        except Exception as e:  # noqa: BLE001 - counted below, asserted only for valid plugins
            assert how == "field", (i, attrs, repr(e))
            field_outcomes[type(e).__name__] = field_outcomes.get(type(e).__name__, 0) + 1
            continue
        capsys.readouterr()
        assert how != "container", (i, attrs, code)
        assert code in (0, 1), (i, attrs, code)
        if how == "field":
            field_outcomes["completed"] = field_outcomes.get("completed", 0) + 1
    assert counts["container_refused"] == counts["container"], counts
    assert counts["valid"] > 2_000 and counts["container"] > 2_500 and counts["field"] > 250, counts
    print("generated plugins:", counts, "field faults:", field_outcomes)
