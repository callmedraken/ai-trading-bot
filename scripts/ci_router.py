"""Unified path-based CI & local test router for Bot 1, Bot 2, and shared core.

Replaces the legacy 874-line checkpoint-source-gates.yml routing with a fast,
fail-closed, path-aware test matrix:
- Docs-only (`docs/**`, `*.md`): lint/diff only (0 pytest jobs).
- Bot 2 only (`src/trading_bot/intraday_bot/**`, `tests/experiments/test_bot2_*.py`):
  runs `test-bot2` (~50s CI / ~3s local).
- Bot 1 only (`src/trading_bot/portfolio_manager/**`, `tests/portfolio_manager/**`):
  runs `test-bot1` (~1.5m CI / ~35s local).
- Both bots only (no shared files): runs `test-bot1` + `test-bot2` in parallel.
- Shared core, scripts, dependencies, or CI workflow changes: runs `test-bot1`,
  `test-bot2`, and `test-core` in parallel (~2m wall-clock CI).
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

CORE_TEST_DIRS: Final[tuple[str, ...]] = (
    "tests/domain",
    "tests/execution",
    "tests/ledger",
    "tests/risk",
    "tests/market_calendar",
    "tests/market_data",
    "tests/robinhood_mcp",
    "tests/portfolio",
    "tests/strategies",
    "tests/backtesting",
    "tests/integration",
)

CORE_TEST_IGNORES: Final[tuple[str, ...]] = (
    "--ignore=tests/strategies/test_production_strategy_contract.py",
)

_ZERO_SHA: Final[str] = "0" * 40


@dataclass(frozen=True, slots=True)
class CiRoute:
    """Resolved test suites to execute for a diff."""

    run_bot1: bool
    run_bot2: bool
    run_core: bool
    reason: str


def _is_docs_only(normalized: str) -> bool:
    return normalized.startswith("docs/") or normalized.endswith(".md")


def _is_bot2_path(normalized: str) -> bool:
    return normalized.startswith("src/trading_bot/intraday_bot/") or (
        normalized.startswith("tests/experiments/test_bot2_")
        and normalized.endswith(".py")
    )


def _is_bot1_path(normalized: str) -> bool:
    return normalized.startswith(
        "src/trading_bot/portfolio_manager/"
    ) or normalized.startswith("tests/portfolio_manager/")


def route_changed_paths(
    changed_paths: Sequence[str], *, run_all: bool = False
) -> CiRoute:
    """Determine which test suites must run for ``changed_paths`` (fail-closed)."""
    if run_all:
        return CiRoute(True, True, True, "RUN_ALL_REQUESTED")
    if not changed_paths:
        return CiRoute(True, True, True, "EMPTY_DIFF_FAIL_CLOSED")

    seen_bot1 = False
    seen_bot2 = False
    seen_shared = False

    for raw in changed_paths:
        if type(raw) is not str or not raw or "\x00" in raw:
            return CiRoute(True, True, True, "MALFORMED_PATH_FAIL_CLOSED")
        normalized = raw.replace("\\", "/").removeprefix("./")
        parts = normalized.split("/")
        if (
            not normalized
            or normalized.startswith("/")
            or any(part in {"", ".", ".."} for part in parts)
        ):
            return CiRoute(True, True, True, "MALFORMED_PATH_FAIL_CLOSED")
        if _is_docs_only(normalized):
            continue
        if _is_bot2_path(normalized):
            seen_bot2 = True
        elif _is_bot1_path(normalized):
            seen_bot1 = True
        else:
            seen_shared = True

    if seen_shared:
        return CiRoute(True, True, True, "SHARED_CORE_OR_INFRA")
    if seen_bot1 and seen_bot2:
        return CiRoute(True, True, False, "BOTH_BOTS")
    if seen_bot2:
        return CiRoute(False, True, False, "BOT2_ONLY")
    if seen_bot1:
        return CiRoute(True, False, False, "BOT1_ONLY")
    return CiRoute(False, False, False, "DOCS_ONLY")


def resolve_git_changed_paths(repo_root: Path, base_ref: str) -> tuple[str, ...]:
    """Return changed file paths between ``base_ref`` and ``HEAD``."""
    effective_base = base_ref.strip()
    if not effective_base or effective_base == _ZERO_SHA:
        effective_base = "origin/develop"
    verify = subprocess.run(
        ("git", "rev-parse", "--verify", "--quiet", f"{effective_base}^{{commit}}"),
        cwd=repo_root,
        capture_output=True,
        check=False,
    )
    if verify.returncode != 0:
        # Fallback to parent commit when shallow or brand-new history
        effective_base = "HEAD~1"
    diff_proc = subprocess.run(
        (
            "git",
            "diff",
            "--name-only",
            "--no-renames",
            "-z",
            f"{effective_base}..HEAD",
            "--",
        ),
        cwd=repo_root,
        capture_output=True,
        check=False,
    )
    if diff_proc.returncode != 0:
        return ()
    raw = diff_proc.stdout.decode("utf-8")
    return tuple(p for p in raw.removesuffix("\0").split("\0") if p) if raw else ()


def run_local_routed_checks(
    *,
    repo_root: Path,
    base_ref: str = "origin/develop",
    run_all: bool = False,
) -> bool:
    """Run diff/Ruff checks + only the pytest suites routed for the current diff."""
    paths = resolve_git_changed_paths(repo_root, base_ref)
    route = route_changed_paths(paths, run_all=run_all)
    print(
        f"CI_ROUTE reason={route.reason} bot1={route.run_bot1} "
        f"bot2={route.run_bot2} core={route.run_core} files={len(paths)}"
    )

    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen"}
    env["PYTHONPATH"] = str(repo_root / "src")
    steps: list[tuple[str, tuple[str, ...]]] = [
        ("git_diff_check", ("git", "diff", "--check")),
        ("ruff_check", (sys.executable, "-m", "ruff", "check", "--no-cache", ".")),
        (
            "ruff_format",
            (sys.executable, "-m", "ruff", "format", "--check", "--no-cache", "."),
        ),
    ]
    if route.run_bot2:
        bot2_tests = tuple(
            str(p)
            for p in sorted(
                (repo_root / "tests" / "experiments").glob("test_bot2_*.py")
            )
        )
        steps.append(
            ("pytest_bot2", (sys.executable, "-m", "pytest", "-q", *bot2_tests))
        )
    if route.run_bot1:
        steps.append(
            (
                "pytest_bot1",
                (
                    sys.executable,
                    "-m",
                    "pytest",
                    "-q",
                    str(repo_root / "tests" / "portfolio_manager"),
                ),
            )
        )
    if route.run_core:
        steps.append(
            (
                "pytest_core",
                (
                    sys.executable,
                    "-m",
                    "pytest",
                    "-q",
                    *CORE_TEST_IGNORES,
                    *(str(repo_root / d) for d in CORE_TEST_DIRS),
                ),
            )
        )

    for name, cmd in steps:
        res = subprocess.run(cmd, cwd=repo_root, env=env, check=False)
        if res.returncode != 0:
            print(f"LOCAL_CI=FAIL STEP={name} REASON={route.reason}")
            return False

    print(f"LOCAL_CI=PASS REASON={route.reason}")
    return True


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Unified path-based CI and local test router."
    )
    parser.add_argument("--base", default="origin/develop", help="Base Git ref or SHA.")
    parser.add_argument(
        "--run-all",
        action="store_true",
        default=False,
        help="Force all 3 test suites (bot1, bot2, core) to run.",
    )
    parser.add_argument(
        "--github-output",
        type=Path,
        default=None,
        help="Optional GITHUB_OUTPUT path to emit route booleans.",
    )
    parser.add_argument(
        "--run-local",
        action="store_true",
        default=False,
        help="Execute lint/diff and all routed pytest suites locally.",
    )
    args = parser.parse_args(argv)
    repo_root = Path.cwd()

    if args.run_local:
        ok = run_local_routed_checks(
            repo_root=repo_root, base_ref=args.base, run_all=args.run_all
        )
        return 0 if ok else 1

    paths = resolve_git_changed_paths(repo_root, args.base)
    route = route_changed_paths(paths, run_all=args.run_all)
    print(
        f"CI_ROUTE reason={route.reason} bot1={route.run_bot1} "
        f"bot2={route.run_bot2} core={route.run_core} files={len(paths)}"
    )
    if args.github_output is not None:
        with args.github_output.open("a", encoding="utf-8") as handle:
            handle.write(f"run_bot1={str(route.run_bot1).lower()}\n")
            handle.write(f"run_bot2={str(route.run_bot2).lower()}\n")
            handle.write(f"run_core={str(route.run_core).lower()}\n")
            handle.write(f"reason={route.reason}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
