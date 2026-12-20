"""Module entry point for ``python -m trading_bot.intraday_bot``."""

from __future__ import annotations

from trading_bot.intraday_bot.desktop_app import main

if __name__ == "__main__":
    raise SystemExit(main())
