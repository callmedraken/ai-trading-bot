from __future__ import annotations

from dataclasses import fields
from datetime import UTC, date, datetime, time
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from trading_bot.domain import Bar, Symbol
from trading_bot.experiments.historical_research_sessions import (
    published_historical_session_authority,
)
from trading_bot.portfolio_manager.arch149_demo import synthetic_arch149_dataset
from trading_bot.portfolio_manager.arch149_market_inputs import (
    MarketInputBinding,
    MarketInputError,
    MarketInputPanel,
    MarketInputPurpose,
    MarketInputQualification,
    MarketInputSeries,
    bind_a147_warmup,
    bind_synthetic_confirmation,
    bind_synthetic_session_shape,
    panel_from_bars,
)
from trading_bot.portfolio_manager.historical_research import HistoricalPriceBasis

_NEW_YORK = ZoneInfo("America/New_York")
_UNIVERSE = ("SPY", "QQQ", "IWM", "EFA", "EEM", "TLT", "GLD", "PDBC")


def _sessions(start: date, end: date) -> tuple[date, ...]:
    return tuple(
        session
        for session in published_historical_session_authority().sessions
        if start <= session < end
    )


def _bar(symbol: str, session: date, ordinal: int) -> Bar:
    price = Decimal(100 + ordinal)
    timestamp = datetime.combine(session, time.min, _NEW_YORK).astimezone(UTC)
    return Bar(
        Symbol(symbol),
        timestamp,
        price,
        price + Decimal(1),
        price - Decimal(1),
        price,
        1000 + ordinal,
    )


def _panel(
    basis: HistoricalPriceBasis,
    sessions: tuple[date, ...],
    *,
    changed_first_close: Decimal | None = None,
) -> MarketInputPanel:
    rows = []
    for symbol_index, symbol in enumerate(_UNIVERSE):
        bars = []
        for ordinal, session in enumerate(sessions):
            bar = _bar(symbol, session, ordinal + symbol_index)
            if ordinal == 0 and symbol == "SPY" and changed_first_close is not None:
                bar = Bar(
                    bar.symbol,
                    bar.timestamp,
                    changed_first_close,
                    changed_first_close + Decimal(1),
                    changed_first_close - Decimal(1),
                    changed_first_close,
                    bar.volume,
                )
            bars.append(bar)
        rows.append(MarketInputSeries(Symbol(symbol), tuple(bars)))
    return MarketInputPanel(basis, tuple(rows))


def test_warmup_binds_existing_a147_type_but_stays_synthetic_only() -> None:
    dataset = synthetic_arch149_dataset()

    binding = bind_a147_warmup(dataset)

    assert binding.purpose is MarketInputPurpose.A147_WARMUP
    assert binding.warmup_dataset is dataset
    assert binding.signal_panel.identity
    assert binding.signal_sha256
    assert binding.signal_byte_length == len(binding.signal_content)
    assert binding.qualification is MarketInputQualification.SYNTHETIC_ONLY
    assert binding.real_source_eligible is False
    assert binding.custody_identity
    assert (
        next(
            item for item in fields(MarketInputBinding) if item.name == "qualification"
        ).init
        is False
    )


def test_confirmation_requires_complete_2024_2025_adjusted_panel_only() -> None:
    sessions = _sessions(date(2024, 1, 1), date(2026, 1, 1))
    signal = _panel(HistoricalPriceBasis.SIGNAL_ADJUSTED_ALL, sessions)

    binding = bind_synthetic_confirmation(signal)

    assert binding.purpose is MarketInputPurpose.A149_CONFIRMATION
    assert binding.signal_panel.sessions[0] >= date(2024, 1, 1)
    assert binding.signal_panel.sessions[-1] < date(2026, 1, 1)
    assert binding.execution_panel is None
    assert binding.execution_sha256 is None
    assert binding.qualification is MarketInputQualification.SYNTHETIC_ONLY
    assert binding.real_source_eligible is False


def test_confirmation_rejects_missing_session_and_any_2026_bar() -> None:
    complete = _sessions(date(2024, 1, 1), date(2026, 1, 1))
    missing = complete[1:]
    with pytest.raises(MarketInputError, match="complete 2024-2025"):
        bind_synthetic_confirmation(
            _panel(HistoricalPriceBasis.SIGNAL_ADJUSTED_ALL, missing)
        )

    through_2026 = _sessions(date(2024, 1, 1), date(2026, 1, 5))
    with pytest.raises(MarketInputError, match="complete 2024-2025"):
        bind_synthetic_confirmation(
            _panel(HistoricalPriceBasis.SIGNAL_ADJUSTED_ALL, through_2026)
        )


def test_confirmation_rejects_an_added_raw_execution_prerequisite() -> None:
    sessions = _sessions(date(2024, 1, 1), date(2026, 1, 1))
    signal = _panel(HistoricalPriceBasis.SIGNAL_ADJUSTED_ALL, sessions)
    raw = _panel(HistoricalPriceBasis.EXECUTION_RAW, sessions)

    with pytest.raises(MarketInputError, match="only the frozen adjusted-price"):
        MarketInputBinding(MarketInputPurpose.A149_CONFIRMATION, signal, raw)


def test_session_shape_does_not_claim_completion_or_real_eligibility() -> None:
    session = _sessions(date(2025, 1, 1), date(2025, 2, 1))[0]
    signal = _panel(HistoricalPriceBasis.SIGNAL_ADJUSTED_ALL, (session,))
    execution = _panel(HistoricalPriceBasis.EXECUTION_RAW, (session,))

    binding = bind_synthetic_session_shape(signal, execution)

    assert binding.purpose is MarketInputPurpose.SESSION_SHAPED_SYNTHETIC
    assert binding.signal_panel.sessions == (session,)
    assert binding.execution_panel is execution
    assert binding.qualification is MarketInputQualification.SYNTHETIC_ONLY
    assert binding.real_source_eligible is False


def test_market_input_identity_is_semantic_and_custody_digest_tracks_content() -> None:
    sessions = _sessions(date(2025, 1, 1), date(2025, 2, 1))[:1]
    first = _panel(HistoricalPriceBasis.SIGNAL_ADJUSTED_ALL, sessions)
    same = _panel(HistoricalPriceBasis.SIGNAL_ADJUSTED_ALL, sessions)
    changed = _panel(
        HistoricalPriceBasis.SIGNAL_ADJUSTED_ALL,
        sessions,
        changed_first_close=Decimal(999),
    )

    first_binding = bind_synthetic_session_shape(
        first,
        _panel(HistoricalPriceBasis.EXECUTION_RAW, sessions),
    )
    same_binding = bind_synthetic_session_shape(
        same,
        _panel(HistoricalPriceBasis.EXECUTION_RAW, sessions),
    )
    changed_binding = bind_synthetic_session_shape(
        changed,
        _panel(HistoricalPriceBasis.EXECUTION_RAW, sessions),
    )

    assert first.identity == same.identity
    assert first_binding.identity == same_binding.identity
    assert first_binding.custody_identity == same_binding.custody_identity
    assert first_binding.signal_sha256 != changed_binding.signal_sha256
    assert first_binding.custody_identity != changed_binding.custody_identity


def test_panels_reject_unordered_symbols_and_wrong_execution_basis() -> None:
    session = _sessions(date(2025, 1, 1), date(2025, 2, 1))[0]
    rows = tuple(
        MarketInputSeries(Symbol(symbol), (_bar(symbol, session, index),))
        for index, symbol in enumerate(_UNIVERSE)
    )
    with pytest.raises(MarketInputError, match="ordered A149 universe"):
        MarketInputPanel(HistoricalPriceBasis.SIGNAL_ADJUSTED_ALL, rows[::-1])

    one_day = _panel(HistoricalPriceBasis.SIGNAL_ADJUSTED_ALL, (session,))
    with pytest.raises(MarketInputError, match="adjustment=raw"):
        bind_synthetic_session_shape(one_day, one_day)


def test_panel_from_bars_requires_immutable_ordered_input() -> None:
    session = _sessions(date(2025, 1, 1), date(2025, 2, 1))[0]
    rows = tuple(
        (Symbol(symbol), (_bar(symbol, session, index),))
        for index, symbol in enumerate(_UNIVERSE)
    )

    with pytest.raises(MarketInputError, match="immutable tuple"):
        panel_from_bars(HistoricalPriceBasis.SIGNAL_ADJUSTED_ALL, list(rows))  # type: ignore[arg-type]

    assert panel_from_bars(HistoricalPriceBasis.SIGNAL_ADJUSTED_ALL, rows).sessions == (
        session,
    )
