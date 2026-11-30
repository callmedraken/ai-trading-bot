"""Runnable, fake-only Architecture 152 Portfolio Manager desktop app."""

# The worktree src root must be installed before importing the local package.
# ruff: noqa: E402
from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

_SOURCE_ROOT = Path(__file__).resolve().parents[2]
if str(_SOURCE_ROOT) not in sys.path:
    # Direct-file launch binds imports to this exact F: worktree, regardless of
    # the shared virtual environment's editable-install target.
    sys.path.insert(0, str(_SOURCE_ROOT))

from trading_bot.portfolio_manager.application_service import (
    PortfolioManagerApplicationService,
)
from trading_bot.portfolio_manager.campaign_simulation import (
    CampaignObservationSource,
    CampaignPipeline,
)
from trading_bot.portfolio_manager.store import PortfolioManagerStore
from trading_bot.portfolio_manager.synthetic_demo import synthetic_account_binding

PM1_STATE_ROOT = Path(r"F:\AI\portfolio-manager-state\pm1")


def build_synthetic_service(
    *, state_root: str | Path = PM1_STATE_ROOT, research_interval: float = 0.0
) -> PortfolioManagerApplicationService:
    """Build the no-provider demo service; no files open until Start."""
    binding = synthetic_account_binding()
    store = PortfolioManagerStore(state_root, binding.fingerprint)
    return PortfolioManagerApplicationService(
        account_binding=binding,
        state_root=state_root,
        observation_source=CampaignObservationSource(),
        pipeline=CampaignPipeline(
            account_binding=binding,
            reconciliation_store=store,
        ),
        research_interval=research_interval,
        state_store=store,
    )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="portfolio-manager-pm1",
        description=(
            "Synthetic, disarmed Portfolio Manager demo. Start and Stop control "
            "local workers only; order dispatch and live provider access are absent."
        ),
    )
    parser.add_argument(
        "--research-interval",
        type=float,
        default=0.0,
        help="process-local research cadence in seconds; zero means immediate",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _parser()
    arguments = parser.parse_args(argv)
    if PM1_STATE_ROOT.drive.casefold() != "f:":
        print("Portfolio Manager state must remain on F:", file=sys.stderr)
        return 2
    try:
        from PySide6.QtWidgets import QApplication

        from trading_bot.portfolio_manager.window import PortfolioManagerWindow
    except ImportError:
        print(
            "PySide6 is required for the Portfolio Manager desktop app", file=sys.stderr
        )
        return 2

    try:
        service = build_synthetic_service(research_interval=arguments.research_interval)
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 2
    application = QApplication.instance() or QApplication([])
    application.setApplicationName("AI Trading Bot Portfolio Manager")
    window = PortfolioManagerWindow(service)
    window.show()
    return application.exec()


if __name__ == "__main__":
    raise SystemExit(main())
