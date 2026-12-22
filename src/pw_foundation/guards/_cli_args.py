"""``pw-guards``' command line: its arguments, and the checks on the values they resolve to."""

from __future__ import annotations

import argparse

from pw_foundation.guards.comments import total_root_problems
from pw_foundation.guards.config import GuardsConfig

DEFAULT_CONFIG = ".pw-guards.toml"


def config_problems(*, hard: int, soft: int, cfg: GuardsConfig, roots: list[str]) -> list[str]:
    """Nonsense-value checks for the resolved gate config (fail loud, exit 2)."""
    out = total_root_problems(roots, cfg.comment_budget) if cfg.comment_budget is not None else []
    if hard <= 0:
        out.append(f"hard must be positive (got {hard})")
    if soft <= 0:
        out.append(f"soft must be positive (got {soft})")
    if cfg.util <= 0:
        out.append(f"util must be positive (got {cfg.util})")
    if not 0 < cfg.soft_fraction <= 1:
        out.append(f"soft_fraction must be in (0, 1] (got {cfg.soft_fraction})")
    bad_layers = {k: v for k, v in cfg.layers.items() if v <= 0}
    if bad_layers:
        out.append(f"layers limits must be positive (got {bad_layers})")
    bad_baseline = {k: v for k, v in cfg.baseline.items() if v <= 0}
    if bad_baseline:
        out.append(f"baseline counts must be positive (got {bad_baseline})")
    return out


def gate_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="pw-guards", description="pw-foundation structural gate")
    parser.add_argument("--config", default=DEFAULT_CONFIG)
    parser.add_argument("--root", default=None)
    parser.add_argument("--hard", type=int, default=None)
    parser.add_argument("--soft", type=int, default=None)
    parser.add_argument("--baseline", default=None)
    parser.add_argument(
        "--emit-allowlist",
        action="store_true",
        help="print a paste-ready [tool.pw_guards.layering_allowlist] block for "
        "current violations instead of failing (gate adoption helper)",
    )
    parser.add_argument(
        "--emit-baseline",
        action="store_true",
        help="print a paste-ready [tool.pw_guards.baseline] block grandfathering "
        "every file currently over its hard limit (gate adoption helper)",
    )
    parser.add_argument(
        "--framework",
        action="store_true",
        help="run only the framework check, with every rule on when "
        "[tool.pw_guards.framework] is absent",
    )
    parser.add_argument(
        "--report",
        action="store_true",
        help="list framework breaches without failing on them (rollout)",
    )
    return parser
