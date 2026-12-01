"""Focused contracts for the PM-PAR6 fake-only comparative diagnostic."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from trading_bot.portfolio_manager import sec_authority_comparative as comparative


def _identity() -> dict[str, str]:
    return {
        "head": "a" * 40,
        "tree": "b" * 40,
        "branch": "codex/pm-par6-sec-authority",
        "porcelain": "",
    }


def test_freeze_schedule_binds_order_and_contract(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(comparative, "_identity", lambda _root: _identity())
    monkeypatch.setattr(
        comparative,
        "_validate_source_slot",
        lambda _root, _label: _identity(),
    )
    path = comparative.freeze_schedule(
        tmp_path / "baseline",
        tmp_path / "candidate",
        evidence_root=tmp_path / "evidence",
    )

    schedule = json.loads(path.read_text(encoding="utf-8"))
    assert schedule["schema"] == comparative.SCHEMA
    assert schedule["source_order"] == ["baseline", "candidate"]
    assert schedule["phase_order"] == ["cold", "warm", "fake_acquisition"]
    assert schedule["worker_count"] == comparative.WORKER_COUNT
    assert schedule["contract"] == {
        "shared_time_limit_seconds": 30,
        "socket_timeout_seconds": 10,
        "combined_target_seconds": 10,
        "max_gets": 2,
        "automatic_retry": False,
        "transport": "FAKE_ONLY",
    }
    assert len(schedule["samples"]) == 6
    assert [item["source"] for item in schedule["samples"]] == [
        "baseline",
        "baseline",
        "baseline",
        "candidate",
        "candidate",
        "candidate",
    ]


def test_frozen_source_rejects_identity_drift(monkeypatch, tmp_path: Path) -> None:
    schedule = {
        "sources": {
            "baseline": {"root": str(tmp_path), **_identity()},
        }
    }
    drifted = {**_identity(), "tree": "c" * 40}
    monkeypatch.setattr(
        comparative, "_validate_source_slot", lambda _root, _label: _identity()
    )
    monkeypatch.setattr(comparative, "_identity", lambda _root: drifted)

    with pytest.raises(
        comparative.ComparativeDiagnosticError, match="identity changed"
    ):
        comparative._assert_frozen_source(schedule, "baseline", tmp_path)


def test_combined_clock_keeps_injected_transport_separate() -> None:
    clock = comparative._CombinedClock()
    before = clock()
    clock.injected_seconds = 0.25
    assert clock() >= before + 0.25
