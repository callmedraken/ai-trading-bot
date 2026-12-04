from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

import pytest

from trading_bot.experiments.arch149_monthly_defensive_rotation import STRATEGY_ID
from trading_bot.portfolio_manager.models import ObservationProvenance
from trading_bot.portfolio_manager.pm_operational_strategy import (
    ConfirmationRunStatus,
    OperationalStrategyError,
    build_synthetic_a149_operational_fixture,
    evaluate_synthetic_confirmation,
    run_synthetic_cli_report,
    unavailable_confirmation_result,
)


def _display_actions(fixture) -> dict[str, str]:
    result = fixture.pipeline.compose(
        fixture.observation,
        decision_at=fixture.session_close,
    )
    return {
        item.symbol: item.action
        for item in result.pipeline_evaluation.presentation.decisions
    }


def test_synthetic_fixture_target_is_from_frozen_replay_and_lineage_is_typed() -> None:
    fixture = build_synthetic_a149_operational_fixture()
    result = fixture.pipeline.compose(
        fixture.observation,
        decision_at=fixture.session_close,
    )
    lineage = result.pipeline_evaluation.audit_payload["research_lineage"]

    assert fixture.signal_batch.target_for(fixture.target.signal_date) == fixture.target
    assert fixture.target.target == "SPY"
    assert fixture.target.next_session == fixture.session_date
    assert fixture.session_date.isoformat() == "2023-12-01"
    assert fixture.pipeline.target_quantity == fixture.target_quantity
    assert result.decision_batch.strategy_id == STRATEGY_ID
    assert len(result.decision_batch.recommendations) == 8
    assert lineage["status"] == "SYNTHETIC_CANDIDATE_ONLY"
    assert lineage["source_replay_id"] == fixture.signal_batch.source_replay_id
    assert lineage["target_identity"] == fixture.target.identity
    assert lineage["snapshot_admission_status"] == "ADMITTED_SYNTHETIC_FIXTURE"
    assert lineage["evidence_status"] == "UNADMITTED"
    assert lineage["order_authority"] is False
    assert lineage["confirmation_report_id"] is None
    assert lineage["production_status"] == "UNAVAILABLE_EXACT_APPROVED_PACKET_REQUIRED"
    assert result.order_plan.dispatch_authorized is False


def test_frozen_target_maps_account_holdings_to_pm_directives() -> None:
    base = build_synthetic_a149_operational_fixture()
    target_quantity = base.target_quantity

    buy = build_synthetic_a149_operational_fixture(target_symbol="SPY")
    hold = build_synthetic_a149_operational_fixture(
        target_symbol="SPY",
        held_positions=(("SPY", target_quantity),),
    )
    rebalance = build_synthetic_a149_operational_fixture(
        target_symbol="SPY",
        held_positions=(("SPY", target_quantity - Decimal(1)),),
    )
    switch = build_synthetic_a149_operational_fixture(
        target_symbol="SPY",
        held_positions=(("QQQ", Decimal(10)),),
    )
    to_cash = build_synthetic_a149_operational_fixture(
        target_symbol=None,
        held_positions=(("SPY", Decimal(10)),),
    )

    assert _display_actions(buy)["SPY"] == "BUY"
    assert _display_actions(hold)["SPY"] == "HOLD"
    assert _display_actions(rebalance)["SPY"] == "REBALANCE"
    assert _display_actions(switch)["SPY"] == "BUY"
    assert _display_actions(switch)["QQQ"] == "SELL"
    assert _display_actions(to_cash)["SPY"] == "CASH"
    assert all(action == "CASH" for action in _display_actions(to_cash).values())


def test_synthetic_inputs_keep_existing_five_minute_freshness_and_mark_contract() -> (
    None
):
    fixture = build_synthetic_a149_operational_fixture(
        held_positions=(("QQQ", Decimal(10)),)
    )
    later = fixture.session_close + timedelta(seconds=2)
    observation = replace(fixture.observation, observed_at=later)
    result = fixture.pipeline.compose(observation, decision_at=later)
    assert result.pipeline_evaluation.presentation.decision_at == later

    with pytest.raises(OperationalStrategyError, match="synthetic observation only"):
        fixture.pipeline.compose(
            replace(
                fixture.observation,
                provenance=ObservationProvenance.ROBINHOOD_READ_ONLY,
            ),
            decision_at=fixture.session_close,
        )
    with pytest.raises(OperationalStrategyError, match="five-minute session window"):
        fixture.pipeline.compose(
            fixture.observation,
            decision_at=fixture.session_close + timedelta(minutes=6),
        )
    with pytest.raises(OperationalStrategyError):
        altered_position = replace(
            fixture.observation.positions[0],
            current_price=fixture.observation.positions[0].current_price + Decimal(1),
        )
        fixture.pipeline.compose(
            replace(fixture.observation, positions=(altered_position,)),
            decision_at=fixture.session_close,
        )


def test_synthetic_fixture_rejects_bad_positions_or_target_symbols() -> None:
    with pytest.raises(ValueError, match="frozen A149 universe"):
        build_synthetic_a149_operational_fixture(target_symbol="AAPL")
    with pytest.raises(ValueError, match="nonnegative finite Decimal"):
        build_synthetic_a149_operational_fixture(held_positions=(("SPY", Decimal(-1)),))
    with pytest.raises(ValueError, match="cannot exceed fixture equity"):
        build_synthetic_a149_operational_fixture(
            held_positions=(("SPY", Decimal(100000)),)
        )


def test_confirmation_report_is_unavailable_without_exact_input_packet() -> None:
    result = unavailable_confirmation_result()
    assert result.status is ConfirmationRunStatus.UNAVAILABLE
    assert result.operating_approval is False
    assert result.to_json() == unavailable_confirmation_result().to_json()
    assert result.to_dict()["production_availability"] == (
        "UNAVAILABLE_EXACT_APPROVED_PACKET_REQUIRED"
    )
    assert result.to_dict()["provider_request_count"] == 0

    missing = evaluate_synthetic_confirmation(
        None,
        None,
        source_head="0" * 40,
        source_tree="0" * 40,
    )
    assert missing.status is ConfirmationRunStatus.UNAVAILABLE
    assert run_synthetic_cli_report()["report_kind"] == "READINESS"
    assert run_synthetic_cli_report()["confirmation_replay_performed"] is False


def test_confirmation_wrapper_does_not_accept_unpinned_synthetic_warmup() -> None:
    fixture = build_synthetic_a149_operational_fixture()
    result = evaluate_synthetic_confirmation(
        # The demo warmup has a different identity and cannot impersonate A147.
        __import__(
            "trading_bot.portfolio_manager.arch149_demo",
            fromlist=["synthetic_arch149_dataset"],
        ).synthetic_arch149_dataset(),
        object(),
        source_head="0" * 40,
        source_tree="0" * 40,
    )
    assert fixture.signal_batch.order_authority is False
    assert result.status is ConfirmationRunStatus.UNAVAILABLE
    assert result.evidence_report is None
    assert "input admission failed" in result.reason


def test_v2_facade_preserves_evaluator_report_on_generated_inputs(monkeypatch):
    from datetime import UTC, datetime, time
    from hashlib import sha256
    from zoneinfo import ZoneInfo

    from trading_bot.domain import Bar, Symbol
    from trading_bot.experiments import (
        arch149_monthly_defensive_rotation_confirmation as confirmation,
    )
    from trading_bot.experiments import (
        arch149_monthly_defensive_rotation_evidence as exploratory,
    )
    from trading_bot.experiments.filtered_trend_data import UNIVERSE
    from trading_bot.experiments.historical_research_sessions import (
        published_historical_session_authority,
    )
    from trading_bot.portfolio_manager.arch149_demo import synthetic_arch149_dataset

    zone = ZoneInfo("America/New_York")
    dates = tuple(
        day
        for day in published_historical_session_authority().sessions
        if confirmation.CONFIRMATION_START <= day < confirmation.CONFIRMATION_END
    )
    warmup = synthetic_arch149_dataset()
    monkeypatch.setattr(exploratory, "_ACCEPTED_DATASET_IDENTITY", warmup.identity)
    monkeypatch.setattr(
        exploratory,
        "_ACCEPTED_DATASET_SHA256",
        sha256(warmup.to_json().encode("utf-8")).hexdigest(),
    )

    def bars(symbol, ordinal):
        for index, day in enumerate(dates):
            close = Decimal(100 + ordinal) + Decimal(index * (ordinal + 1)) / 1000
            stamp = datetime.combine(day, time.min, zone).astimezone(UTC)
            yield Bar(Symbol(symbol), stamp, close, close, close, close, 1000)

    rows = tuple(
        confirmation.ConfirmationSymbolDataset(symbol, tuple(bars(symbol, ordinal)))
        for ordinal, symbol in enumerate(UNIVERSE)
    )
    identity = confirmation._confirmation_dataset_identity(rows)
    digest = sha256(
        confirmation._confirmation_dataset_bytes(identity, rows)
    ).hexdigest()
    result = evaluate_synthetic_confirmation(
        warmup,
        confirmation.ConfirmationDataset(rows, identity, digest),
        source_head="a" * 40,
        source_tree="b" * 40,
    )
    assert result.status in {
        ConfirmationRunStatus.REJECTED,
        ConfirmationRunStatus.ACCEPTED_CANDIDATE_ONLY,
    }
    assert result.evidence_report is not None
    report = result.to_dict()
    assert report["evidence_report"] == result.evidence_report.to_dict()
    assert report["descriptive_benchmarks"]["SPY_QQQ"]["input_sha256"] == digest
    assert not result.operating_approval
