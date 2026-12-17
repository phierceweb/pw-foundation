"""Generated check names and details: ``pw-doctor`` prints each one as written."""

from __future__ import annotations

import random
import re

from pw_foundation import doctor
from pw_foundation.doctor import CheckResult, run_cli

_CASES = 3_000
_PIECES = (
    "[",
    "]",
    "/",
    "\\",
    "[/]",
    "[bold]",
    "[red]",
    "[/red]",
    ":smile:",
    ":warning:",
    "[link=x]",
    "@",
    "#",
    "=",
    " ",
    "a",
    "Z",
    "0",
    "é",
    "日",
    "(x)",
    "{y}",
    ":",
    "-",
    "_",
    ".",
    ",",
)


def _texts() -> list[str]:
    rng = random.Random(20261219)
    return [
        "".join(rng.choice(_PIECES) for _ in range(rng.randint(1, 12))).strip() or "x"
        for _ in range(_CASES)
    ]


def test_generated_text_prints_as_written(monkeypatch, capsys) -> None:
    monkeypatch.setenv("COLUMNS", "1000")
    texts = _texts()
    for start in range(0, _CASES, 50):
        batch = texts[start : start + 50]
        rows = [CheckResult("g", f"n{i}{t}", "PASS", f"<{t}>") for i, t in enumerate(batch)]
        monkeypatch.setattr(doctor, "run_checks", lambda rows=rows, **kw: rows)
        assert run_cli([]) == 0
        lines = capsys.readouterr().out.splitlines()
        for i, t in enumerate(batch):
            assert any(f"g.n{i}{t} " in ln and f"<{t}>" in ln for ln in lines), (t, lines[:3])


def _squeezed(text: str) -> str:
    return re.sub(r"[\s\u2500-\u257f]", "", text)


def test_a_detail_wider_than_the_terminal_folds_without_losing_text(monkeypatch, capsys) -> None:
    monkeypatch.setenv("COLUMNS", "60")
    texts = _texts()
    details = [f"<{' '.join(texts[i : i + 8])}>" for i in range(0, _CASES, 8)]
    for start in range(0, len(details), 25):
        batch = details[start : start + 25]
        rows = [CheckResult("g", f"n{i}", "PASS", d) for i, d in enumerate(batch)]
        monkeypatch.setattr(doctor, "run_checks", lambda rows=rows, **kw: rows)
        assert run_cli([]) == 0
        out = _squeezed(capsys.readouterr().out)
        for i, d in enumerate(batch):
            assert f"PASSg.n{i}{_squeezed(d)}" in out, d
    assert sum(len(d) > 60 for d in details) > 300
