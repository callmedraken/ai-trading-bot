from datetime import UTC, datetime, time
from decimal import Context, Decimal, localcontext
from uuid import UUID
from zoneinfo import ZoneInfo

import pytest

from trading_bot.domain import Bar, Symbol
from trading_bot.execution import OrderEngine
from trading_bot.ledger import PaperLedger
from trading_bot.portfolio import MetadataEntry
from trading_bot.portfolio_manager.historical_research import (
    HistoricalBarsDataset,
    HistoricalPriceBasis,
    SymbolBars,
    expected_session_dates,
)
from trading_bot.portfolio_manager.historical_signal_binding import (
    REBALANCE_STRIDE_SESSIONS,
    SESSION_CLOSE_LOCAL_TIME,
    SIGNAL_POLICY,
    TARGET_POLICY,
    WARMUP_SESSIONS,
    HistoricalSignalBindingError,
    SignalTrace,
    SyntheticSignal,
    bind_historical_signal_replay,
    build_long_only_target,
)
from trading_bot.runtime import PaperPortfolioRuntime
from trading_bot.simulation import (
    PaperPortfolioSimulationRequest,
    PaperPortfolioSimulator,
)

_NEW_YORK = ZoneInfo("America/New_York")


def _bar(symbol: str, session, close: int) -> Bar:
    timestamp = datetime.combine(session, time.min, tzinfo=_NEW_YORK).astimezone(UTC)
    return Bar(
        Symbol(symbol),
        timestamp,
        Decimal(close - 1),
        Decimal(close + 1),
        Decimal(close - 2),
        Decimal(close),
        1000,
    )


def _dataset(basis: HistoricalPriceBasis, offset: int) -> HistoricalBarsDataset:
    series = []
    sessions = expected_session_dates()
    for symbol_ordinal, symbol in enumerate(
        ("SPY", "QQQ", "IWM", "EFA", "EEM", "TLT", "GLD", "PDBC")
    ):
        bars = tuple(
            _bar(symbol, session, offset + symbol_ordinal + ordinal)
            for ordinal, session in enumerate(sessions)
        )
        series.append(SymbolBars(Symbol(symbol), basis, bars))
    return HistoricalBarsDataset(basis, tuple(series))


def test_binding_freezes_g1_long_only_targets_and_next_raw_close_frames() -> None:
    adjusted = _dataset(HistoricalPriceBasis.SIGNAL_ADJUSTED_ALL, 500)
    raw = _dataset(HistoricalPriceBasis.EXECUTION_RAW, 700)
    replay = bind_historical_signal_replay(adjusted, raw)

    first = replay.frames[0]
    sessions = expected_session_dates()
    assert replay.request.request_id == UUID(str(replay.request.request_id))
    assert len(replay.frames) == len(range(WARMUP_SESSIONS, 2012 - 1, 2))
    assert first.trace.session.astimezone(_NEW_YORK).date() == sessions[WARMUP_SESSIONS]
    assert first.trace.session.astimezone(_NEW_YORK).time() == SESSION_CLOSE_LOCAL_TIME
    assert first.execution_session == sessions[WARMUP_SESSIONS + 1]
    assert first.frame.as_of == first.trace.session
    assert first.frame.filled_at.astimezone(_NEW_YORK).date() == first.execution_session
    assert first.frame.filled_at.astimezone(_NEW_YORK).time() == time(16)
    assert (
        first.frame.prices[0].risk_price
        == raw.series[0].bars[WARMUP_SESSIONS].close
    )
    assert (
        first.frame.prices[0].risk_price
        != adjusted.series[0].bars[WARMUP_SESSIONS].close
    )
    assert (
        first.frame.prices[0].fill_reference_price
        == raw.series[0].bars[WARMUP_SESSIONS + 1].close
    )
    assert first.target.source_name == TARGET_POLICY
    assert first.frame.portfolio_constraints is not None
    assert first.frame.portfolio_constraints.long_only is True
    assert first.frame.portfolio_constraints.allow_leverage is False
    assert (
        sum((item.weight for item in first.target.allocations), Decimal("0"))
        + first.target.cash_weight
        == Decimal("1")
    )
    assert all(isinstance(signal, SyntheticSignal) for signal in first.trace.signals)
    assert replay.signal_policy == SIGNAL_POLICY
    assert replay.target_policy == TARGET_POLICY
    assert REBALANCE_STRIDE_SESSIONS == 2


def test_bound_frames_run_through_one_shared_paper_account() -> None:
    adjusted = _dataset(HistoricalPriceBasis.SIGNAL_ADJUSTED_ALL, 500)
    raw = _dataset(HistoricalPriceBasis.EXECUTION_RAW, 700)
    replay = bind_historical_signal_replay(adjusted, raw)
    request = PaperPortfolioSimulationRequest(
        UUID(int=9876),
        tuple(item.frame for item in replay.frames[:2]),
        (MetadataEntry("test", "pm-par6"),),
    )
    runtime = PaperPortfolioRuntime(OrderEngine(), PaperLedger(Decimal("1000000")))
    result = PaperPortfolioSimulator(runtime).run(request)
    first, second = result.evaluations
    assert len(result.evaluations) == 2
    assert result.request.frames[0].filled_at < result.request.frames[1].as_of
    assert result.applied_cycle_count == 2
    assert result.no_action_cycle_count == 0
    assert all(
        item.cycle_result.status.value == "APPLIED"
        for item in result.evaluations
    )
    assert len(first.cycle_result.fill_result.fills) > 0
    assert len(second.cycle_result.fill_result.fills) > 0
    assert first.post_ledger_state_id == second.pre_ledger_state_id
    assert first.post_engine_state_id == second.pre_engine_state_id
    assert any(item.quantity > Decimal("0") for item in second.derived_state.positions)
    for evaluation in result.evaluations:
        state = evaluation.derived_state
        assert state.equity == state.cash + sum(
            (item.market_value for item in state.positions), Decimal("0")
        )
    assert len(runtime.ledger.fills) == len(first.cycle_result.fill_result.fills) + len(
        second.cycle_result.fill_result.fills
    )
    assert result.final_ledger_state_id == second.post_ledger_state_id


def test_target_weights_use_fixed_context_for_nonterminating_split() -> None:
    trace = SignalTrace(
        datetime(2020, 1, 2, 21, tzinfo=UTC),
        (SyntheticSignal.BUY,) * 3 + (SyntheticSignal.SELL,) * 5,
    )
    with localcontext(Context(prec=9)):
        low_precision = build_long_only_target(trace)
    with localcontext(Context(prec=50)):
        high_precision = build_long_only_target(trace)

    assert low_precision == high_precision
    assert low_precision.cash_weight >= Decimal("0")
    assert (
        sum((item.weight for item in low_precision.allocations), Decimal("0"))
        + low_precision.cash_weight
        == Decimal("1")
    )
    assert low_precision.allocations[0].weight == low_precision.allocations[1].weight
    assert low_precision.allocations[1].weight == low_precision.allocations[2].weight


@pytest.mark.parametrize(
    ("adjusted_basis", "raw_basis", "message"),
    [
        (
            HistoricalPriceBasis.EXECUTION_RAW,
            HistoricalPriceBasis.EXECUTION_RAW,
            "adjusted dataset basis",
        ),
        (
            HistoricalPriceBasis.SIGNAL_ADJUSTED_ALL,
            HistoricalPriceBasis.SIGNAL_ADJUSTED_ALL,
            "raw dataset basis",
        ),
    ],
)
def test_binding_rejects_incompatible_signal_and_raw_bases(
    adjusted_basis: HistoricalPriceBasis,
    raw_basis: HistoricalPriceBasis,
    message: str,
) -> None:
    adjusted = _dataset(adjusted_basis, 500)
    raw = _dataset(raw_basis, 700)
    with pytest.raises(HistoricalSignalBindingError, match=message):
        bind_historical_signal_replay(adjusted, raw)


def test_dataset_rejects_reordered_symbol_scope_before_binding() -> None:
    adjusted = _dataset(HistoricalPriceBasis.SIGNAL_ADJUSTED_ALL, 500)
    with pytest.raises(ValueError, match="universe/order"):
        HistoricalBarsDataset(adjusted.basis, tuple(reversed(adjusted.series)))
