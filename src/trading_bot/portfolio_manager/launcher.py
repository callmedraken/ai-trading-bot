"""Standalone double-click launcher entrypoint for PortfolioManager.exe.

Starts the Portfolio Manager desktop application in its safe default
``READ_ONLY_SHADOW`` (disarmed, zero orders) mode with durable user data stored
outside disposable application files at ``F:\\AI\\PortfolioManagerData``.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from trading_bot.portfolio_manager.gui_desktop_ops import (
    SingleInstanceLock,
    SingleInstanceLockError,
)
from trading_bot.portfolio_manager.gui_preferences import (
    DEFAULT_PM_DATA_ROOT,
    GuiPreferencesError,
    load_preferences,
    resolve_data_dirs,
)


def build_launcher_argv(
    *,
    data_root: str | Path = DEFAULT_PM_DATA_ROOT,
    theme_override: str | None = None,
) -> list[str]:
    """Build safe default ``application.main`` arguments for standalone launch."""
    dirs = resolve_data_dirs(data_root)
    dirs.ensure_exists()
    prefs = load_preferences(dirs.root)
    theme = prefs.theme if theme_override is None else theme_override
    return [
        "--mode",
        "shadow",
        "--data-root",
        str(dirs.root),
        "--theme",
        theme,
    ]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="PortfolioManager",
        description=(
            "Launch the standalone Portfolio Manager desktop application "
            "(defaults to Read-Only / Shadow mode with zero live orders)."
        ),
    )
    parser.add_argument(
        "--data-root",
        type=Path,
        default=DEFAULT_PM_DATA_ROOT,
        help=f"Durable F: data root (default: {DEFAULT_PM_DATA_ROOT}).",
    )
    parser.add_argument(
        "--theme",
        choices=("light", "dark"),
        default=None,
        help="Optional theme override (defaults to persisted user preference).",
    )
    parsed = parser.parse_args(argv)
    try:
        app_argv = build_launcher_argv(
            data_root=parsed.data_root,
            theme_override=parsed.theme,
        )
    except (GuiPreferencesError, OSError) as exc:
        print(f"Portfolio Manager launch failed: {exc}", file=sys.stderr)
        return 2

    from trading_bot.portfolio_manager.application import main as application_main

    try:
        with SingleInstanceLock(parsed.data_root):
            return application_main(app_argv)
    except SingleInstanceLockError:
        print(
            "Portfolio Manager is already running for this data folder.",
            file=sys.stderr,
        )
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
