"""Pure brokerage-adoption and simulation boundaries for Portfolio Manager.

This module deliberately stops at a reviewable, account-bound preview.  It does
not construct a provider session, read credentials, dispatch a broker order, or
own durable live-runtime state.  The fake reconciliation book is useful for
testing restart/replay behaviour without making those effects available to the
application.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal, localcontext
from enum import StrEnum
from uuid import UUID, uuid5

from trading_bot.domain import Symbol
from trading_bot.domain._validation import normalize_utc
from trading_bot.portfolio import PortfolioConstraints, PortfolioState, TargetPortfolio
from trading_bot.portfolio_manager.adapters import (
    PortfolioStateAdapterError,
    to_portfolio_state,
)
from trading_bot.portfolio_manager.decision import DecisionBatch
from trading_bot.portfolio_manager.models import (
    AccountBinding,
    ObservationProvenance,
    OrderCoverage,
    PortfolioObservation,
    canonical_decimal,
    decimal_multiply,
    decimal_subtract,
    decimal_sum,
)
from trading_bot.portfolio_manager.planning import OrderPlan, PreviewSide

_ZERO = Decimal("0")
_NAMESPACE = UUID("f3f474de-4f79-5f3f-b56e-4aeb2635ae52")


class BrokerageError(ValueError):
    """Base error for a rejected account-bound simulation operation."""


class BrokerageBindingError(BrokerageError):
    """An account, snapshot, plan, or intent identity did not match."""


class BrokerageDisarmedError(BrokerageError):
    """The PM brokerage boundary is permanently preview-only in this milestone."""


class AdoptionStatus(StrEnum):
    ACCEPTED = "ACCEPTED"
    BLOCKED = "BLOCKED"


class ProposalStatus(StrEnum):
    READY = "READY"
    BLOCKED = "BLOCKED"
    APPROVED = "APPROVED"
    PARTIAL = "PARTIAL"
    UNKNOWN = "UNKNOWN"
    COMPLETE = "COMPLETE"
    REPLAY_REJECTED = "REPLAY_REJECTED"


class ReconciliationStatus(StrEnum):
    CONFIRMED = "CONFIRMED"
    PARTIAL = "PARTIAL"
    UNKNOWN = "UNKNOWN"
    REPLAY = "REPLAY"
    REPLAY_REJECTED = "REPLAY_REJECTED"


class FactCertainty(StrEnum):
    CONFIRMED = "CONFIRMED"
    PARTIAL = "PARTIAL"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True, slots=True)
class BrokeragePolicy:
    """Pure policy inputs; dispatch remains hard-disabled regardless of policy."""

    maximum_observation_age: timedelta = timedelta(minutes=5)
    constraints: PortfolioConstraints | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.maximum_observation_age, timedelta):
            raise TypeError("maximum_observation_age must be a timedelta")
        if self.maximum_observation_age <= timedelta(0):
            raise ValueError("maximum_observation_age must be positive")
        if self.constraints is not None and not isinstance(
            self.constraints, PortfolioConstraints
        ):
            raise TypeError("constraints must be PortfolioConstraints or None")

    @property
    def disarmed(self) -> bool:
        """The source-only brokerage boundary has no armed state."""

        return True

    @property
    def dispatch_authorized(self) -> bool:
        return False


def _id(kind: str, *parts: object) -> UUID:
    material = "|".join(
        ("portfolio-manager-brokerage/v1", kind, *(str(p) for p in parts))
    )
    return uuid5(_NAMESPACE, material)


def _text(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise TypeError(f"{name} must be nonblank")
    return value


def _decimal(value: object, name: str, *, positive: bool = False) -> Decimal:
    if not isinstance(value, Decimal) or not value.is_finite():
        raise TypeError(f"{name} must be a finite Decimal")
    if positive and value <= _ZERO:
        raise ValueError(f"{name} must be positive")
    if not positive and value < _ZERO:
        raise ValueError(f"{name} must be nonnegative")
    return _ZERO if value == _ZERO else value


def _fresh(observed_at: datetime, as_of: datetime, maximum_age: timedelta) -> bool:
    return not (as_of < observed_at or as_of - observed_at > maximum_age)


@dataclass(frozen=True, slots=True)
class PortfolioAdoption:
    """An exact account/snapshot adoption, optionally translated to strict state."""

    adoption_id: UUID
    account_fingerprint: str
    snapshot_id: UUID
    observed_at: datetime
    observation: PortfolioObservation
    state: PortfolioState | None
    status: AdoptionStatus
    reasons: tuple[str, ...] = ()
    preview_only: bool = True
    dispatch_authorized: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.adoption_id, UUID) or not isinstance(
            self.snapshot_id, UUID
        ):
            raise TypeError("adoption and snapshot IDs must be UUID values")
        AccountBinding(self.account_fingerprint)
        object.__setattr__(
            self, "observed_at", normalize_utc(self.observed_at, "observed_at")
        )
        if not isinstance(self.observation, PortfolioObservation):
            raise TypeError("observation must be PortfolioObservation")
        if self.observation.snapshot_id != self.snapshot_id:
            raise BrokerageBindingError("adoption snapshot identity does not match")
        if not isinstance(self.status, AdoptionStatus):
            raise TypeError("status must be AdoptionStatus")
        reasons = tuple(self.reasons)
        if any(not isinstance(item, str) or not item.strip() for item in reasons):
            raise TypeError("reasons must contain nonblank strings")
        if self.preview_only is not True or self.dispatch_authorized is not False:
            raise BrokerageDisarmedError("brokerage adoption is preview-only")
        object.__setattr__(self, "reasons", reasons)

    @property
    def usable(self) -> bool:
        return self.status is AdoptionStatus.ACCEPTED and self.state is not None

    @property
    def usable_for_order_preview(self) -> bool:
        """Permit the one complete synthetic cash-only order-planning shape."""
        observation = self.observation
        return self.usable or (
            self.reasons == ("STRICT_MODEL_REQUIRES_NONEMPTY_POSITIONS",)
            and observation.provenance is ObservationProvenance.SYNTHETIC
            and observation.coverage.order_scope is OrderCoverage.SYNTHETIC_COMPLETE
            and observation.coverage.account_bound
            and observation.coverage.portfolio_complete
            and observation.coverage.positions_complete
            and observation.coverage.quotes_complete
            and observation.coverage.pagination_complete
            and not observation.positions
            and not observation.orders
            and not observation.conditions
            and observation.account_fingerprint == self.account_fingerprint
            and observation.observed_account_fingerprint == self.account_fingerprint
            and observation.cash is not None
            and observation.cash >= _ZERO
            and observation.broker_reported_equity == observation.cash
            and observation.broker_reported_position_value == _ZERO
            and observation.buying_power is not None
            and observation.unleveraged_buying_power is not None
        )


def adopt_observation(
    observation: PortfolioObservation,
    account_binding: AccountBinding,
    *,
    as_of: datetime,
    policy: BrokeragePolicy | None = None,
) -> PortfolioAdoption:
    """Adopt one fresh, exact account observation without contacting a provider.

    The strict ``PortfolioState`` adapter is intentionally used only after the
    account and freshness checks.  Bounded order visibility, unknown holdings,
    missing valuation, and any other unresolved observation fact remain blocked
    rather than being converted into a simulated state.
    """

    if not isinstance(observation, PortfolioObservation):
        raise TypeError("observation must be PortfolioObservation")
    if not isinstance(account_binding, AccountBinding):
        raise TypeError("account_binding must be AccountBinding")
    config = policy or BrokeragePolicy()
    stamp = normalize_utc(as_of, "as_of")
    reasons: list[str] = []
    if observation.account_fingerprint != account_binding.fingerprint:
        reasons.append("ACCOUNT_BINDING_MISMATCH")
    if observation.observed_account_fingerprint != account_binding.fingerprint:
        reasons.extend(("ACCOUNT_BINDING_MISMATCH", "OBSERVED_ACCOUNT_MISMATCH"))
    if not _fresh(observation.observed_at, stamp, config.maximum_observation_age):
        reasons.append("STALE_OBSERVATION")
    if observation.buying_power is None:
        reasons.append("MISSING_BUYING_POWER")
    if observation.unleveraged_buying_power is None:
        reasons.append("MISSING_UNLEVERAGED_BUYING_POWER")
    state = None
    if not reasons:
        try:
            state = to_portfolio_state(observation)
        except PortfolioStateAdapterError as error:
            reasons.append(str(error))
    status = AdoptionStatus.ACCEPTED if state is not None else AdoptionStatus.BLOCKED
    adoption_id = _id(
        "adoption",
        account_binding.fingerprint,
        observation.snapshot_id,
        observation.observed_at.isoformat(),
    )
    return PortfolioAdoption(
        adoption_id=adoption_id,
        account_fingerprint=account_binding.fingerprint,
        snapshot_id=observation.snapshot_id,
        observed_at=observation.observed_at,
        observation=observation,
        state=state,
        status=status,
        reasons=tuple(dict.fromkeys(reasons)),
    )


@dataclass(frozen=True, slots=True)
class ProposalTrade:
    """One deterministic simulated quantity change from a target or PM preview."""

    symbol: Symbol
    side: PreviewSide
    current_quantity: Decimal
    target_quantity: Decimal
    quantity: Decimal
    reference_price: Decimal
    source_id: UUID

    def __post_init__(self) -> None:
        if not isinstance(self.symbol, Symbol) or not isinstance(
            self.side, PreviewSide
        ):
            raise TypeError("symbol and side have invalid types")
        for name in (
            "current_quantity",
            "target_quantity",
            "quantity",
            "reference_price",
        ):
            _decimal(getattr(self, name), name, positive=name == "reference_price")
        if self.quantity <= _ZERO:
            raise ValueError("proposal trade quantity must be positive")
        if (
            self.side is PreviewSide.SELL
            and not self.target_quantity < self.current_quantity
        ):
            raise ValueError("sell target must reduce current quantity")
        if (
            self.side is PreviewSide.BUY
            and not self.target_quantity > self.current_quantity
        ):
            raise ValueError("buy target must increase current quantity")
        if not isinstance(self.source_id, UUID):
            raise TypeError("source_id must be UUID")


@dataclass(frozen=True, slots=True)
class BrokerageProposal:
    """Account-bound preview intent; it has no method that can dispatch it."""

    proposal_id: UUID
    intent_id: UUID
    account_fingerprint: str
    adoption_id: UUID
    snapshot_id: UUID
    target_id: UUID | None
    decision_batch_id: UUID | None
    order_plan_id: UUID | None
    trades: tuple[ProposalTrade, ...]
    status: ProposalStatus
    reasons: tuple[str, ...] = ()
    preview_only: bool = True
    dispatch_authorized: bool = False
    manual_approval_required: bool = True

    def __post_init__(self) -> None:
        for name in ("proposal_id", "intent_id", "adoption_id", "snapshot_id"):
            if not isinstance(getattr(self, name), UUID):
                raise TypeError(f"{name} must be UUID")
        if self.target_id is not None and not isinstance(self.target_id, UUID):
            raise TypeError("target_id must be UUID or None")
        if self.decision_batch_id is not None and not isinstance(
            self.decision_batch_id, UUID
        ):
            raise TypeError("decision_batch_id must be UUID or None")
        if self.order_plan_id is not None and not isinstance(self.order_plan_id, UUID):
            raise TypeError("order_plan_id must be UUID or None")
        AccountBinding(self.account_fingerprint)
        if not isinstance(self.status, ProposalStatus):
            raise TypeError("status must be ProposalStatus")
        if self.intent_id != _id("intent", self.proposal_id):
            raise BrokerageBindingError("proposal intent identity is not exact")
        trades = tuple(self.trades)
        if any(not isinstance(item, ProposalTrade) for item in trades):
            raise TypeError("trades must contain ProposalTrade values")
        if len({(item.symbol, item.side) for item in trades}) != len(trades):
            raise ValueError("proposal trade symbols/sides must be unique")
        if len({item.source_id for item in trades}) != len(trades):
            raise ValueError("proposal source IDs must be unique")
        reasons = tuple(self.reasons)
        if any(not isinstance(item, str) or not item.strip() for item in reasons):
            raise TypeError("reasons must contain nonblank strings")
        if self.preview_only is not True or self.dispatch_authorized is not False:
            raise BrokerageDisarmedError("brokerage proposals are preview-only")
        if not isinstance(self.manual_approval_required, bool):
            raise TypeError("manual_approval_required must be bool")
        object.__setattr__(self, "trades", trades)
        object.__setattr__(self, "reasons", reasons)

    @property
    def ready_for_manual_approval(self) -> bool:
        return self.status is ProposalStatus.READY and bool(self.trades)

    @property
    def preview_id(self) -> UUID:
        """Stable name for the exact preview identity shown to an operator."""

        return self.proposal_id

    @property
    def preview_digest(self) -> str:
        parts = [
            str(self.proposal_id),
            str(self.intent_id),
            self.account_fingerprint,
            str(self.snapshot_id),
            str(self.target_id),
            str(self.decision_batch_id),
            str(self.order_plan_id),
            self.status.value,
        ]
        for trade in self.trades:
            parts.extend(
                (
                    str(trade.symbol),
                    trade.side.value,
                    canonical_decimal(trade.current_quantity),
                    canonical_decimal(trade.target_quantity),
                    canonical_decimal(trade.quantity),
                    canonical_decimal(trade.reference_price),
                    str(trade.source_id),
                )
            )
        return _id("preview-digest", *parts).hex


def _blocked_proposal(
    adoption: PortfolioAdoption,
    *,
    target_id: UUID | None,
    decision_batch_id: UUID | None,
    order_plan_id: UUID | None,
    reasons: Iterable[str],
) -> BrokerageProposal:
    normalized = tuple(dict.fromkeys(reasons))
    proposal_id = _id(
        "proposal",
        adoption.account_fingerprint,
        adoption.snapshot_id,
        target_id,
        decision_batch_id,
        order_plan_id,
        *normalized,
    )
    return BrokerageProposal(
        proposal_id=proposal_id,
        intent_id=_id("intent", proposal_id),
        account_fingerprint=adoption.account_fingerprint,
        adoption_id=adoption.adoption_id,
        snapshot_id=adoption.snapshot_id,
        target_id=target_id,
        decision_batch_id=decision_batch_id,
        order_plan_id=order_plan_id,
        trades=(),
        status=ProposalStatus.BLOCKED,
        reasons=normalized,
    )


def _target_trades(
    adoption: PortfolioAdoption, target: TargetPortfolio
) -> tuple[ProposalTrade, ...]:
    state = adoption.state
    if state is None:
        return ()
    trades: list[ProposalTrade] = []
    with localcontext() as context:
        context.prec = 100
        for allocation, position in zip(
            target.allocations, state.positions, strict=True
        ):
            target_value = decimal_multiply(allocation.weight, state.equity)
            target_quantity = target_value / position.current_price
            delta = decimal_subtract(target_quantity, position.quantity)
            if delta == _ZERO:
                continue
            side = PreviewSide.BUY if delta > _ZERO else PreviewSide.SELL
            trades.append(
                ProposalTrade(
                    symbol=allocation.symbol,
                    side=side,
                    current_quantity=position.quantity,
                    target_quantity=target_quantity,
                    quantity=delta if delta > _ZERO else -delta,
                    reference_price=position.current_price,
                    source_id=_id(
                        "target-leg", target.target_id, allocation.symbol, side.value
                    ),
                )
            )
    return tuple(trades)


def propose_target(
    adoption: PortfolioAdoption,
    target: TargetPortfolio,
    *,
    policy: BrokeragePolicy | None = None,
    as_of: datetime | None = None,
) -> BrokerageProposal:
    """Bind a canonical target to an adopted account as a disarmed preview."""

    if not isinstance(adoption, PortfolioAdoption):
        raise TypeError("adoption must be PortfolioAdoption")
    if not isinstance(target, TargetPortfolio):
        raise TypeError("target must be TargetPortfolio")
    config = policy or BrokeragePolicy()
    if as_of is not None and not _fresh(
        adoption.observed_at,
        normalize_utc(as_of, "as_of"),
        config.maximum_observation_age,
    ):
        return _blocked_proposal(
            adoption,
            target_id=target.target_id,
            decision_batch_id=None,
            order_plan_id=None,
            reasons=("STALE_PREVIEW",),
        )
    if not adoption.usable:
        return _blocked_proposal(
            adoption,
            target_id=target.target_id,
            decision_batch_id=None,
            order_plan_id=None,
            reasons=("ADOPTION_BLOCKED", *adoption.reasons),
        )
    state = adoption.state
    if state is None:  # narrow type guard for static checkers
        raise BrokerageBindingError("usable adoption has no strict state")
    reasons: list[str] = []
    if target.as_of != adoption.observed_at:
        reasons.append("TARGET_TIMESTAMP_MISMATCH")
    if target.symbols != state.symbols:
        reasons.append("TARGET_UNIVERSE_MISMATCH")
    if config.constraints is not None:
        try:
            config.constraints.validate_target(state, target)
        except Exception:
            reasons.append("TARGET_CONSTRAINTS_REJECTED")
    if reasons:
        return _blocked_proposal(
            adoption,
            target_id=target.target_id,
            decision_batch_id=None,
            order_plan_id=None,
            reasons=reasons,
        )
    trades = _target_trades(adoption, target)
    proposal_id = _id(
        "proposal",
        adoption.account_fingerprint,
        adoption.snapshot_id,
        target.target_id,
        *(str(item.source_id) for item in trades),
    )
    return BrokerageProposal(
        proposal_id=proposal_id,
        intent_id=_id("intent", proposal_id),
        account_fingerprint=adoption.account_fingerprint,
        adoption_id=adoption.adoption_id,
        snapshot_id=adoption.snapshot_id,
        target_id=target.target_id,
        decision_batch_id=None,
        order_plan_id=None,
        trades=trades,
        status=ProposalStatus.READY,
        reasons=(),
    )


def bind_order_plan(
    adoption: PortfolioAdoption,
    decision_batch: DecisionBatch,
    plan: OrderPlan,
    *,
    as_of: datetime | None = None,
    maximum_observation_age: timedelta = timedelta(minutes=5),
) -> BrokerageProposal:
    """Bind the PM1 DecisionBatch and preview OrderPlan to one adoption."""

    if not isinstance(adoption, PortfolioAdoption):
        raise TypeError("adoption must be PortfolioAdoption")
    if not isinstance(decision_batch, DecisionBatch):
        raise TypeError("decision_batch must be DecisionBatch")
    if not isinstance(plan, OrderPlan):
        raise TypeError("plan must be OrderPlan")
    if not isinstance(
        maximum_observation_age, timedelta
    ) or maximum_observation_age <= timedelta(0):
        raise ValueError("maximum_observation_age must be a positive timedelta")
    reasons: list[str] = []
    if not adoption.usable_for_order_preview:
        reasons.extend(("ADOPTION_BLOCKED", *adoption.reasons))
    if decision_batch.account_fingerprint != adoption.account_fingerprint:
        reasons.append("DECISION_ACCOUNT_MISMATCH")
    if decision_batch.portfolio_snapshot_id != adoption.snapshot_id:
        reasons.append("DECISION_SNAPSHOT_MISMATCH")
    if plan.account_fingerprint != adoption.account_fingerprint:
        reasons.append("PLAN_ACCOUNT_MISMATCH")
    if plan.portfolio_snapshot_id != adoption.snapshot_id:
        reasons.append("PLAN_SNAPSHOT_MISMATCH")
    if plan.decision_batch_id != decision_batch.decision_batch_id:
        reasons.append("PLAN_DECISION_MISMATCH")
    if not plan.preview_only or plan.dispatch_authorized:
        reasons.append("PLAN_NOT_DISARMED")
    if plan.blocked:
        reasons.append("PLAN_HAS_BLOCKED_RECOMMENDATIONS")
    freshness_time = (
        normalize_utc(as_of, "as_of")
        if as_of is not None
        else decision_batch.decision_at
    )
    if not _fresh(adoption.observed_at, freshness_time, maximum_observation_age):
        reasons.append("STALE_PREVIEW")
    if reasons:
        return _blocked_proposal(
            adoption,
            target_id=None,
            decision_batch_id=decision_batch.decision_batch_id,
            order_plan_id=plan.plan_id,
            reasons=reasons,
        )
    trades = tuple(
        ProposalTrade(
            symbol=leg.symbol,
            side=leg.side,
            current_quantity=(_ZERO if leg.side is PreviewSide.BUY else leg.quantity),
            target_quantity=leg.quantity if leg.side is PreviewSide.BUY else _ZERO,
            quantity=leg.quantity,
            reference_price=leg.reference_price,
            source_id=leg.leg_id,
        )
        for leg in plan.legs
    )
    proposal_id = _id(
        "proposal",
        adoption.account_fingerprint,
        adoption.snapshot_id,
        decision_batch.decision_batch_id,
        plan.plan_id,
        *(str(item.source_id) for item in trades),
    )
    return BrokerageProposal(
        proposal_id=proposal_id,
        intent_id=_id("intent", proposal_id),
        account_fingerprint=adoption.account_fingerprint,
        adoption_id=adoption.adoption_id,
        snapshot_id=adoption.snapshot_id,
        target_id=None,
        decision_batch_id=decision_batch.decision_batch_id,
        order_plan_id=plan.plan_id,
        trades=trades,
        status=ProposalStatus.READY,
        reasons=(),
    )


@dataclass(frozen=True, slots=True)
class ManualApproval:
    """A user approval receipt bound to the full immutable preview intent."""

    approval_id: UUID
    intent_id: UUID
    proposal_id: UUID
    account_fingerprint: str
    snapshot_id: UUID
    preview_digest: str
    approved_at: datetime
    dispatch_authorized: bool = False

    def __post_init__(self) -> None:
        for name in ("approval_id", "intent_id", "proposal_id", "snapshot_id"):
            if not isinstance(getattr(self, name), UUID):
                raise TypeError(f"{name} must be UUID")
        AccountBinding(self.account_fingerprint)
        _text(self.preview_digest, "preview_digest")
        object.__setattr__(
            self, "approved_at", normalize_utc(self.approved_at, "approved_at")
        )
        if self.dispatch_authorized is not False:
            raise BrokerageDisarmedError("manual approval cannot authorize dispatch")


def approve_preview(
    proposal: BrokerageProposal,
    *,
    intent_id: UUID,
    approved_at: datetime,
) -> ManualApproval:
    """Record approval only when the caller names the exact current intent."""

    if not isinstance(proposal, BrokerageProposal):
        raise TypeError("proposal must be BrokerageProposal")
    if not isinstance(intent_id, UUID) or intent_id != proposal.intent_id:
        raise BrokerageBindingError("manual approval intent does not match preview")
    if not proposal.ready_for_manual_approval:
        raise BrokerageError("only a ready nonempty preview can be approved")
    stamp = normalize_utc(approved_at, "approved_at")
    approval_id = _id("approval", proposal.intent_id, proposal.preview_digest)
    return ManualApproval(
        approval_id=approval_id,
        intent_id=proposal.intent_id,
        proposal_id=proposal.proposal_id,
        account_fingerprint=proposal.account_fingerprint,
        snapshot_id=proposal.snapshot_id,
        preview_digest=proposal.preview_digest,
        approved_at=stamp,
    )


@dataclass(frozen=True, slots=True)
class BrokerOrderFact:
    """Sanitized fake/provider-like fact used only by the reconciliation book."""

    fact_id: UUID
    provider_order_id: str
    intent_id: UUID
    account_fingerprint: str
    symbol: Symbol
    side: PreviewSide
    requested_quantity: Decimal
    filled_quantity: Decimal
    certainty: FactCertainty
    observed_at: datetime
    terminal: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.fact_id, UUID) or not isinstance(self.intent_id, UUID):
            raise TypeError("fact and intent IDs must be UUID values")
        _text(self.provider_order_id, "provider_order_id")
        AccountBinding(self.account_fingerprint)
        if not isinstance(self.symbol, Symbol) or not isinstance(
            self.side, PreviewSide
        ):
            raise TypeError("symbol and side have invalid types")
        requested = _decimal(
            self.requested_quantity, "requested_quantity", positive=True
        )
        filled = _decimal(self.filled_quantity, "filled_quantity")
        if filled > requested:
            raise ValueError("filled_quantity cannot exceed requested_quantity")
        if not isinstance(self.certainty, FactCertainty):
            raise TypeError("certainty must be FactCertainty")
        object.__setattr__(self, "requested_quantity", requested)
        object.__setattr__(self, "filled_quantity", filled)
        object.__setattr__(
            self, "observed_at", normalize_utc(self.observed_at, "observed_at")
        )
        if not isinstance(self.terminal, bool):
            raise TypeError("terminal must be bool")
        if self.certainty is FactCertainty.UNKNOWN and self.terminal:
            raise ValueError("unknown facts cannot be terminal")


@dataclass(frozen=True, slots=True)
class ReconciliationResult:
    intent_id: UUID
    account_fingerprint: str
    status: ReconciliationStatus
    cumulative_filled_quantity: Decimal
    fact_ids: tuple[UUID, ...]
    reason: str | None = None
    recovery_required: bool = False
    protected_effects: int = 0

    def __post_init__(self) -> None:
        if not isinstance(self.intent_id, UUID):
            raise TypeError("intent_id must be UUID")
        AccountBinding(self.account_fingerprint)
        if not isinstance(self.status, ReconciliationStatus):
            raise TypeError("status must be ReconciliationStatus")
        _decimal(self.cumulative_filled_quantity, "cumulative_filled_quantity")
        fact_ids = tuple(self.fact_ids)
        if any(not isinstance(item, UUID) for item in fact_ids):
            raise TypeError("fact_ids must contain UUID values")
        if len(set(fact_ids)) != len(fact_ids):
            raise ValueError("fact_ids must be unique")
        if self.reason is not None:
            _text(self.reason, "reason")
        if not isinstance(self.recovery_required, bool):
            raise TypeError("recovery_required must be bool")
        if self.protected_effects != 0:
            raise BrokerageDisarmedError("reconciliation cannot produce effects")
        object.__setattr__(self, "fact_ids", fact_ids)


class FakeReconciliationBook:
    """In-memory, idempotent fake reconciliation with explicit recovery."""

    def __init__(self) -> None:
        self._facts: dict[tuple[UUID, Symbol, PreviewSide], list[BrokerOrderFact]] = {}
        self._by_fact: dict[UUID, BrokerOrderFact] = {}
        self._by_provider_id: dict[str, tuple[UUID, Symbol, PreviewSide]] = {}
        self._provider_by_leg: dict[tuple[UUID, Symbol, PreviewSide], str] = {}

    def recover(self) -> FakeReconciliationBook:
        """Replay immutable fixture facts into a fresh in-memory book.

        This is a test restart/replay helper, not durable crash recovery and not
        a substitute for the live-runtime state owner.
        """

        restored = FakeReconciliationBook()
        for facts in self._facts.values():
            for fact in facts:
                restored._remember(fact)
        return restored

    def apply(
        self,
        proposal: BrokerageProposal,
        fact: BrokerOrderFact,
        *,
        as_of: datetime,
        maximum_age: timedelta = timedelta(minutes=5),
        recovery: bool = False,
    ) -> ReconciliationResult:
        if not isinstance(proposal, BrokerageProposal):
            raise TypeError("proposal must be BrokerageProposal")
        if not isinstance(fact, BrokerOrderFact):
            raise TypeError("fact must be BrokerOrderFact")
        if not isinstance(maximum_age, timedelta) or maximum_age <= timedelta(0):
            raise ValueError("maximum_age must be a positive timedelta")
        stamp = normalize_utc(as_of, "as_of")
        if fact.intent_id != proposal.intent_id:
            raise BrokerageBindingError("broker fact intent does not match proposal")
        if fact.account_fingerprint != proposal.account_fingerprint:
            raise BrokerageBindingError("broker fact account does not match proposal")
        trade = next(
            (
                item
                for item in proposal.trades
                if item.symbol == fact.symbol
                and item.side is fact.side
                and item.quantity == fact.requested_quantity
            ),
            None,
        )
        if trade is None:
            raise BrokerageBindingError("broker fact does not match a preview trade")
        key = (proposal.intent_id, fact.symbol, fact.side)
        if not _fresh(fact.observed_at, stamp, maximum_age):
            return self._result(
                proposal,
                ReconciliationStatus.UNKNOWN,
                reason="STALE_RECONCILIATION_FACT",
                recovery_required=True,
            )
        prior = self._by_fact.get(fact.fact_id)
        if prior is not None:
            if prior != fact:
                return self._result(
                    proposal,
                    ReconciliationStatus.REPLAY_REJECTED,
                    reason="FACT_ID_REUSED_WITH_DIFFERENT_CONTENT",
                    recovery_required=True,
                )
            return self._result(proposal, ReconciliationStatus.REPLAY)
        owner = self._by_provider_id.get(fact.provider_order_id)
        if owner is not None and owner != key:
            return self._result(
                proposal,
                ReconciliationStatus.REPLAY_REJECTED,
                reason="PROVIDER_ORDER_ID_REUSED",
                recovery_required=True,
            )
        existing = self._facts.setdefault(key, [])
        provider_for_leg = self._provider_by_leg.get(key)
        if provider_for_leg is not None and provider_for_leg != fact.provider_order_id:
            return self._result(
                proposal,
                ReconciliationStatus.REPLAY_REJECTED,
                reason="PROVIDER_ORDER_ID_REPLACED",
                recovery_required=True,
            )
        latest = existing[-1] if existing else None
        if latest is not None and fact.observed_at < latest.observed_at:
            return self._result(
                proposal,
                ReconciliationStatus.REPLAY_REJECTED,
                reason="OBSERVATION_TIME_REGRESSED",
                recovery_required=True,
            )
        if latest is not None and latest.terminal:
            if not fact.terminal:
                return self._result(
                    proposal,
                    ReconciliationStatus.REPLAY_REJECTED,
                    reason="TERMINAL_STATE_REGRESSED",
                    recovery_required=True,
                )
            if (
                fact.requested_quantity != latest.requested_quantity
                or fact.filled_quantity != latest.filled_quantity
                or fact.certainty is not latest.certainty
            ):
                return self._result(
                    proposal,
                    ReconciliationStatus.REPLAY_REJECTED,
                    reason="TERMINAL_ECONOMICS_CONFLICT",
                    recovery_required=True,
                )
            return self._result(proposal, ReconciliationStatus.REPLAY)
        known_floor = max(
            (
                item.filled_quantity
                for item in existing
                if item.certainty is not FactCertainty.UNKNOWN
            ),
            default=_ZERO,
        )
        if (
            fact.certainty is not FactCertainty.UNKNOWN
            and fact.filled_quantity < known_floor
        ):
            return self._result(
                proposal,
                ReconciliationStatus.REPLAY_REJECTED,
                reason="FILLED_QUANTITY_REGRESSED",
                recovery_required=True,
            )
        if (
            latest is not None
            and latest.certainty is FactCertainty.UNKNOWN
            and not recovery
        ):
            return self._result(
                proposal,
                ReconciliationStatus.UNKNOWN,
                reason="PRIOR_FACT_IS_UNCERTAIN",
                recovery_required=True,
            )
        self._remember(fact)
        if fact.certainty is FactCertainty.UNKNOWN:
            status = ReconciliationStatus.UNKNOWN
            needs_recovery = True
            reason = "UNCERTAIN_BROKER_UPDATE"
        elif fact.certainty is FactCertainty.PARTIAL or not fact.terminal:
            status = ReconciliationStatus.PARTIAL
            needs_recovery = False
            reason = "PARTIAL_BROKER_UPDATE"
        else:
            status = ReconciliationStatus.CONFIRMED
            needs_recovery = False
            reason = None
        return self._result(
            proposal,
            status,
            reason=reason,
            recovery_required=needs_recovery,
        )

    def _remember(self, fact: BrokerOrderFact) -> None:
        key = (fact.intent_id, fact.symbol, fact.side)
        self._facts.setdefault(key, []).append(fact)
        self._by_fact[fact.fact_id] = fact
        self._by_provider_id[fact.provider_order_id] = key
        self._provider_by_leg[key] = fact.provider_order_id

    def _result(
        self,
        proposal: BrokerageProposal,
        status: ReconciliationStatus,
        *,
        reason: str | None = None,
        recovery_required: bool = False,
    ) -> ReconciliationResult:
        facts = tuple(
            fact
            for trade in proposal.trades
            for fact in self._facts.get(
                (proposal.intent_id, trade.symbol, trade.side), ()
            )
        )
        cumulative = decimal_sum(
            tuple(
                max(
                    (
                        item.filled_quantity
                        for item in self._facts.get(
                            (proposal.intent_id, trade.symbol, trade.side), ()
                        )
                        if item.certainty is not FactCertainty.UNKNOWN
                    ),
                    default=_ZERO,
                )
                for trade in proposal.trades
            )
        )
        leg_statuses = []
        for trade in proposal.trades:
            leg_facts = self._facts.get(
                (proposal.intent_id, trade.symbol, trade.side), ()
            )
            latest = leg_facts[-1] if leg_facts else None
            leg_statuses.append(
                "UNKNOWN"
                if latest is not None and latest.certainty is FactCertainty.UNKNOWN
                else "CONFIRMED"
                if latest is not None and latest.terminal
                else "PARTIAL"
            )
        if "UNKNOWN" in leg_statuses:
            recovery_required = True
            if status in {
                ReconciliationStatus.CONFIRMED,
                ReconciliationStatus.PARTIAL,
            }:
                status = ReconciliationStatus.UNKNOWN
                reason = reason or "UNCERTAIN_LEG_REMAINS"
            elif status is ReconciliationStatus.REPLAY:
                reason = reason or "UNCERTAIN_LEG_REMAINS"
        elif status in {ReconciliationStatus.CONFIRMED, ReconciliationStatus.PARTIAL}:
            if not all(item == "CONFIRMED" for item in leg_statuses):
                status = ReconciliationStatus.PARTIAL
                recovery_required = False
                reason = reason or "PARTIAL_LEG_SET"
        return ReconciliationResult(
            intent_id=proposal.intent_id,
            account_fingerprint=proposal.account_fingerprint,
            status=status,
            cumulative_filled_quantity=cumulative,
            fact_ids=tuple(item.fact_id for item in facts),
            reason=reason,
            recovery_required=recovery_required,
        )


class DisarmedBrokerageSimulator:
    """Explicitly rejects dispatch while exposing fake reconciliation only."""

    mode = "SIMULATION / DISARMED"
    dispatch_authorized = False

    def dispatch(self, *_args: object, **_kwargs: object) -> None:
        raise BrokerageDisarmedError("PM brokerage dispatch is hard disarmed")


__all__ = [
    "AdoptionStatus",
    "BrokerOrderFact",
    "BrokerageBindingError",
    "BrokerageDisarmedError",
    "BrokerageError",
    "BrokeragePolicy",
    "BrokerageProposal",
    "DisarmedBrokerageSimulator",
    "FactCertainty",
    "FakeReconciliationBook",
    "ManualApproval",
    "PortfolioAdoption",
    "ProposalStatus",
    "ProposalTrade",
    "ReconciliationResult",
    "ReconciliationStatus",
    "adopt_observation",
    "approve_preview",
    "bind_order_plan",
    "propose_target",
]
