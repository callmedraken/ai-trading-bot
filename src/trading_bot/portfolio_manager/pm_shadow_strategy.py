"""Operational A149 shadow strategy admission and disarmed preview pipeline.

Computes the frozen Architecture 149 monthly cross-asset defensive rotation
signal from an offline-admitted dual-basis operational Alpaca packet
(`adjustment=all` for the 12-1 month momentum signal, `adjustment=raw` for
valuation-session execution quotes), binds accepted Q2 confirmation evidence,
and delegates risk evaluation and preview planning to the disarmed
`shadow_preview.evaluate_shadow_recommendations` boundary.

This module has no network, credential, broker-order, or live-trading surface.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_FLOOR, Decimal, localcontext
from typing import Final
from uuid import UUID, uuid5
from zoneinfo import ZoneInfo

from trading_bot.domain import Symbol
from trading_bot.domain._validation import normalize_utc
from trading_bot.experiments.arch149_monthly_defensive_rotation import (
    CASH,
    DECIMAL_CONTEXT,
    RANK_LOOKBACK,
    SIGNAL_LOOKBACK,
    STRATEGY_ID,
)
from trading_bot.experiments.filtered_trend_campaign import ALLOCATION
from trading_bot.portfolio_manager.decision import (
    Action,
    DecisionBatch,
    InvestmentHorizon,
    MarketQuote,
    MarketResearchInput,
    MarketSignal,
    Recommendation,
    RecommendationDiagnostic,
    RecommendationDiagnosticKind,
)
from trading_bot.portfolio_manager.market_data import XNYS_REGULAR_CLOSE_LOCAL
from trading_bot.portfolio_manager.models import (
    ObservationProvenance,
    PortfolioObservation,
    canonical_decimal,
    decimal_multiply,
    decimal_negate,
    decimal_sum,
)
from trading_bot.portfolio_manager.operational_market_inputs import (
    OPERATIONAL_EXECUTION_PRICE_BASIS,
    OPERATIONAL_SIGNAL_PRICE_BASIS,
    OPERATIONAL_UNIVERSE,
    OperationalDualBasisPacket,
    OperationalMarketInputAdmission,
)
from trading_bot.portfolio_manager.risk import RiskPolicy
from trading_bot.portfolio_manager.shadow_preview import (
    ShadowPortfolioSnapshot,
    ShadowPreviewError,
    ShadowRiskPreview,
    evaluate_shadow_recommendations,
)

SHADOW_STRATEGY_VERSION: Final[str] = "PM_SHADOW_A149_OPERATIONAL_V1"
SHADOW_LINEAGE_SCHEMA: Final[str] = "arch152-pm-shadow-strategy-lineage/v1"
SHADOW_LINEAGE_STATUS: Final[str] = "SHADOW_PREVIEW_CANDIDATE_ONLY"
SHADOW_EVIDENCE_STATUS: Final[str] = "CONFIRMATION_CANDIDATE_ONLY_SHADOW_ADMITTED"
SHADOW_SOURCE_KIND: Final[str] = "PRACTICAL_ALPACA_DUAL_BASIS_SHADOW"
SHADOW_PRODUCTION_STATUS: Final[str] = "SHADOW_PREVIEW_ONLY_NO_LIVE_AUTHORITY"
CONFIRMATION_CLASSIFICATION_REQUIRED: Final[str] = "CONFIRMATION_CANDIDATE_ONLY"
SHADOW_SIZING_POLICY: Final[str] = (
    "Whole-share target is capped by the lesser of frozen A149 95% allocation "
    "and active PM RiskPolicy position weight, total exposure, notional, and "
    "unleveraged cash-reserve constraints; shadow preview only."
)

_ZERO: Final[Decimal] = Decimal("0")
_ONE: Final[Decimal] = Decimal("1")
_NEW_YORK: Final[ZoneInfo] = ZoneInfo("America/New_York")
_HEX64: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{64}$")
_NAMESPACE: Final[UUID] = UUID("1f9c2a40-6e8b-5d71-9034-8b2d5a7c3e91")
_SHADOW_HORIZON: Final[InvestmentHorizon] = InvestmentHorizon(
    "A149_MONTHLY_ROTATION_21D", 21
)


class ShadowStrategyError(ValueError):
    """Fail-closed error for A149 operational shadow strategy admission/preview."""


def _require_utc(value: object, field_name: str) -> datetime:
    if type(value) is not datetime:
        raise ShadowStrategyError(f"{field_name} must be a datetime")
    if value.tzinfo is None or value.utcoffset() is None:
        raise ShadowStrategyError(f"{field_name} must be timezone-aware UTC")
    if value.utcoffset() != timedelta(0):
        raise ShadowStrategyError(f"{field_name} must have UTC offset +00:00")
    try:
        return normalize_utc(value, field_name)
    except (TypeError, ValueError) as exc:
        raise ShadowStrategyError(str(exc)) from exc


def _frame(value: object) -> str:
    if value is None:
        return "n"
    if type(value) is bool:
        return "b1" if value else "b0"
    if type(value) is int:
        return f"i{value};"
    if type(value) is str:
        encoded = value.encode("utf-8")
        return f"s{len(encoded)}:{value}"
    if type(value) in (tuple, list):
        return f"a{len(value)}:" + "".join(_frame(item) for item in value)
    raise ShadowStrategyError(
        f"unsupported shadow identity value: {type(value).__name__}"
    )


def _shadow_uuid5(kind: str, material: object) -> str:
    return str(
        uuid5(
            _NAMESPACE,
            _frame((SHADOW_STRATEGY_VERSION, kind, material)),
        )
    )


def _session_close_utc(session_date: date) -> datetime:
    return datetime.combine(
        session_date,
        XNYS_REGULAR_CLOSE_LOCAL,
        tzinfo=_NEW_YORK,
    ).astimezone(UTC)


@dataclass(frozen=True, slots=True)
class ConfirmedCandidateReference:
    """Immutable binding to accepted offline confirmation screening evidence."""

    pair_identity: str
    classification: str
    warmup_dataset_sha256: str
    warmup_manifest_sha256: str
    confirmation_dataset_sha256: str
    confirmation_manifest_sha256: str
    live_trading_approved: bool = False

    def __post_init__(self) -> None:
        try:
            UUID(self.pair_identity)
        except (TypeError, ValueError):
            raise ShadowStrategyError("pair_identity must be a valid UUID") from None
        if self.classification != CONFIRMATION_CLASSIFICATION_REQUIRED:
            raise ShadowStrategyError(
                f"classification must be {CONFIRMATION_CLASSIFICATION_REQUIRED}"
            )
        for name in (
            "warmup_dataset_sha256",
            "warmup_manifest_sha256",
            "confirmation_dataset_sha256",
            "confirmation_manifest_sha256",
        ):
            value = getattr(self, name)
            if type(value) is not str or _HEX64.fullmatch(value) is None:
                raise ShadowStrategyError(f"{name} must be 64 lowercase hex")
        if self.live_trading_approved is not False:
            raise ShadowStrategyError(
                "confirmation candidate evidence never grants live trading approval"
            )


def q2_confirmed_a149_reference() -> ConfirmedCandidateReference:
    """Return the exact accepted Q2 confirmation candidate reference."""
    return ConfirmedCandidateReference(
        pair_identity="e415b7ad-16e1-5e13-a58c-3cef6ee0ca80",
        classification=CONFIRMATION_CLASSIFICATION_REQUIRED,
        warmup_dataset_sha256=(
            "db8fa02afde0651c59bc04da798308400c8438d62ced4d2f6b65cd1acfd1a176"
        ),
        warmup_manifest_sha256=(
            "6d3b7b5e37c0c58aec9a31fd0cc981cddee7ce6ae162a784b840ffb3b52328c2"
        ),
        confirmation_dataset_sha256=(
            "068f9d969cda4271a7732e2a02d93ebcf4698eb748e19c070e12875b7af535d6"
        ),
        confirmation_manifest_sha256=(
            "661dc836eb9f6c02704ba7bfb4123737fc3d661427a9f3a06351c196767c51cc"
        ),
        live_trading_approved=False,
    )


@dataclass(frozen=True, slots=True)
class A149ShadowSignal:
    """Deterministic A149 monthly momentum ranking and target from signal bars."""

    signal_identity: str
    strategy_id: str
    signal_date: date
    valuation_session: date
    target_symbol: str
    ranked_scores: tuple[tuple[str, Decimal], ...]
    signal_dataset_sha256: str

    def __post_init__(self) -> None:
        try:
            UUID(self.signal_identity)
        except (TypeError, ValueError):
            raise ShadowStrategyError("signal_identity must be a valid UUID") from None
        if self.strategy_id != STRATEGY_ID:
            raise ShadowStrategyError(f"strategy_id must be {STRATEGY_ID}")
        if (
            type(self.signal_date) is not date
            or type(self.valuation_session) is not date
        ):
            raise ShadowStrategyError("signal_date and valuation_session must be dates")
        if self.signal_date > self.valuation_session:
            raise ShadowStrategyError("signal_date cannot follow valuation_session")
        if self.target_symbol not in (*OPERATIONAL_UNIVERSE, CASH):
            raise ShadowStrategyError(
                "target_symbol must be in OPERATIONAL_UNIVERSE or CASH"
            )
        ranked = tuple(self.ranked_scores)
        if (
            len(ranked) != len(OPERATIONAL_UNIVERSE)
            or len({sym for sym, _ in ranked}) != len(OPERATIONAL_UNIVERSE)
            or any(
                sym not in OPERATIONAL_UNIVERSE
                or type(score) is not Decimal
                or not score.is_finite()
                for sym, score in ranked
            )
        ):
            raise ShadowStrategyError(
                "ranked_scores must contain finite scores for all 8 frozen ETFs"
            )
        expected_order = tuple(
            sorted(
                ranked,
                key=lambda item: (-item[1], OPERATIONAL_UNIVERSE.index(item[0])),
            )
        )
        if ranked != expected_order:
            raise ShadowStrategyError("ranked_scores must use A149 deterministic order")
        expected_target = ranked[0][0] if ranked[0][1] > _ZERO else CASH
        if self.target_symbol != expected_target:
            raise ShadowStrategyError("target_symbol violates A149 positive-score gate")
        if (
            type(self.signal_dataset_sha256) is not str
            or _HEX64.fullmatch(self.signal_dataset_sha256) is None
        ):
            raise ShadowStrategyError("signal_dataset_sha256 must be 64 lowercase hex")
        object.__setattr__(self, "ranked_scores", ranked)


def compute_a149_shadow_signal(
    packet: OperationalDualBasisPacket,
) -> A149ShadowSignal:
    """Compute the frozen A149 12-1 month momentum signal from signal_bars.

    Matches `experiments/arch149_monthly_defensive_rotation.py::_signals`
    identically:
    - Uses `DECIMAL_CONTEXT` inside `localcontext`
    - `prior = bars[signal_idx - RANK_LOOKBACK].close` (`RANK_LOOKBACK = 252`)
    - `recent = bars[signal_idx - SIGNAL_LOOKBACK].close` (`SIGNAL_LOOKBACK = 21`)
    - `score = recent / prior - Decimal(1)`
    - Tie-break by `OPERATIONAL_UNIVERSE.index(symbol)`
    - Positive-score gate: top symbol if `score > 0`, else `"CASH"`.
    """
    if type(packet) is not OperationalDualBasisPacket:
        raise ShadowStrategyError("packet must be an OperationalDualBasisPacket")
    sessions = packet.scope.expected_signal_sessions
    signal_date = packet.scope.signal_date
    if signal_date not in sessions:
        raise ShadowStrategyError("signal_date is absent from packet signal sessions")
    signal_idx = sessions.index(signal_date)
    if signal_idx < RANK_LOOKBACK:
        raise ShadowStrategyError(
            f"signal_date requires at least {RANK_LOOKBACK} prior completed sessions"
        )

    scores: list[tuple[str, Decimal]] = []
    with localcontext(DECIMAL_CONTEXT):
        for symbol_idx, symbol in enumerate(OPERATIONAL_UNIVERSE):
            series = packet.signal_bars[symbol_idx]
            if (
                series.symbol != symbol
                or series.price_basis != OPERATIONAL_SIGNAL_PRICE_BASIS
            ):
                raise ShadowStrategyError(
                    "signal_bars universe ordering or price basis mismatch"
                )
            bars = series.bars
            if len(bars) != len(sessions):
                raise ShadowStrategyError(f"signal_bars length mismatch for {symbol}")
            prior = bars[signal_idx - RANK_LOOKBACK].close
            recent = bars[signal_idx - SIGNAL_LOOKBACK].close
            if (
                type(prior) is not Decimal
                or not prior.is_finite()
                or prior <= _ZERO
                or type(recent) is not Decimal
                or not recent.is_finite()
                or recent <= _ZERO
            ):
                raise ShadowStrategyError(f"invalid signal close price for {symbol}")
            score = recent / prior - _ONE
            if not score.is_finite():
                raise ShadowStrategyError(f"non-finite momentum score for {symbol}")
            scores.append((symbol, score))

    ranked = tuple(
        sorted(scores, key=lambda item: (-item[1], OPERATIONAL_UNIVERSE.index(item[0])))
    )
    target_symbol = ranked[0][0] if ranked[0][1] > _ZERO else CASH
    signal_identity = _shadow_uuid5(
        "a149-shadow-signal",
        (
            STRATEGY_ID,
            packet.signal_dataset_identity,
            signal_date.isoformat(),
            packet.scope.valuation_session.isoformat(),
            target_symbol,
            tuple((sym, canonical_decimal(val)) for sym, val in ranked),
        ),
    )
    return A149ShadowSignal(
        signal_identity=signal_identity,
        strategy_id=STRATEGY_ID,
        signal_date=signal_date,
        valuation_session=packet.scope.valuation_session,
        target_symbol=target_symbol,
        ranked_scores=ranked,
        signal_dataset_sha256=packet.signal_dataset_sha256,
    )


@dataclass(frozen=True, slots=True)
class A149ShadowStrategyEligibility:
    """Explicit shadow-only eligibility binding confirmation + market admission."""

    confirmed_candidate: ConfirmedCandidateReference
    market_input_admission: OperationalMarketInputAdmission
    shadow_preview_eligible: bool = True
    live_order_eligible: bool = False

    def __post_init__(self) -> None:
        if type(self.confirmed_candidate) is not ConfirmedCandidateReference:
            raise ShadowStrategyError(
                "confirmed_candidate must be ConfirmedCandidateReference"
            )
        if type(self.market_input_admission) is not OperationalMarketInputAdmission:
            raise ShadowStrategyError(
                "market_input_admission must be OperationalMarketInputAdmission"
            )
        if self.confirmed_candidate.live_trading_approved is not False:
            raise ShadowStrategyError("confirmed_candidate cannot approve live trading")
        if (
            self.confirmed_candidate.classification
            != CONFIRMATION_CLASSIFICATION_REQUIRED
        ):
            raise ShadowStrategyError("confirmed_candidate classification invalid")
        if self.market_input_admission.shadow_market_inputs_admitted is not True:
            raise ShadowStrategyError("market inputs are not shadow-admitted")
        if self.market_input_admission.live_trading_approved is not False:
            raise ShadowStrategyError("market admission cannot approve live trading")
        if self.shadow_preview_eligible is not True:
            raise ShadowStrategyError("shadow_preview_eligible must be True")
        if self.live_order_eligible is not False:
            raise ShadowStrategyError("live_order_eligible must remain False")


@dataclass(frozen=True, slots=True)
class ShadowStrategyLineage:
    """Typed lineage record compatible with operational_composition display."""

    evidence_status: str
    strategy_id: str
    source_replay_id: str
    target_symbol: str
    signal_date: str
    effective_session: str
    market_input_binding_id: str
    market_input_session: str
    sizing_policy: str
    ranked_scores: tuple[tuple[str, str], ...]
    confirmation_report_id: str
    confirmation_classification: str
    research_snapshot_id: str
    decision_batch_id: str
    shadow_preview_id: str
    status: str = SHADOW_LINEAGE_STATUS
    source_kind: str = SHADOW_SOURCE_KIND
    order_authority: bool = False
    production_status: str = SHADOW_PRODUCTION_STATUS

    def __post_init__(self) -> None:
        for name in (
            "status",
            "evidence_status",
            "source_kind",
            "strategy_id",
            "source_replay_id",
            "target_symbol",
            "signal_date",
            "effective_session",
            "market_input_binding_id",
            "market_input_session",
            "sizing_policy",
            "confirmation_report_id",
            "confirmation_classification",
            "research_snapshot_id",
            "decision_batch_id",
            "shadow_preview_id",
            "production_status",
        ):
            value = getattr(self, name)
            if type(value) is not str or not value.strip():
                raise ShadowStrategyError(f"{name} must be nonblank text")
        if self.status != SHADOW_LINEAGE_STATUS:
            raise ShadowStrategyError(f"status must be {SHADOW_LINEAGE_STATUS}")
        if self.source_kind != SHADOW_SOURCE_KIND:
            raise ShadowStrategyError(f"source_kind must be {SHADOW_SOURCE_KIND}")
        if self.order_authority is not False:
            raise ShadowStrategyError("shadow lineage cannot grant order authority")
        if self.production_status != SHADOW_PRODUCTION_STATUS:
            raise ShadowStrategyError(
                f"production_status must be {SHADOW_PRODUCTION_STATUS}"
            )
        ranked = tuple(self.ranked_scores)
        if len(ranked) != len(OPERATIONAL_UNIVERSE) or any(
            type(item) is not tuple
            or len(item) != 2
            or type(item[0]) is not str
            or type(item[1]) is not str
            or item[0] not in OPERATIONAL_UNIVERSE
            for item in ranked
        ):
            raise ShadowStrategyError(
                "ranked_scores must contain (symbol, score_str) pairs for all 8 ETFs"
            )
        object.__setattr__(self, "ranked_scores", ranked)

    def to_dict(self) -> dict[str, object]:
        return {
            "schema": SHADOW_LINEAGE_SCHEMA,
            "status": self.status,
            "evidence_status": self.evidence_status,
            "source_kind": self.source_kind,
            "strategy_id": self.strategy_id,
            "source_replay_id": self.source_replay_id,
            "target_symbol": self.target_symbol,
            "signal_date": self.signal_date,
            "effective_session": self.effective_session,
            "market_input_binding_id": self.market_input_binding_id,
            "market_input_session": self.market_input_session,
            "sizing_policy": self.sizing_policy,
            "order_authority": False,
            "production_status": self.production_status,
            "ranked_scores": [
                {"symbol": symbol, "score": score}
                for symbol, score in self.ranked_scores
            ],
            "confirmation_report_id": self.confirmation_report_id,
            "confirmation_classification": self.confirmation_classification,
            "research_snapshot_id": self.research_snapshot_id,
            "decision_batch_id": self.decision_batch_id,
            "shadow_preview_id": self.shadow_preview_id,
        }


def _whole_share_buy_target(
    *,
    observation: PortfolioObservation,
    price: Decimal,
    policy: RiskPolicy,
) -> Decimal:
    equity = observation.locally_computed_equity
    cash = observation.cash
    bp = observation.buying_power
    unlev_bp = observation.unleveraged_buying_power
    if (
        equity is None
        or equity <= _ZERO
        or cash is None
        or cash <= _ZERO
        or bp is None
        or bp <= _ZERO
        or unlev_bp is None
        or unlev_bp <= _ZERO
    ):
        return _ZERO

    available_cash = min(cash, bp, unlev_bp)
    reserve = decimal_multiply(equity, policy.minimum_cash_reserve_weight)
    buy_budget = max(_ZERO, decimal_sum([available_cash, decimal_negate(reserve)]))
    if buy_budget <= policy.estimated_commission:
        return _ZERO

    current_exposure = decimal_sum(
        [
            item.market_value
            for item in observation.positions
            if item.market_value is not None and item.quantity > _ZERO
        ]
    )
    max_pos_weight = min(ALLOCATION, policy.maximum_position_weight)
    max_pos_value = decimal_multiply(equity, max_pos_weight)
    max_exposure_value = decimal_multiply(equity, policy.maximum_total_exposure_weight)
    exposure_headroom = max(
        _ZERO, decimal_sum([max_exposure_value, decimal_negate(current_exposure)])
    )
    net_cash_for_notional = decimal_sum(
        [buy_budget, decimal_negate(policy.estimated_commission)]
    )
    unit_cost = decimal_multiply(price, decimal_sum([_ONE, policy.slippage_rate]))

    with localcontext(DECIMAL_CONTEXT):
        qty_pos = (max_pos_value / price).to_integral_value(rounding=ROUND_FLOOR)
        qty_exp = (exposure_headroom / price).to_integral_value(rounding=ROUND_FLOOR)
        qty_cash = (net_cash_for_notional / unit_cost).to_integral_value(
            rounding=ROUND_FLOOR
        )
        candidates = [qty_pos, qty_exp, qty_cash]
        if policy.maximum_order_notional is not None:
            qty_notional = (policy.maximum_order_notional / price).to_integral_value(
                rounding=ROUND_FLOOR
            )
            candidates.append(qty_notional)
        qty = max(_ZERO, min(candidates))

    while qty > _ZERO:
        gross = decimal_multiply(qty, price)
        slippage = decimal_multiply(gross, policy.slippage_rate)
        outflow = decimal_sum([gross, slippage, policy.estimated_commission])
        if (
            outflow <= buy_budget
            and gross <= max_pos_value
            and decimal_sum([current_exposure, gross]) <= max_exposure_value
            and (
                policy.maximum_order_notional is None
                or gross <= policy.maximum_order_notional
            )
        ):
            break
        qty -= _ONE
    return qty


def build_a149_shadow_preview(
    *,
    shadow_snapshot: ShadowPortfolioSnapshot,
    packet: OperationalDualBasisPacket,
    admission: OperationalMarketInputAdmission,
    confirmed_candidate: ConfirmedCandidateReference,
    decision_at: datetime,
    policy: RiskPolicy | None = None,
) -> tuple[ShadowRiskPreview, ShadowStrategyLineage]:
    """Evaluate A149 on an admitted operational packet and shadow account snapshot."""
    if type(shadow_snapshot) is not ShadowPortfolioSnapshot:
        raise ShadowStrategyError("shadow_snapshot must be ShadowPortfolioSnapshot")
    if type(packet) is not OperationalDualBasisPacket:
        raise ShadowStrategyError("packet must be OperationalDualBasisPacket")
    if type(admission) is not OperationalMarketInputAdmission:
        raise ShadowStrategyError("admission must be OperationalMarketInputAdmission")
    if type(confirmed_candidate) is not ConfirmedCandidateReference:
        raise ShadowStrategyError(
            "confirmed_candidate must be ConfirmedCandidateReference"
        )

    active_policy = RiskPolicy() if policy is None else policy
    if type(active_policy) is not RiskPolicy:
        raise ShadowStrategyError("policy must be RiskPolicy or None")

    # Enforce explicit eligibility & exact packet/admission binding.
    _ = A149ShadowStrategyEligibility(
        confirmed_candidate=confirmed_candidate,
        market_input_admission=admission,
        shadow_preview_eligible=True,
        live_order_eligible=False,
    )
    if (
        admission.packet_identity != packet.packet_identity
        or admission.manifest_identity != packet.manifest_identity
        or admission.manifest_sha256 != packet.manifest_sha256
        or admission.signal_dataset_identity != packet.signal_dataset_identity
        or admission.signal_dataset_sha256 != packet.signal_dataset_sha256
        or admission.execution_dataset_identity != packet.execution_dataset_identity
        or admission.execution_dataset_sha256 != packet.execution_dataset_sha256
        or admission.valuation_session != packet.scope.valuation_session
        or admission.signal_date != packet.scope.signal_date
    ):
        raise ShadowStrategyError(
            "market_input_admission does not match packet identities or digests"
        )

    # Verify disarmed shadow snapshot invariants and provenance.
    if shadow_snapshot.shadow_only is not True:
        raise ShadowStrategyError("shadow_snapshot must be shadow_only=True")
    if shadow_snapshot.dispatch_authorized is not False:
        raise ShadowStrategyError("shadow_snapshot must have dispatch_authorized=False")
    observation = shadow_snapshot.observation
    if observation.provenance is not ObservationProvenance.ROBINHOOD_READ_ONLY:
        raise ShadowStrategyError(
            "shadow preview requires ROBINHOOD_READ_ONLY observation provenance"
        )
    if observation.account_fingerprint is None:
        raise ShadowStrategyError("shadow observation requires a bound account")
    if observation.locally_computed_equity is None:
        raise ShadowStrategyError("shadow observation requires locally_computed_equity")

    # Verify decision_at UTC & freshness bounds.
    stamp = _require_utc(decision_at, "decision_at")
    close_utc = _session_close_utc(packet.scope.valuation_session)
    if stamp < close_utc:
        raise ShadowStrategyError(
            "decision_at precedes valuation_session regular close"
        )
    if stamp < admission.as_of_utc:
        raise ShadowStrategyError(
            "decision_at precedes market input admission as_of_utc"
        )
    if stamp < observation.observed_at:
        raise ShadowStrategyError("decision_at precedes portfolio observation")
    if stamp - observation.observed_at > active_policy.maximum_observation_age:
        raise ShadowStrategyError(
            "portfolio observation is stale relative to decision_at"
        )

    # 1. Compute exact A149 momentum signal from adjustment=all signal_bars.
    signal = compute_a149_shadow_signal(packet)

    # 2. Extract raw execution closes from adjustment=raw execution_bars.
    raw_closes: dict[str, Decimal] = {}
    quotes: list[MarketQuote] = []
    for symbol in OPERATIONAL_UNIVERSE:
        series = next(
            (item for item in packet.execution_bars if item.symbol == symbol), None
        )
        if (
            series is None
            or series.price_basis != OPERATIONAL_EXECUTION_PRICE_BASIS
            or len(series.bars) != 1
            or series.bars[0].session_date != packet.scope.valuation_session
        ):
            raise ShadowStrategyError(
                f"missing or misaligned raw execution bar for {symbol}"
            )
        raw_close = series.bars[0].close
        if (
            type(raw_close) is not Decimal
            or not raw_close.is_finite()
            or raw_close <= _ZERO
        ):
            raise ShadowStrategyError(f"invalid raw execution close for {symbol}")
        raw_closes[symbol] = raw_close
        quotes.append(
            MarketQuote(
                symbol=Symbol(symbol),
                price=raw_close,
                observed_at=close_utc,
                source_id=f"{OPERATIONAL_EXECUTION_PRICE_BASIS}:{admission.manifest_identity}",
            )
        )

    score_by_symbol = dict(signal.ranked_scores)
    market_signals = tuple(
        MarketSignal(
            symbol=Symbol(symbol),
            score=score_by_symbol[symbol],
            rationale=(
                f"A149 12-1m momentum score as of {signal.signal_date.isoformat()} "
                f"(target={signal.target_symbol}); shadow preview only."
            ),
            evidence_available=True,
        )
        for symbol in OPERATIONAL_UNIVERSE
    )
    research = MarketResearchInput(
        portfolio_snapshot_id=observation.snapshot_id,
        observed_at=admission.as_of_utc,
        quotes=tuple(quotes),
        signals=market_signals,
        provider_id=SHADOW_SOURCE_KIND,
        provider_version=SHADOW_STRATEGY_VERSION,
        evidence_available=True,
    )

    # 3. Translate A149 target vs current observed holdings into DecisionBatch.
    held_qty = {pos.symbol.value: pos.quantity for pos in observation.positions}
    non_target_held = any(
        held_qty.get(sym, _ZERO) > _ZERO
        for sym in OPERATIONAL_UNIVERSE
        if sym != signal.target_symbol
    )
    base_diag = RecommendationDiagnostic(
        code="SHADOW_PREVIEW_CANDIDATE_ONLY",
        message=(
            "Operational A149 shadow preview backed by Q2 confirmation candidate "
            "and admitted dual-basis Alpaca inputs; no order dispatch authority."
        ),
        kind=RecommendationDiagnosticKind.PROVIDER_LIMITATION,
    )

    recommendations: list[Recommendation] = []
    for symbol in OPERATIONAL_UNIVERSE:
        current = held_qty.get(symbol, _ZERO)
        diagnostics: list[RecommendationDiagnostic] = [base_diag]
        action: Action
        target_qty: Decimal | None

        if signal.target_symbol == CASH:
            if current > _ZERO:
                action = Action.SELL
                target_qty = _ZERO
                rationale = (
                    f"A149 signal ({signal.signal_date.isoformat()}) selected CASH; "
                    f"shadow exit preview for held {symbol}."
                )
            else:
                action = Action.HOLD
                target_qty = None
                rationale = (
                    f"A149 signal ({signal.signal_date.isoformat()}) selected CASH; "
                    f"no position in {symbol}."
                )
        elif symbol != signal.target_symbol:
            if current > _ZERO:
                action = Action.SELL
                target_qty = _ZERO
                rationale = (
                    f"A149 signal ({signal.signal_date.isoformat()}) rotated to "
                    f"{signal.target_symbol}; shadow exit preview for "
                    f"non-target {symbol}."
                )
            else:
                action = Action.HOLD
                target_qty = None
                rationale = (
                    f"A149 signal ({signal.signal_date.isoformat()}) selected "
                    f"{signal.target_symbol}; hold flat on {symbol}."
                )
        else:
            # symbol == signal.target_symbol
            if current > _ZERO:
                action = Action.HOLD
                target_qty = None
                rationale = (
                    f"A149 signal ({signal.signal_date.isoformat()}) remains "
                    f"{symbol}; already holding {canonical_decimal(current)} share(s)."
                )
            else:
                computed_qty = _whole_share_buy_target(
                    observation=observation,
                    price=raw_closes[symbol],
                    policy=active_policy,
                )
                if computed_qty > _ZERO:
                    action = Action.REBALANCE if non_target_held else Action.BUY
                    target_qty = computed_qty
                    rationale = (
                        f"A149 signal ({signal.signal_date.isoformat()}) selected "
                        f"{symbol}; shadow preview for "
                        f"{canonical_decimal(computed_qty)} whole share(s) capped by "
                        "RiskPolicy."
                    )
                else:
                    action = Action.HOLD
                    target_qty = None
                    diagnostics.append(
                        RecommendationDiagnostic(
                            code="INSUFFICIENT_WHOLE_SHARE_BUDGET",
                            message=(
                                "Whole-share allocation capped by RiskPolicy and "
                                "available cash yielded zero shares."
                            ),
                            kind=RecommendationDiagnosticKind.RISK_CONTEXT,
                        )
                    )
                    rationale = (
                        f"A149 signal ({signal.signal_date.isoformat()}) selected "
                        f"{symbol}, but zero whole shares fit active RiskPolicy caps."
                    )

        recommendations.append(
            Recommendation(
                symbol=Symbol(symbol),
                action=action,
                portfolio_snapshot_id=observation.snapshot_id,
                account_fingerprint=observation.account_fingerprint,
                research_input_id=research.research_input_id,
                strategy_id=STRATEGY_ID,
                strategy_version=SHADOW_STRATEGY_VERSION,
                decision_at=stamp,
                investment_horizon=_SHADOW_HORIZON,
                target_quantity=target_qty,
                rationale=rationale,
                evidence_available=True,
                diagnostics=tuple(diagnostics),
            )
        )

    batch = DecisionBatch(
        portfolio_snapshot_id=observation.snapshot_id,
        account_fingerprint=observation.account_fingerprint,
        research_input_id=research.research_input_id,
        strategy_id=STRATEGY_ID,
        strategy_version=SHADOW_STRATEGY_VERSION,
        decision_at=stamp,
        recommendations=tuple(recommendations),
        unavailable=(),
    )

    try:
        preview = evaluate_shadow_recommendations(
            shadow_snapshot,
            research,
            batch,
            active_policy,
            decision_at=stamp,
        )
    except ShadowPreviewError as exc:
        raise ShadowStrategyError(f"shadow risk preview failed: {exc}") from exc

    if (
        preview.dispatch_authorized is not False
        or preview.order_plan.dispatch_authorized is not False
        or preview.shadow_only is not True
        or preview.preview_only is not True
    ):
        raise ShadowStrategyError("shadow risk preview violated disarmed invariants")

    lineage = ShadowStrategyLineage(
        status=SHADOW_LINEAGE_STATUS,
        evidence_status=SHADOW_EVIDENCE_STATUS,
        source_kind=SHADOW_SOURCE_KIND,
        strategy_id=STRATEGY_ID,
        source_replay_id=confirmed_candidate.pair_identity,
        target_symbol=signal.target_symbol,
        signal_date=signal.signal_date.isoformat(),
        effective_session=signal.valuation_session.isoformat(),
        market_input_binding_id=admission.manifest_identity,
        market_input_session=signal.valuation_session.isoformat(),
        sizing_policy=SHADOW_SIZING_POLICY,
        order_authority=False,
        production_status=SHADOW_PRODUCTION_STATUS,
        ranked_scores=tuple(
            (sym, canonical_decimal(val)) for sym, val in signal.ranked_scores
        ),
        confirmation_report_id=confirmed_candidate.pair_identity,
        confirmation_classification=confirmed_candidate.classification,
        research_snapshot_id=str(research.research_input_id),
        decision_batch_id=str(batch.decision_batch_id),
        shadow_preview_id=preview.preview_id,
    )
    return preview, lineage


class A149ShadowStrategyPipeline:
    """Thin callable wrapper holding validated A149 shadow strategy inputs."""

    __slots__ = (
        "_packet",
        "_admission",
        "_confirmed_candidate",
        "_policy",
        "_eligibility",
    )

    def __init__(
        self,
        packet: OperationalDualBasisPacket,
        admission: OperationalMarketInputAdmission,
        confirmed_candidate: ConfirmedCandidateReference | None = None,
        policy: RiskPolicy | None = None,
    ) -> None:
        candidate = (
            q2_confirmed_a149_reference()
            if confirmed_candidate is None
            else confirmed_candidate
        )
        if type(packet) is not OperationalDualBasisPacket:
            raise ShadowStrategyError("packet must be OperationalDualBasisPacket")
        if type(admission) is not OperationalMarketInputAdmission:
            raise ShadowStrategyError(
                "admission must be OperationalMarketInputAdmission"
            )
        if admission.packet_identity != packet.packet_identity or (
            admission.manifest_sha256 != packet.manifest_sha256
        ):
            raise ShadowStrategyError(
                "admission does not match packet_identity or manifest_sha256"
            )
        active_policy = RiskPolicy() if policy is None else policy
        if type(active_policy) is not RiskPolicy:
            raise ShadowStrategyError("policy must be RiskPolicy or None")
        eligibility = A149ShadowStrategyEligibility(
            confirmed_candidate=candidate,
            market_input_admission=admission,
            shadow_preview_eligible=True,
            live_order_eligible=False,
        )
        self._packet = packet
        self._admission = admission
        self._confirmed_candidate = candidate
        self._policy = active_policy
        self._eligibility = eligibility

    @property
    def packet(self) -> OperationalDualBasisPacket:
        return self._packet

    @property
    def admission(self) -> OperationalMarketInputAdmission:
        return self._admission

    @property
    def confirmed_candidate(self) -> ConfirmedCandidateReference:
        return self._confirmed_candidate

    @property
    def policy(self) -> RiskPolicy:
        return self._policy

    @property
    def eligibility(self) -> A149ShadowStrategyEligibility:
        return self._eligibility

    def preview(
        self,
        shadow_snapshot: ShadowPortfolioSnapshot,
        *,
        decision_at: datetime,
    ) -> tuple[ShadowRiskPreview, ShadowStrategyLineage]:
        return build_a149_shadow_preview(
            shadow_snapshot=shadow_snapshot,
            packet=self._packet,
            admission=self._admission,
            confirmed_candidate=self._confirmed_candidate,
            decision_at=decision_at,
            policy=self._policy,
        )

    def __call__(
        self,
        shadow_snapshot: ShadowPortfolioSnapshot,
        *,
        decision_at: datetime,
    ) -> tuple[ShadowRiskPreview, ShadowStrategyLineage]:
        return self.preview(shadow_snapshot, decision_at=decision_at)


__all__ = [
    "CONFIRMATION_CLASSIFICATION_REQUIRED",
    "SHADOW_EVIDENCE_STATUS",
    "SHADOW_LINEAGE_SCHEMA",
    "SHADOW_LINEAGE_STATUS",
    "SHADOW_PRODUCTION_STATUS",
    "SHADOW_SIZING_POLICY",
    "SHADOW_SOURCE_KIND",
    "SHADOW_STRATEGY_VERSION",
    "A149ShadowSignal",
    "A149ShadowStrategyEligibility",
    "A149ShadowStrategyPipeline",
    "ConfirmedCandidateReference",
    "ShadowStrategyError",
    "ShadowStrategyLineage",
    "build_a149_shadow_preview",
    "compute_a149_shadow_signal",
    "q2_confirmed_a149_reference",
]
