"""Focused tests for modernized CI path routing and single-bot admission."""

from __future__ import annotations

from pathlib import Path

from scripts import admit_bot, ci_router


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

    # Fail-closed cases -> None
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
    assert admit_bot.resolve_bot_scoped_profile(("../escape.py",)) is None


def test_ci_router_matrix_and_fail_closed_defaults() -> None:
    # Docs-only skips all pytest jobs
    r_docs = ci_router.route_changed_paths(("docs/PROJECT_STATUS.md", "AGENTS.md"))
    assert (r_docs.run_bot1, r_docs.run_bot2, r_docs.run_core) == (False, False, False)
    assert r_docs.reason == "DOCS_ONLY"

    # Bot 2 only -> only test-bot2
    r_b2 = ci_router.route_changed_paths(
        ("src/trading_bot/intraday_bot/desktop_app.py", "docs/PROJECT_STATUS.md")
    )
    assert (r_b2.run_bot1, r_b2.run_bot2, r_b2.run_core) == (False, True, False)
    assert r_b2.reason == "BOT2_ONLY"

    # Bot 1 only -> only test-bot1
    r_b1 = ci_router.route_changed_paths(
        ("src/trading_bot/portfolio_manager/operational_window.py",)
    )
    assert (r_b1.run_bot1, r_b1.run_bot2, r_b1.run_core) == (True, False, False)
    assert r_b1.reason == "BOT1_ONLY"

    # Both bots only -> bot1 + bot2, skips core
    r_both = ci_router.route_changed_paths(
        (
            "src/trading_bot/intraday_bot/desktop_app.py",
            "src/trading_bot/portfolio_manager/operational_window.py",
        )
    )
    assert (r_both.run_bot1, r_both.run_bot2, r_both.run_core) == (True, True, False)
    assert r_both.reason == "BOTH_BOTS"

    # Shared core / CI / empty / malformed / run_all -> fail closed to all 3
    for paths, kwargs in (
        (("src/trading_bot/robinhood_mcp/models.py",), {}),
        ((".github/workflows/ci.yml",), {}),
        ((), {}),
        (("../bad.py",), {}),
        (("docs/PROJECT_STATUS.md",), {"run_all": True}),
    ):
        r_all = ci_router.route_changed_paths(paths, **kwargs)
        assert (r_all.run_bot1, r_all.run_bot2, r_all.run_core) == (True, True, True)


def test_modern_ci_workflow_replaces_legacy_workflows() -> None:
    repo_root = Path(__file__).resolve().parents[2]
    wf_dir = repo_root / ".github" / "workflows"
    wf = (wf_dir / "ci.yml").read_text(encoding="utf-8")
    assert "scripts.ci_router" in wf
    assert "test-bot2:" in wf
    assert "test-bot1:" in wf
    assert "test-core:" in wf
    assert "ci-summary:" in wf
    assert not (wf_dir / "checkpoint-source-gates.yml").exists()
    assert not (wf_dir / "bot-scoped-gates.yml").exists()
    assert not (wf_dir / "gui-source-gates.yml").exists()
