from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime, time
from decimal import Decimal, localcontext
from hashlib import sha256
from inspect import signature
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from trading_bot.domain import Bar, Symbol
from trading_bot.experiments import arch149_monthly_defensive_rotation as replay_source
from trading_bot.experiments import (
    arch149_monthly_defensive_rotation_evidence as exploratory,
)
from trading_bot.experiments.arch149_monthly_defensive_rotation_confirmation import (
    CONFIRMATION_END,
    CONFIRMATION_START,
    ConfirmationClassification,
    ConfirmationDataset,
    ConfirmationError,
    ConfirmationSymbolDataset,
    _classify_confirmation_stress,
    _confirmation_dataset_bytes,
    _confirmation_dataset_identity,
    _confirmation_input_pair_identity,
    evaluate_monthly_defensive_rotation_confirmation,
)
from trading_bot.experiments.filtered_trend_campaign import STARTING_CASH
from trading_bot.experiments.filtered_trend_data import (
    UNIVERSE,
    MultiAssetDataset,
    SymbolDataset,
)
from trading_bot.experiments.historical_research_sessions import (
    published_historical_session_authority,
)

NY = ZoneInfo("America/New_York")
SOURCE_HEAD = "a" * 40
SOURCE_TREE = "b" * 40


def _close(symbol_index: int, session_index: int) -> Decimal:
    return Decimal(100 + symbol_index * 5) + Decimal(
        session_index * (symbol_index + 1)
    ) / Decimal(1000)


def _bar(symbol: str, session: date, symbol_index: int, session_index: int) -> Bar:
    close = _close(symbol_index, session_index)
    timestamp = datetime.combine(session, time.min, tzinfo=NY).astimezone(UTC)
    return Bar(
        Symbol(symbol),
        timestamp,
        close,
        close + Decimal(1),
        close - Decimal(1),
        close,
        1_000,
    )


def _confirmation_input(
    rows: tuple[ConfirmationSymbolDataset, ...],
) -> ConfirmationDataset:
    identity = _confirmation_dataset_identity(rows)
    digest = sha256(_confirmation_dataset_bytes(identity, rows)).hexdigest()
    return ConfirmationDataset(rows, identity, digest)


def _input_pair() -> tuple[MultiAssetDataset, ConfirmationDataset]:
    sessions = published_historical_session_authority().sessions
    warmup_sessions = tuple(
        day for day in sessions if date(2016, 1, 1) <= day < date(2024, 1, 1)
    )
    confirmation_sessions = tuple(
        day for day in sessions if CONFIRMATION_START <= day < CONFIRMATION_END
    )
    warmup_rows = tuple(
        SymbolDataset(
            symbol,
            tuple(
                _bar(symbol, day, symbol_index, index)
                for index, day in enumerate(warmup_sessions)
            ),
        )
        for symbol_index, symbol in enumerate(UNIVERSE)
    )
    confirmation_rows = tuple(
        ConfirmationSymbolDataset(
            symbol,
            tuple(
                _bar(
                    symbol,
                    day,
                    symbol_index,
                    len(warmup_sessions) + index,
                )
                for index, day in enumerate(confirmation_sessions)
            ),
        )
        for symbol_index, symbol in enumerate(UNIVERSE)
    )
    identity = _confirmation_dataset_identity(confirmation_rows)
    digest = sha256(
        _confirmation_dataset_bytes(identity, confirmation_rows)
    ).hexdigest()
    return MultiAssetDataset(warmup_rows), ConfirmationDataset(
        confirmation_rows, identity, digest
    )


@pytest.fixture(scope="module")
def input_pair() -> tuple[MultiAssetDataset, ConfirmationDataset]:
    return _input_pair()


def _pin_synthetic_warmup(monkeypatch, warmup: MultiAssetDataset) -> str:
    body = warmup.to_json().encode("utf-8")
    digest = sha256(body).hexdigest()
    monkeypatch.setattr(exploratory, "_ACCEPTED_DATASET_IDENTITY", warmup.identity)
    monkeypatch.setattr(exploratory, "_ACCEPTED_DATASET_SHA256", digest)
    return digest


def test_confirmation_binds_two_inputs_and_keeps_old_exploratory_path(
    monkeypatch, input_pair: tuple[MultiAssetDataset, ConfirmationDataset]
) -> None:
    warmup, confirmation = input_pair
    warmup_sha = _pin_synthetic_warmup(monkeypatch, warmup)
    report = evaluate_monthly_defensive_rotation_confirmation(
        warmup,
        confirmation,
        source_head=SOURCE_HEAD,
        source_tree=SOURCE_TREE,
    )

    assert tuple(item.role for item in report.input_bindings) == (
        "A147_PRE_2024_WARMUP",
        "CONFIRMATION_2024_2025",
    )
    assert report.input_bindings[0].dataset_identity == warmup.identity
    assert report.input_bindings[0].sha256 == warmup_sha
    assert report.input_bindings[1].dataset_identity == confirmation.identity
    assert (
        report.input_bindings[1].sha256
        == sha256(confirmation.to_json().encode("utf-8")).hexdigest()
    )
    assert (
        report.input_bindings[0].dataset_identity
        != report.input_bindings[1].dataset_identity
    )
    assert report.input_bindings[0].sha256 != report.input_bindings[1].sha256
    assert report.replay_dataset_identity == _confirmation_input_pair_identity(
        report.input_bindings
    )
    altered_warmup_binding = replace(
        report.input_bindings[0],
        sha256="f" * 64,
        byte_length=report.input_bindings[0].byte_length + 1,
    )
    altered_input_bindings = (altered_warmup_binding, report.input_bindings[1])
    assert (
        _confirmation_input_pair_identity(altered_input_bindings)
        != report.replay_dataset_identity
    )
    with pytest.raises(ConfirmationError, match="BASE/STRESS replays"):
        replace(
            report,
            input_bindings=altered_input_bindings,
        )
    spy = report.passive_comparisons[0]
    changed_ending_close = spy.ending_close + Decimal(1)
    with localcontext(replay_source.DECIMAL_CONTEXT):
        changed_price_return = changed_ending_close / spy.starting_open - Decimal(1)
    altered_spy = replace(
        spy,
        ending_close=changed_ending_close,
        price_return=changed_price_return,
    )
    altered_comparison = replace(
        report,
        passive_comparisons=(altered_spy, report.passive_comparisons[1]),
    )
    assert altered_comparison.identity != report.identity
    assert (
        "authenticated"
        not in signature(evaluate_monthly_defensive_rotation_confirmation).parameters
    )
    assert all(value == 0 for _, value in report.zero_effects)

    for case in (report.base, report.stress):
        replay = case.replay
        assert replay.initial_equity == STARTING_CASH
        assert tuple(part.label for part in case.partitions) == (
            "CONFIRMATION_FULL",
            "2024",
            "2025",
        )
        assert replay.targets[0].signal_date.year == 2023
        assert replay.targets[0].signal_date.month == 12
        assert replay.targets[0].next_session == replay.daily_marks[0].session_date
        assert replay.targets[-1].signal_date.year == 2025
        assert replay.targets[-1].signal_date.month == 12
        assert replay.targets[-1].resolution.value == "END_OF_CONFIRMATION"
        assert replay.targets[-1].next_session is None
        assert all(
            CONFIRMATION_START <= mark.session_date < CONFIRMATION_END
            for mark in replay.daily_marks
        )
        assert all(
            fill.timestamp.astimezone(NY).date() < CONFIRMATION_END
            for fill in replay.fills
        )
        assert case.partitions[2].opening_equity == next(
            mark.equity
            for mark in reversed(replay.daily_marks)
            if mark.session_date.year == 2024
        )
    assert report.classification in (
        ConfirmationClassification.CONFIRMATION_REJECTED,
        ConfirmationClassification.CONFIRMATION_CANDIDATE_ONLY,
    )
    assert tuple(
        signature(replay_source.replay_monthly_defensive_rotation).parameters
    ) == (
        "dataset",
        "costs",
    )
    assert replay_source.EXPLORATION_START == date(2017, 1, 1)
    assert replay_source.EXPLORATION_END == date(2024, 1, 1)
    assert (
        replay_source.TargetResolution.END_OF_EXPLORATION.value == "END_OF_EXPLORATION"
    )
    assert (
        exploratory.EVIDENCE_SCHEMA == "arch149-monthly-defensive-rotation-evidence/v1"
    )
    assert (
        report.schema == "arch149-monthly-defensive-rotation-confirmation-evidence/v1"
    )
    with localcontext() as context:
        context.prec = 4
        low_precision = evaluate_monthly_defensive_rotation_confirmation(
            warmup,
            confirmation,
            source_head=SOURCE_HEAD,
            source_tree=SOURCE_TREE,
        )
    assert low_precision.identity == report.identity
    assert low_precision.to_json() == report.to_json()


def test_confirmation_identity_and_hash_mismatch_fail_closed(
    input_pair: tuple[MultiAssetDataset, ConfirmationDataset],
) -> None:
    _, confirmation = input_pair
    with pytest.raises(ConfirmationError, match="SHA-256"):
        replace(confirmation, sha256="0" * 64)


def test_confirmation_rejects_incomplete_or_post_2025_synthetic_sessions(
    input_pair: tuple[MultiAssetDataset, ConfirmationDataset],
) -> None:
    _, confirmation = input_pair
    first = confirmation.datasets[0]
    with pytest.raises(ConfirmationError, match="cover every"):
        _confirmation_input(
            (replace(first, bars=first.bars[:-1]), *confirmation.datasets[1:])
        )

    future = _bar(UNIVERSE[0], date(2026, 1, 2), 0, 99999)
    with pytest.raises(ConfirmationError, match="cover every|outside 2024-2025"):
        _confirmation_input(
            (replace(first, bars=first.bars + (future,)), *confirmation.datasets[1:])
        )


def test_v2_stress_classification_boundaries() -> None:
    full = SimpleNamespace(
        net_return=Decimal("0.05"),
        annual_returns=(("2024", Decimal("0.02")), ("2025", Decimal("0.04"))),
        maximum_drawdown=Decimal("0.35"),
    )
    assert (
        _classify_confirmation_stress(full)
        is ConfirmationClassification.CONFIRMATION_CANDIDATE_ONLY
    )
    assert (
        _classify_confirmation_stress(
            SimpleNamespace(
                net_return=full.net_return,
                annual_returns=full.annual_returns,
                maximum_drawdown=Decimal("0.350001"),
            )
        )
        is ConfirmationClassification.CONFIRMATION_REJECTED
    )
    assert (
        _classify_confirmation_stress(
            SimpleNamespace(
                net_return=full.net_return,
                annual_returns=(("2024", Decimal("0.02")), ("2025", Decimal("-0.02"))),
                maximum_drawdown=full.maximum_drawdown,
            )
        )
        is ConfirmationClassification.CONFIRMATION_REJECTED
    )
