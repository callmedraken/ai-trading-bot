"""Focused tests for Option B single-bot (Bot 1 / Bot 2) scoped CI routing."""

from __future__ import annotations

import json
from pathlib import Path

from scripts import checkpoint_runner as runner


def test_resolve_bot_scoped_ci_profile_strict_isolation() -> None:
    # Strictly Bot 2 changes (+ optional docs) -> 'bot2'
    assert (
        runner.resolve_bot_scoped_ci_profile(
            ("src/trading_bot/intraday_bot/desktop_app.py",)
        )
        == "bot2"
    )
    assert (
        runner.resolve_bot_scoped_ci_profile(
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
        runner.resolve_bot_scoped_ci_profile(
            (
                "src/trading_bot/portfolio_manager/operational_window.py",
                "tests/portfolio_manager/test_gui_auto_refresh.py",
                "docs/AI_TRADING_BOT_HANDOFF.md",
            )
        )
        == "bot1"
    )

    # Fail-closed cases -> None (must route to DOCS_ONLY / ACTIVE / FULL)
    assert runner.resolve_bot_scoped_ci_profile(()) is None
    assert runner.resolve_bot_scoped_ci_profile(("docs/PROJECT_STATUS.md",)) is None
    assert (
        runner.resolve_bot_scoped_ci_profile(
            (
                "src/trading_bot/intraday_bot/desktop_app.py",
                "src/trading_bot/portfolio_manager/operational_window.py",
            )
        )
        is None
    )
    assert (
        runner.resolve_bot_scoped_ci_profile(
            (
                "src/trading_bot/intraday_bot/desktop_app.py",
                "src/trading_bot/market_calendar/nyse.py",
            )
        )
        is None
    )
    assert (
        runner.resolve_bot_scoped_ci_profile(
            (
                "src/trading_bot/intraday_bot/desktop_app.py",
                "scripts/checkpoint_runner.py",
            )
        )
        is None
    )
    assert runner.resolve_bot_scoped_ci_profile(("../escape.py",)) is None


def test_current_workflow_passes_frozen_predecessor_projection() -> None:
    repo_root = Path(__file__).resolve().parents[3]
    workflow = (
        repo_root / ".github" / "workflows" / "checkpoint-source-gates.yml"
    ).read_text(encoding="utf-8")
    assert "  bot-scoped-tests:\n" in workflow
    assert runner._arch147_current_batch_workflow_is_reviewed(workflow) is True
    assert runner._batch_workflow_is_reviewed(workflow) is True


def test_resolve_hosted_source_gate_route_selects_bot_scoped_and_fails_closed(
    tmp_path: Path, monkeypatch: object
) -> None:
    monkeypatch.setenv(
        "GITHUB_REF_NAME", "feature/research-arch153-intraday-discovery-current"
    )  # type: ignore[attr-defined]
    monkeypatch.setenv("GITHUB_EVENT_NAME", "push")  # type: ignore[attr-defined]
    monkeypatch.setattr(  # type: ignore[attr-defined]
        runner,
        "_current_commit_changed_paths",
        lambda _root: ("src/trading_bot/intraday_bot/desktop_app.py",),
    )

    # Bot 2 only -> BOT_SCOPED (bot2)
    rep_bot2 = tmp_path / "bot2.json"
    rep_bot2.write_text(
        json.dumps(
            {
                "mode": "FULL",
                "changed_paths": [
                    "src/trading_bot/intraday_bot/desktop_app.py",
                    "tests/experiments/test_bot2_path_a.py",
                ],
            }
        ),
        encoding="utf-8",
    )
    assert runner.resolve_hosted_source_gate_route(tmp_path, rep_bot2) == {
        "route": "BOT_SCOPED",
        "checkpoint": "bot2-scoped",
        "profile": "bot2",
    }

    # Shared file included -> falls back to ACTIVE / FULL (not BOT_SCOPED)
    rep_shared = tmp_path / "shared.json"
    rep_shared.write_text(
        json.dumps(
            {
                "mode": "FULL",
                "changed_paths": [
                    "src/trading_bot/intraday_bot/desktop_app.py",
                    "scripts/checkpoint_runner.py",
                ],
            }
        ),
        encoding="utf-8",
    )
    decision_shared = runner.resolve_hosted_source_gate_route(tmp_path, rep_shared)
    assert decision_shared["route"] != "BOT_SCOPED"
    assert decision_shared["profile"] == "full"
