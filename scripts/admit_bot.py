"""Fast standalone pre-publication admission for strictly single-bot diffs.

Enforces fail-closed scope isolation for Bot 1 (``portfolio_manager``) and
Bot 2 (``intraday_bot``) without touching the frozen legacy
``checkpoint-source-gates.yml`` or ``scripts/checkpoint_runner.py`` contracts:
- Clean working tree and fast-forward descendant of ``origin/develop``.
- Every non-doc changed file must stay strictly inside ONE bot's allowlist
  (``bot2`` or ``bot1``). Any shared-core, infrastructure, or mixed-bot diff
  fails closed and directs the operator to full ``.\\ops.ps1 admit``.
- Runs ``git diff --check``, ``ruff check --no-cache .``,
  ``ruff format --check --no-cache .``, and that bot's focused pytest suite.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path


def _is_docs_only_path(normalized: str) -> bool:
    return normalized.startswith("docs/") or normalized.endswith(".md")


def resolve_bot_scoped_profile(changed_paths: Sequence[str]) -> str | None:
    """Return ``'bot2'`` or ``'bot1'`` when all non-doc paths stay in one bot.

    Fail closed (return ``None``) for empty, docs-only, malformed, mixed-bot,
    or shared-core/infrastructure diffs.
    """
    if not changed_paths:
        return None
    seen_bot1 = False
    seen_bot2 = False
    for raw in changed_paths:
        if type(raw) is not str or not raw or "\x00" in raw:
            return None
        normalized = raw.replace("\\", "/").removeprefix("./")
        parts = normalized.split("/")
        if (
            not normalized
            or normalized.startswith("/")
            or any(part in {"", ".", ".."} for part in parts)
        ):
            return None
        if _is_docs_only_path(normalized):
            continue
        is_bot2 = normalized.startswith("src/trading_bot/intraday_bot/") or (
            normalized.startswith("tests/experiments/test_bot2_")
            and normalized.endswith(".py")
        )
        is_bot1 = normalized.startswith(
            "src/trading_bot/portfolio_manager/"
        ) or normalized.startswith("tests/portfolio_manager/")
        if is_bot2:
            seen_bot2 = True
        elif is_bot1:
            seen_bot1 = True
        else:
            return None
    if seen_bot1 == seen_bot2:
        return None
    return "bot2" if seen_bot2 else "bot1"


def _git_changed_paths(repo_root: Path, base_ref: str) -> tuple[str, ...]:
    diff_proc = subprocess.run(
        ("git", "diff", "--name-only", "--no-renames", "-z", f"{base_ref}..HEAD", "--"),
        cwd=repo_root,
        capture_output=True,
        check=False,
    )
    if diff_proc.returncode != 0:
        raise RuntimeError(f"BOT_SCOPED_ADMIT_REJECTED: git diff failed ({base_ref})")
    raw = diff_proc.stdout.decode("utf-8")
    return tuple(p for p in raw.removesuffix("\0").split("\0") if p) if raw else ()


def run_bot_scoped_admission(
    *,
    repo_root: Path,
    base_ref: str = "origin/develop",
    expected_profile: str | None = None,
    require_clean_tree: bool = True,
) -> bool:
    """Run fast fail-closed admission for a strictly single-bot diff."""
    if require_clean_tree:
        porcelain = subprocess.run(
            ("git", "status", "--porcelain"),
            cwd=repo_root,
            capture_output=True,
            text=True,
            check=False,
        )
        if porcelain.returncode != 0 or porcelain.stdout.strip():
            raise RuntimeError("BOT_SCOPED_ADMIT_REJECTED: working tree is dirty")

    ancestor = subprocess.run(
        ("git", "merge-base", "--is-ancestor", base_ref, "HEAD"),
        cwd=repo_root,
        capture_output=True,
        check=False,
    )
    if ancestor.returncode != 0:
        raise RuntimeError(
            f"BOT_SCOPED_ADMIT_REJECTED: HEAD is not a descendant of {base_ref}; "
            "run 'git fetch origin develop && git merge origin/develop --no-edit'"
        )

    paths = _git_changed_paths(repo_root, base_ref)
    profile = resolve_bot_scoped_profile(paths)
    if profile is None:
        raise RuntimeError(
            "BOT_SCOPED_ADMIT_REJECTED: diff is not strictly single-bot; "
            "run full '.\\ops.ps1 admit'"
        )
    if expected_profile is not None and profile != expected_profile:
        raise RuntimeError(
            f"BOT_SCOPED_ADMIT_REJECTED: expected profile '{expected_profile}', "
            f"but diff resolved to '{profile}'"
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
    if profile == "bot2":
        bot2_tests = tuple(
            str(p)
            for p in sorted(
                (repo_root / "tests" / "experiments").glob("test_bot2_*.py")
            )
        )
        if not bot2_tests:
            raise RuntimeError("BOT_SCOPED_ADMIT_REJECTED: no Bot 2 tests found")
        steps.append(
            ("pytest_bot2", (sys.executable, "-m", "pytest", "-q", *bot2_tests))
        )
    else:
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

    for name, cmd in steps:
        res = subprocess.run(cmd, cwd=repo_root, env=env, check=False)
        if res.returncode != 0:
            print(f"BOT_SCOPED_ADMIT=FAIL STEP={name} PROFILE={profile}")
            return False

    head = subprocess.check_output(
        ("git", "rev-parse", "HEAD"), cwd=repo_root, text=True
    ).strip()
    print(f"BOT_SCOPED_ADMIT=PASS PROFILE={profile} HEAD={head} FILES={len(paths)}")
    return True


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Fast fail-closed single-bot (Bot 1 / Bot 2) admission gate."
    )
    parser.add_argument("--base", default="origin/develop", help="Base Git ref.")
    parser.add_argument(
        "--expect-profile",
        choices=("bot1", "bot2"),
        default=None,
        help="Require the diff to match a specific single-bot profile.",
    )
    parser.add_argument(
        "--allow-dirty",
        action="store_true",
        default=False,
        help="Skip clean-tree check (CI checkouts).",
    )
    args = parser.parse_args(argv)
    try:
        passed = run_bot_scoped_admission(
            repo_root=Path.cwd(),
            base_ref=args.base,
            expected_profile=args.expect_profile,
            require_clean_tree=not args.allow_dirty,
        )
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
