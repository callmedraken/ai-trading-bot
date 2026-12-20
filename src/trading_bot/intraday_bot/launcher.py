"""Standalone double-click launcher entrypoint for ``IntradayBot.exe``.

Starts Bot 2 (Path A `E1c_All24`) in its safe default ``READ_ONLY_SHADOW``
(disarmed, zero orders) mode with strictly read-only Robinhood MCP account
equity/quote reads and durable user data stored outside disposable application
files at ``F:\\AI\\intraday_bot_data``.
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from decimal import Decimal
from pathlib import Path

from trading_bot.intraday_bot.desktop_app import main as desktop_main
from trading_bot.intraday_bot.state_store import DEFAULT_BOT2_DATA_ROOT


def build_launcher_argv(
    *,
    data_root: str | Path = DEFAULT_BOT2_DATA_ROOT,
    allocation_pct: Decimal = Decimal("50"),
    hard_cap_usd: Decimal | None = None,
    use_robinhood: bool = True,
) -> list[str]:
    """Build safe default ``desktop_app.main`` arguments for standalone launch."""
    root = Path(data_root)
    root.mkdir(parents=True, exist_ok=True)
    argv = [
        "--strategy",
        "path_a",
        "--data-root",
        str(root),
        "--allocation-pct",
        str(allocation_pct),
    ]
    if hard_cap_usd is not None:
        argv.extend(["--hard-cap-usd", str(hard_cap_usd)])
    if use_robinhood:
        argv.append("--use-robinhood")
    return argv


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="IntradayBot",
        description=(
            "Launch the standalone Bot 2 (Path A) desktop application "
            "(defaults to Read-Only Shadow mode with zero live orders)."
        ),
    )
    parser.add_argument(
        "--data-root",
        type=Path,
        default=DEFAULT_BOT2_DATA_ROOT,
        help=f"Durable F: data root (default: {DEFAULT_BOT2_DATA_ROOT}).",
    )
    parser.add_argument(
        "--allocation-pct",
        type=Decimal,
        default=Decimal("50"),
        help="Account equity allocation percentage for Bot 2 Path A (default: 50).",
    )
    parser.add_argument(
        "--hard-cap-usd",
        type=Decimal,
        default=None,
        help="Optional hard USD capital cap for Bot 2 Path A.",
    )
    parser.add_argument(
        "--offline-shadow",
        action="store_true",
        default=False,
        help="Disable read-only Robinhood MCP equity/quote reads.",
    )
    parsed = parser.parse_args(argv)
    app_argv = build_launcher_argv(
        data_root=parsed.data_root,
        allocation_pct=parsed.allocation_pct,
        hard_cap_usd=parsed.hard_cap_usd,
        use_robinhood=not parsed.offline_shadow,
    )
    return desktop_main(app_argv)


if __name__ == "__main__":
    raise SystemExit(main())
