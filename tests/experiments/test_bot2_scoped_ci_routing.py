"""Focused tests for Option B standalone single-bot admission and CI workflow."""

from __future__ import annotations

from pathlib import Path

from scripts import admit_bot


def test_resolve_bot_scoped_profile_strict_isolation() -> None:
    # Strictly Bot 2 changes (+ optional docs) -> 'bot2'
    assert (
        admit_bot.resolve_bot_scoped_profile(
            ("src/trading_bot/intraday_bot/desktop_app.py",)
        )
        == "bot2"
    )
    assert (
        admit_bot.resolve_bot_scoped_profile(
            (
                "src/trading_bot/intraday_bot/path_a_controller.py",
                "tests/experiments/test_bot2_path_a.py",
                "docs/PROJECT_STATUS.md",
            )
        )
        == "bot2"
    )

    # Strictly Bot 1 changes (+ optional docs) -> 'bot1'
    assert (
        admit_bot.resolve_bot_scoped_profile(
            (
                "src/trading_bot/portfolio_manager/operational_window.py",
                "tests/portfolio_manager/test_gui_auto_refresh.py",
                "docs/AI_TRADING_BOT_HANDOFF.md",
            )
        )
        == "bot1"
    )

    # Fail-closed cases -> None (must run full admission / FULL CI)
    assert admit_bot.resolve_bot_scoped_profile(()) is None
    assert admit_bot.resolve_bot_scoped_profile(("docs/PROJECT_STATUS.md",)) is None
    assert (
        admit_bot.resolve_bot_scoped_profile(
            (
                "src/trading_bot/intraday_bot/desktop_app.py",
                "src/trading_bot/portfolio_manager/operational_window.py",
            )
        )
        is None
    )
    assert (
        admit_bot.resolve_bot_scoped_profile(
            (
                "src/trading_bot/intraday_bot/desktop_app.py",
                "src/trading_bot/market_calendar/nyse.py",
            )
        )
        is None
    )
    assert (
        admit_bot.resolve_bot_scoped_profile(
            (
                "src/trading_bot/intraday_bot/desktop_app.py",
                "scripts/admit_bot.py",
            )
        )
        is None
    )
    assert admit_bot.resolve_bot_scoped_profile(("../escape.py",)) is None


def test_bot_scoped_workflow_exists_and_invokes_admit_bot() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    wf = (repo_root / ".github" / "workflows" / "bot-scoped-gates.yml").read_text(
        encoding="utf-8"
    )
    assert '"feature/bot1-*"' in wf
    assert '"feature/bot2-*"' in wf
    assert "scripts.admit_bot" in wf
