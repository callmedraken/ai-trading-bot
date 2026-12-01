"""Synthetic PM-PAR6 signal-to-target binding.

The binding reuses the accepted Generation-1 absolute-momentum compiler and
the existing shared :class:`PaperPortfolioSimulator`.  It creates no
candidate, recommendation, optimizer outcome, provider observation, or
production weight.  Its only allocation policy is the explicitly named
synthetic equal-weight long/flat target: active BUY symbols share one minus
cash equally, while SELL symbols receive zero weight.

Signals are computed from completed adjusted sessions.  Each frame marks the
current account with that completed session's raw close and supplies the
strictly next XNYS session's raw close as its fill reference.  The adjusted
panel is never used for account valuation or fills.  Frames advance by two
XNYS sessions so the prior next-session close has completed before the next
signal frame is submitted.  The first 252 sessions are warmup and are never
included in the returned replay frames.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from decimal import ROUND_DOWN, Context, Decimal, localcontext
from enum import StrEnum
from uuid import UUID, uuid5
from zoneinfo import ZoneInfo

from trading_bot.domain import Symbol
from trading_bot.execution import PaperFillPolicy
from trading_bot.experiments.ai_strategy_discovery import (
    AbsoluteMomentumSpec,
    MomentumGate,
)
from trading_bot.experiments.ai_strategy_discovery_generation1 import (
    generation1_signal_series,
)
from trading_bot.portfolio import (
    AllocationSource,
    MetadataEntry,
    PortfolioConstraints,
    TargetAllocation,
    TargetPortfolio,
)
from trading_bot.portfolio_manager.historical_research import (
    SESSION_COUNT,
    UNIVERSE,
    HistoricalBarsDataset,
    HistoricalPriceBasis,
    HistoricalResearchError,
    expected_session_dates,
)
from trading_bot.rebalancing import RebalanceAssumptions, RebalanceProposalPolicy
from trading_bot.risk import PortfolioRiskPolicy, RiskLimits
from trading_bot.runtime import PaperPortfolioCyclePrice
from trading_bot.simulation import (
    PaperPortfolioSimulationFrame,
    PaperPortfolioSimulationRequest,
)

SIGNAL_POLICY = "G1_ABSOLUTE_MOMENTUM_63_NONE_V1"
TARGET_POLICY = "EQUAL_ACTIVE_LONG_FLAT_V1"
WARMUP_SESSIONS = 252
REBALANCE_STRIDE_SESSIONS = 2
SESSION_CLOSE_LOCAL_TIME = time(16)
_NAMESPACE = UUID("1d14a236-9b28-5e1d-a9a0-d87d0c278b6e")
_NEW_YORK = ZoneInfo("America/New_York")
_ZERO = Decimal("0")
_ONE = Decimal("1")
SYNTHETIC_MINIMUM_CASH_WEIGHT = Decimal("0.02")


class HistoricalSignalBindingError(HistoricalResearchError):
    """Closed synthetic signal-binding contract failure."""


class SyntheticSignal(StrEnum):
    BUY = "BUY"
    SELL = "SELL"


SYNTHETIC_CONSTRAINTS = PortfolioConstraints(
    minimum_cash_weight=SYNTHETIC_MINIMUM_CASH_WEIGHT,
    maximum_cash_weight=_ONE,
    maximum_position_weight=_ONE,
    long_only=True,
    allow_leverage=False,
)
SYNTHETIC_ASSUMPTIONS = RebalanceAssumptions(
    fixed_commission=_ZERO,
    allow_fractional_quantities=True,
    quantity_increment=Decimal("0.001"),
)
SYNTHETIC_PROPOSAL_POLICY = RebalanceProposalPolicy(allow_partial_plans=True)
SYNTHETIC_RISK_LIMITS = RiskLimits(
    max_position_percent=_ONE,
    max_total_exposure_percent=_ONE,
    minimum_cash_reserve_percent=SYNTHETIC_MINIMUM_CASH_WEIGHT,
    estimated_commission=_ZERO,
)
SYNTHETIC_RISK_POLICY = PortfolioRiskPolicy()
SYNTHETIC_FILL_POLICY = PaperFillPolicy(_ZERO, _ZERO)
SYNTHETIC_POLICY_IDENTITY = (
    "constraints=cash[0.02,1],position[1],long_only=true,leverage=false|"
    "assumptions=commission[0],fractional=true,increment[0.001]|"
    "proposal=allow_partial=true|"
    "risk=position[1],exposure[1],reserve[0.02],commission[0]|"
    "fill=slippage[0],commission[0]|trading_enabled=true"
)


@dataclass(frozen=True, slots=True)
class SignalTrace:
    """One completed-session, ordered multi-symbol signal trace."""

    session: datetime
    signals: tuple[SyntheticSignal, ...]

    def __post_init__(self) -> None:
        if self.session.tzinfo is None or self.session.utcoffset() is None:
            raise HistoricalSignalBindingError("signal session must be timezone-aware")
        signals = tuple(self.signals)
        if len(signals) != len(UNIVERSE) or not all(
            isinstance(item, SyntheticSignal) for item in signals
        ):
            raise HistoricalSignalBindingError("signal trace must cover the universe")
        object.__setattr__(self, "session", self.session.astimezone(UTC))
        object.__setattr__(self, "signals", signals)


@dataclass(frozen=True, slots=True)
class BoundSignalFrame:
    """A typed target/frame pair retaining the exact signal trace."""

    trace: SignalTrace
    execution_session: date
    target: TargetPortfolio
    frame: PaperPortfolioSimulationFrame

    def __post_init__(self) -> None:
        if type(self.trace) is not SignalTrace:
            raise HistoricalSignalBindingError("trace is invalid")
        if type(self.execution_session) is not date:
            raise HistoricalSignalBindingError("execution_session is invalid")
        if not isinstance(self.target, TargetPortfolio):
            raise HistoricalSignalBindingError("target is invalid")
        if not isinstance(self.frame, PaperPortfolioSimulationFrame):
            raise HistoricalSignalBindingError("frame is invalid")
        if self.target is not self.frame.target:
            raise HistoricalSignalBindingError("frame target is not the bound target")
        if self.frame.as_of != self.trace.session:
            raise HistoricalSignalBindingError(
                "frame as_of is not the completed signal"
            )
        filled_session = self.frame.filled_at.astimezone(_NEW_YORK).date()
        if filled_session != self.execution_session:
            raise HistoricalSignalBindingError("frame fill is not the next session")


@dataclass(frozen=True, slots=True)
class HistoricalSignalReplay:
    """A deterministic synthetic request for the shared paper simulator."""

    request: PaperPortfolioSimulationRequest
    frames: tuple[BoundSignalFrame, ...]
    signal_policy: str = SIGNAL_POLICY
    target_policy: str = TARGET_POLICY
    warmup_sessions: int = WARMUP_SESSIONS
    identity: UUID = field(init=False)

    def __post_init__(self) -> None:
        if not isinstance(self.request, PaperPortfolioSimulationRequest):
            raise HistoricalSignalBindingError("request is invalid")
        frames = tuple(self.frames)
        if not frames or len(frames) != len(self.request.frames):
            raise HistoricalSignalBindingError("replay frames do not cover the request")
        if self.signal_policy != SIGNAL_POLICY or self.target_policy != TARGET_POLICY:
            raise HistoricalSignalBindingError("synthetic policy identity drifted")
        if self.warmup_sessions != WARMUP_SESSIONS:
            raise HistoricalSignalBindingError(
                "warmup policy is frozen at 252 sessions"
            )
        for item in frames:
            if (
                item.frame.portfolio_constraints != SYNTHETIC_CONSTRAINTS
                or item.frame.rebalance_assumptions != SYNTHETIC_ASSUMPTIONS
                or item.frame.proposal_policy != SYNTHETIC_PROPOSAL_POLICY
                or item.frame.risk_limits != SYNTHETIC_RISK_LIMITS
                or item.frame.risk_policy != SYNTHETIC_RISK_POLICY
                or item.frame.fill_policy != SYNTHETIC_FILL_POLICY
                or item.frame.trading_enabled is not True
            ):
                raise HistoricalSignalBindingError(
                    "synthetic replay frame controls are not frozen"
                )
        material = "|".join(
            (
                "pm-par6-synthetic-replay-v1",
                str(self.request.request_id),
                self.signal_policy,
                self.target_policy,
                str(self.warmup_sessions),
                str(REBALANCE_STRIDE_SESSIONS),
                SYNTHETIC_POLICY_IDENTITY,
                *(str(item.target.target_id) for item in frames),
            )
        )
        object.__setattr__(self, "frames", frames)
        object.__setattr__(self, "identity", uuid5(_NAMESPACE, material))


def _close_at_next_session(session: date) -> datetime:
    return datetime.combine(
        session,
        SESSION_CLOSE_LOCAL_TIME,
        tzinfo=_NEW_YORK,
    ).astimezone(UTC)


def _target_id(trace: SignalTrace) -> UUID:
    return uuid5(
        _NAMESPACE,
        "target|"
        + trace.session.isoformat()
        + "|"
        + "|".join(item.value for item in trace.signals),
    )


def build_long_only_target(trace: SignalTrace) -> TargetPortfolio:
    """Craft one explicit equal-active synthetic long/flat target."""

    active = sum(item is SyntheticSignal.BUY for item in trace.signals)
    with localcontext(Context(prec=28, rounding=ROUND_DOWN)):
        active_budget = _ONE - SYNTHETIC_MINIMUM_CASH_WEIGHT
        active_weight = (
            _ZERO if active == 0 else active_budget / Decimal(active)
        )
        cash_weight = _ONE - active_weight * Decimal(active)
        allocations = tuple(
            TargetAllocation(
                Symbol(symbol),
                active_weight if signal is SyntheticSignal.BUY else _ZERO,
            )
            for symbol, signal in zip(UNIVERSE, trace.signals, strict=True)
        )
        return TargetPortfolio(
            _target_id(trace),
            trace.session,
            allocations,
            cash_weight,
            AllocationSource.IMPORTED,
            TARGET_POLICY,
            (MetadataEntry("signal_policy", SIGNAL_POLICY),),
        )


def _validate_dataset_pair(
    adjusted: HistoricalBarsDataset,
    raw: HistoricalBarsDataset,
) -> None:
    if adjusted.basis is not HistoricalPriceBasis.SIGNAL_ADJUSTED_ALL:
        raise HistoricalSignalBindingError("adjusted dataset basis is invalid")
    if raw.basis is not HistoricalPriceBasis.EXECUTION_RAW:
        raise HistoricalSignalBindingError("raw dataset basis is invalid")
    if (
        adjusted.symbols != raw.symbols
        or tuple(item.value for item in adjusted.symbols) != UNIVERSE
    ):
        raise HistoricalSignalBindingError(
            "dataset universes are not identical and ordered"
        )
    if any(len(item.bars) != SESSION_COUNT for item in adjusted.series + raw.series):
        raise HistoricalSignalBindingError("dataset coverage is incomplete")


def bind_historical_signal_replay(
    adjusted: HistoricalBarsDataset,
    raw: HistoricalBarsDataset,
) -> HistoricalSignalReplay:
    """Build a no-lookahead replay request for the shared paper simulator."""

    _validate_dataset_pair(adjusted, raw)
    spec = AbsoluteMomentumSpec(63, MomentumGate.NONE)
    adjusted_by_symbol = adjusted.bars_by_symbol
    raw_by_symbol = raw.bars_by_symbol
    signal_series = {
        symbol: generation1_signal_series(spec, adjusted_by_symbol[symbol])
        for symbol in adjusted.symbols
    }
    sessions = expected_session_dates()
    frames: list[BoundSignalFrame] = []
    for index in range(
        WARMUP_SESSIONS,
        SESSION_COUNT - 1,
        REBALANCE_STRIDE_SESSIONS,
    ):
        current_raw_bars = tuple(
            raw_by_symbol[Symbol(symbol)][index] for symbol in UNIVERSE
        )
        next_bars = tuple(
            raw_by_symbol[Symbol(symbol)][index + 1] for symbol in UNIVERSE
        )
        trace = SignalTrace(
            _close_at_next_session(sessions[index]),
            tuple(
                SyntheticSignal(signal_series[Symbol(symbol)][index])
                for symbol in UNIVERSE
            ),
        )
        target = build_long_only_target(trace)
        prices = tuple(
            PaperPortfolioCyclePrice(
                Symbol(symbol),
                current_raw_bar.close,
                raw_bar.close,
            )
            for symbol, current_raw_bar, raw_bar in zip(
                UNIVERSE, current_raw_bars, next_bars, strict=True
            )
        )
        execution_session = sessions[index + 1]
        frame = PaperPortfolioSimulationFrame(
            trace.session,
            target,
            prices,
            SYNTHETIC_ASSUMPTIONS,
            SYNTHETIC_CONSTRAINTS,
            SYNTHETIC_PROPOSAL_POLICY,
            None,
            SYNTHETIC_RISK_LIMITS,
            SYNTHETIC_RISK_POLICY,
            SYNTHETIC_FILL_POLICY,
            True,
            trace.session + timedelta(minutes=1),
            _close_at_next_session(execution_session),
        )
        frames.append(BoundSignalFrame(trace, execution_session, target, frame))
    if not frames:
        raise HistoricalSignalBindingError("replay contains no scored sessions")
    request_id = uuid5(
        _NAMESPACE,
        "request|"
        + adjusted.identity
        + "|"
        + raw.identity
        + "|"
        + SIGNAL_POLICY
        + "|"
        + TARGET_POLICY
        + "|"
        + SYNTHETIC_POLICY_IDENTITY,
    )
    request = PaperPortfolioSimulationRequest(
        request_id,
        tuple(item.frame for item in frames),
        (
            MetadataEntry("signal_policy", SIGNAL_POLICY),
            MetadataEntry("target_policy", TARGET_POLICY),
            MetadataEntry("adjusted_dataset", adjusted.identity),
            MetadataEntry("raw_dataset", raw.identity),
        ),
    )
    return HistoricalSignalReplay(request, tuple(frames))


__all__ = [
    "BoundSignalFrame",
    "HistoricalSignalBindingError",
    "HistoricalSignalReplay",
    "REBALANCE_STRIDE_SESSIONS",
    "SESSION_CLOSE_LOCAL_TIME",
    "SIGNAL_POLICY",
    "SignalTrace",
    "SYNTHETIC_ASSUMPTIONS",
    "SYNTHETIC_CONSTRAINTS",
    "SYNTHETIC_FILL_POLICY",
    "SYNTHETIC_POLICY_IDENTITY",
    "SYNTHETIC_PROPOSAL_POLICY",
    "SYNTHETIC_RISK_LIMITS",
    "SYNTHETIC_RISK_POLICY",
    "SyntheticSignal",
    "TARGET_POLICY",
    "WARMUP_SESSIONS",
    "bind_historical_signal_replay",
    "build_long_only_target",
]
