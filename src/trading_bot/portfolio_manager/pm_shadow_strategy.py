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
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import (
    ROUND_DOWN,
    ROUND_FLOOR,
    ROUND_HALF_UP,
    Context,
    Decimal,
    localcontext,
)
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
from trading_bot.portfolio_manager.application_service import (
    DecisionDisplay,
    OutcomePresentation,
    PipelineEvaluation,
    PreviewLegDisplay,
)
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
    AccountBinding,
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
    OperationalSymbolSeries,
)
from trading_bot.portfolio_manager.risk import (
    RiskDisposition,
    RiskEvaluation,
    RiskPolicy,
)
from trading_bot.portfolio_manager.shadow_preview import (
    ShadowObservationAttestation,
    ShadowPortfolioSnapshot,
    ShadowPreviewError,
    ShadowRiskPreview,
    adopt_shadow_observation,
    evaluate_shadow_recommendations,
    q6_accepted_account_scope_attestation,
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

BALANCED_TOP3_STRATEGY_ID: Final[str] = "BALANCED_TOP3_CROSS_ASSET_ROTATION_V1"
BALANCED_TOP3_STRATEGY_VERSION: Final[str] = "PM_SHADOW_BALANCED_TOP3_EXPLORATORY_V1"
BALANCED_TOP3_EVIDENCE_STATUS: Final[str] = "EXPLORATORY_UNCONFIRMED_SHADOW_ONLY"
BALANCED_TOP3_CONFIRMATION_CLASSIFICATION: Final[str] = "UNCONFIRMED_EXPLORATORY"
BALANCED_TOP3_SIZING_POLICY: Final[str] = (
    "Exploratory balanced top-N whole-share target capped by "
    "min(maximum_position_weight, maximum_total_exposure_weight / max_positions), "
    "total exposure, cash-reserve, and notional limits; "
    "unconfirmed shadow preview only."
)

LOW_TURN_DUAL_TREND_STRATEGY_ID: Final[str] = "LOW_TURN_DUAL_TREND_INCOME_V1"
LOW_TURN_DUAL_TREND_STRATEGY_VERSION: Final[str] = "PM_SHADOW_LOW_TURN_DUAL_TREND_V1"
LOW_TURN_DUAL_TREND_EVIDENCE_STATUS: Final[str] = "EXPLORATORY_UNCONFIRMED_SHADOW_ONLY"
LOW_TURN_DUAL_TREND_CONFIRMATION_CLASSIFICATION: Final[str] = "UNCONFIRMED_EXPLORATORY"
LOW_TURN_DUAL_TREND_UNIVERSE: Final[tuple[str, ...]] = ("SPY", "QQQ", "SHY", "IEF")
LOW_TURN_DUAL_TREND_SIZING_POLICY: Final[str] = (
    "Low-turn dual-trend 50/50 SPY/QQQ vs treasury safe-haven whole-share target "
    "scaled by (1 - withdrawal_reserve_fraction) and capped by active PM RiskPolicy; "
    "unconfirmed shadow preview only."
)

STRATEGY_K_STRATEGY_ID: Final[str] = "DUAL_SLEEVE_TREND_SECTOR_MOMENTUM_V1"
STRATEGY_K_STRATEGY_VERSION: Final[str] = "PM_SHADOW_STRATEGY_K_V1"
STRATEGY_K_EVIDENCE_STATUS: Final[str] = "EXPLORATORY_UNCONFIRMED_SHADOW_ONLY"
STRATEGY_K_CONFIRMATION_CLASSIFICATION: Final[str] = "UNCONFIRMED_EXPLORATORY"
STRATEGY_K_SECTORS: Final[tuple[str, ...]] = (
    "XLK",
    "XLF",
    "XLE",
    "XLV",
    "XLI",
    "XLY",
    "XLP",
    "XLU",
    "XLB",
    "SMH",
)
STRATEGY_K_UNIVERSE: Final[tuple[str, ...]] = (
    "SPY",
    "QQQ",
    "SHY",
    "IEF",
) + STRATEGY_K_SECTORS
STRATEGY_K_SIZING_POLICY: Final[str] = (
    "Strategy K dual-sleeve (50% QQQ trend + 50% top-3 sector 12-1m momentum with "
    "rank buffer and SPY-200 bear guard) whole-share target scaled by "
    "(1 - withdrawal_reserve_fraction) and capped by active PM RiskPolicy; "
    "unconfirmed shadow preview only."
)

_ZERO: Final[Decimal] = Decimal("0")
_ONE: Final[Decimal] = Decimal("1")
_HALF: Final[Decimal] = Decimal("0.5")
_SIX: Final[Decimal] = Decimal("6")
_MAX_WITHDRAWAL_RESERVE: Final[Decimal] = Decimal("0.50")
_SMA200_WINDOW: Final[int] = 200
_SAFE_HAVEN_LOOKBACK: Final[int] = 63
_SAFE_HAVEN_SYMBOLS: Final[tuple[str, ...]] = ("SHY", "IEF")
_TEN_THOUSAND: Final[Decimal] = Decimal("10000")
_VOLATILITY_LOOKBACK: Final[int] = 60
_VOLATILITY_FLOOR: Final[Decimal] = Decimal("1e-8")
_VALID_WEIGHTING_MODES: Final[tuple[str, ...]] = ("equal", "inverse_volatility")
_MAX_LIMIT_COLLAR_BPS: Final[int] = 500
_FRACTIONAL_SHARE_QUANT: Final[Decimal] = Decimal("0.000001")
_MIN_FRACTIONAL_ORDER_NOTIONAL: Final[Decimal] = Decimal("1.00")
# Asymmetric drift policy (Policy 1b): overweight trims require >5% excess
# weight to avoid taxable churn, while underweight top-ups deploy any
# available uninvested cash immediately (subject to minimum order notional
# and RiskPolicy caps).
_TARGET_DRIFT_DEADBAND_WEIGHT: Final[Decimal] = Decimal("0.05")
_MAX_BALANCED_TARGET_WEIGHT: Final[Decimal] = Decimal("0.25")
_MAX_BALANCED_EXPOSURE_WEIGHT: Final[Decimal] = Decimal("0.75")
_MIN_BALANCED_CASH_WEIGHT: Final[Decimal] = Decimal("0.25")
_FIXED_DECIMAL_CONTEXT: Final[Context] = Context(prec=50, rounding=ROUND_DOWN)
_NEW_YORK: Final[ZoneInfo] = ZoneInfo("America/New_York")
_HEX64: Final[re.Pattern[str]] = re.compile(r"^[0-9a-f]{64}$")
_NAMESPACE: Final[UUID] = UUID("1f9c2a40-6e8b-5d71-9034-8b2d5a7c3e91")
_SHADOW_HORIZON: Final[InvestmentHorizon] = InvestmentHorizon(
    "A149_MONTHLY_ROTATION_21D", 21
)
_BALANCED_SHADOW_HORIZON: Final[InvestmentHorizon] = InvestmentHorizon(
    "BALANCED_TOP3_MONTHLY_ROTATION_21D", 21
)
_LOW_TURN_DUAL_TREND_HORIZON: Final[InvestmentHorizon] = InvestmentHorizon(
    "LOW_TURN_DUAL_TREND_MONTHLY_21D", 21
)
_STRATEGY_K_HORIZON: Final[InvestmentHorizon] = InvestmentHorizon(
    "STRATEGY_K_MONTHLY_21D", 21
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


def _display_decimal(value: Decimal) -> str:
    """Format a finite Decimal as fixed-point text without trailing zeros."""
    with localcontext(_FIXED_DECIMAL_CONTEXT):
        text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "0" if text in ("", "-0") else text


def _display_weight(value: Decimal) -> str:
    """Format a target portfolio weight cleanly to 4 decimal places."""
    with localcontext(_FIXED_DECIMAL_CONTEXT):
        quantized = value.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
    return _display_decimal(quantized)


def _validate_market_quotes(
    market_quotes: Sequence[MarketQuote] | None,
) -> tuple[MarketQuote, ...] | None:
    if market_quotes is None:
        return None
    if isinstance(market_quotes, (str, bytes)) or not isinstance(
        market_quotes, Sequence
    ):
        raise ShadowStrategyError(
            "market_quotes must be a sequence of MarketQuote or None"
        )
    validated: list[MarketQuote] = []
    seen_symbols: set[str] = set()
    for item in market_quotes:
        if type(item) is not MarketQuote:
            raise ShadowStrategyError("market_quotes entries must be MarketQuote")
        sym = item.symbol.value
        if sym in seen_symbols:
            raise ShadowStrategyError(f"duplicate market_quotes symbol: {sym}")
        seen_symbols.add(sym)
        if (
            type(item.price) is not Decimal
            or not item.price.is_finite()
            or item.price <= _ZERO
        ):
            raise ShadowStrategyError(
                f"market_quotes price must be positive finite Decimal for {sym}"
            )
        _require_utc(item.observed_at, "market_quote.observed_at")
        validated.append(item)
    return tuple(validated)


def _apply_market_quote_overrides(
    raw_closes: dict[str, Decimal],
    quotes: tuple[MarketQuote, ...],
    market_quotes: tuple[MarketQuote, ...] | None,
    *,
    close_utc: datetime,
    decision_at: datetime,
) -> tuple[dict[str, Decimal], tuple[MarketQuote, ...], set[str]]:
    effective_prices = dict(raw_closes)
    effective_quotes = list(quotes)
    live_quoted_symbols: set[str] = set()
    if not market_quotes:
        return effective_prices, tuple(effective_quotes), live_quoted_symbols
    override_by_symbol = {item.symbol.value: item for item in market_quotes}
    for idx, quote in enumerate(effective_quotes):
        sym = quote.symbol.value
        override = override_by_symbol.get(sym)
        if override is not None and close_utc <= override.observed_at <= decision_at:
            effective_prices[sym] = override.price
            effective_quotes[idx] = override
            live_quoted_symbols.add(sym)
    return effective_prices, tuple(effective_quotes), live_quoted_symbols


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


def _compute_ranked_momentum(
    packet: OperationalDualBasisPacket,
    universe: tuple[str, ...],
) -> tuple[tuple[str, Decimal], ...]:
    """Compute exact 12-1m momentum across `universe` with deterministic tie-break."""
    if type(packet) is not OperationalDualBasisPacket:
        raise ShadowStrategyError("packet must be an OperationalDualBasisPacket")
    if (
        not isinstance(universe, tuple)
        or not universe
        or len(set(universe)) != len(universe)
        or any(type(sym) is not str or not sym.strip() for sym in universe)
    ):
        raise ShadowStrategyError(
            "universe must be a non-empty tuple of unique symbols"
        )
    sessions = packet.scope.expected_signal_sessions
    signal_date = packet.scope.signal_date
    if signal_date not in sessions:
        raise ShadowStrategyError("signal_date is absent from packet signal sessions")
    signal_idx = sessions.index(signal_date)
    if signal_idx < RANK_LOOKBACK:
        raise ShadowStrategyError(
            f"signal_date requires at least {RANK_LOOKBACK} prior completed sessions"
        )
    if len(packet.signal_bars) != len(universe):
        raise ShadowStrategyError(
            "signal_bars universe ordering or price basis mismatch"
        )

    scores: list[tuple[str, Decimal]] = []
    with localcontext(DECIMAL_CONTEXT):
        for symbol_idx, symbol in enumerate(universe):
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

    return tuple(sorted(scores, key=lambda item: (-item[1], universe.index(item[0]))))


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
    ranked = _compute_ranked_momentum(packet, OPERATIONAL_UNIVERSE)
    signal_date = packet.scope.signal_date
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
    confirmation_report_id: str | None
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
            "confirmation_classification",
            "research_snapshot_id",
            "decision_batch_id",
            "shadow_preview_id",
            "production_status",
        ):
            value = getattr(self, name)
            if type(value) is not str or not value.strip():
                raise ShadowStrategyError(f"{name} must be nonblank text")
        if self.confirmation_report_id is not None and (
            type(self.confirmation_report_id) is not str
            or not self.confirmation_report_id.strip()
        ):
            raise ShadowStrategyError(
                "confirmation_report_id must be nonblank text or None"
            )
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
        if not ranked or any(
            type(item) is not tuple
            or len(item) != 2
            or type(item[0]) is not str
            or not item[0].strip()
            or type(item[1]) is not str
            or not item[1].strip()
            for item in ranked
        ):
            raise ShadowStrategyError(
                "ranked_scores must contain nonblank (symbol, score_str) pairs"
            )
        if len({sym for sym, _ in ranked}) != len(ranked):
            raise ShadowStrategyError("ranked_scores must contain unique symbols")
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


def _bounded_whole_share_buy_qty(
    *,
    equity: Decimal,
    price: Decimal,
    policy: RiskPolicy,
    max_pos_weight: Decimal,
    remaining_buy_budget: Decimal,
    running_exposure: Decimal,
    limit_price_collar_bps: int = 0,
) -> tuple[Decimal, Decimal, Decimal]:
    if equity <= _ZERO or remaining_buy_budget <= policy.estimated_commission:
        return _ZERO, _ZERO, _ZERO

    with localcontext(_FIXED_DECIMAL_CONTEXT):
        collar_rate = Decimal(limit_price_collar_bps) / _TEN_THOUSAND
    effective_buy_price = (
        price
        if limit_price_collar_bps == 0
        else decimal_multiply(price, decimal_sum([_ONE, collar_rate]))
    )

    max_pos_value = decimal_multiply(equity, max_pos_weight)
    max_exposure_value = decimal_multiply(equity, policy.maximum_total_exposure_weight)
    exposure_headroom = max(
        _ZERO, decimal_sum([max_exposure_value, decimal_negate(running_exposure)])
    )
    net_cash_for_notional = decimal_sum(
        [remaining_buy_budget, decimal_negate(policy.estimated_commission)]
    )
    unit_cost = decimal_multiply(
        effective_buy_price, decimal_sum([_ONE, policy.slippage_rate])
    )

    with localcontext(_FIXED_DECIMAL_CONTEXT):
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
        collared_gross = decimal_multiply(qty, effective_buy_price)
        slippage = decimal_multiply(collared_gross, policy.slippage_rate)
        outflow = decimal_sum([collared_gross, slippage, policy.estimated_commission])
        if (
            outflow <= remaining_buy_budget
            and gross <= max_pos_value
            and decimal_sum([running_exposure, gross]) <= max_exposure_value
            and (
                policy.maximum_order_notional is None
                or gross <= policy.maximum_order_notional
            )
        ):
            return qty, gross, outflow
        qty -= _ONE
    return _ZERO, _ZERO, _ZERO


def _bounded_fractional_share_buy_qty(
    *,
    equity: Decimal,
    price: Decimal,
    policy: RiskPolicy,
    max_pos_weight: Decimal,
    remaining_buy_budget: Decimal,
    running_exposure: Decimal,
    limit_price_collar_bps: int = 0,
) -> tuple[Decimal, Decimal, Decimal]:
    if equity <= _ZERO or remaining_buy_budget <= policy.estimated_commission:
        return _ZERO, _ZERO, _ZERO

    with localcontext(_FIXED_DECIMAL_CONTEXT):
        collar_rate = Decimal(limit_price_collar_bps) / _TEN_THOUSAND
    effective_buy_price = (
        price
        if limit_price_collar_bps == 0
        else decimal_multiply(price, decimal_sum([_ONE, collar_rate]))
    )

    max_pos_value = decimal_multiply(equity, max_pos_weight)
    max_exposure_value = decimal_multiply(equity, policy.maximum_total_exposure_weight)
    exposure_headroom = max(
        _ZERO, decimal_sum([max_exposure_value, decimal_negate(running_exposure)])
    )
    net_cash_for_notional = decimal_sum(
        [remaining_buy_budget, decimal_negate(policy.estimated_commission)]
    )
    unit_cost = decimal_multiply(
        effective_buy_price, decimal_sum([_ONE, policy.slippage_rate])
    )

    with localcontext(_FIXED_DECIMAL_CONTEXT):
        qty_pos = (max_pos_value / price).quantize(
            _FRACTIONAL_SHARE_QUANT, rounding=ROUND_DOWN
        )
        qty_exp = (exposure_headroom / price).quantize(
            _FRACTIONAL_SHARE_QUANT, rounding=ROUND_DOWN
        )
        qty_cash = (net_cash_for_notional / unit_cost).quantize(
            _FRACTIONAL_SHARE_QUANT, rounding=ROUND_DOWN
        )
        candidates = [qty_pos, qty_exp, qty_cash]
        if policy.maximum_order_notional is not None:
            qty_notional = (policy.maximum_order_notional / price).quantize(
                _FRACTIONAL_SHARE_QUANT, rounding=ROUND_DOWN
            )
            candidates.append(qty_notional)
        qty = max(_ZERO, min(candidates))

    while qty > _ZERO:
        gross = decimal_multiply(qty, price)
        if gross < _MIN_FRACTIONAL_ORDER_NOTIONAL:
            return _ZERO, _ZERO, _ZERO
        collared_gross = decimal_multiply(qty, effective_buy_price)
        slippage = decimal_multiply(collared_gross, policy.slippage_rate)
        outflow = decimal_sum([collared_gross, slippage, policy.estimated_commission])
        if (
            outflow <= remaining_buy_budget
            and gross <= max_pos_value
            and decimal_sum([running_exposure, gross]) <= max_exposure_value
            and (
                policy.maximum_order_notional is None
                or gross <= policy.maximum_order_notional
            )
        ):
            return qty, gross, outflow
        with localcontext(_FIXED_DECIMAL_CONTEXT):
            qty = qty - _FRACTIONAL_SHARE_QUANT
    return _ZERO, _ZERO, _ZERO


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
    current_exposure = decimal_sum(
        [
            item.market_value
            for item in observation.positions
            if item.market_value is not None and item.quantity > _ZERO
        ]
    )
    qty, _, _ = _bounded_whole_share_buy_qty(
        equity=equity,
        price=price,
        policy=policy,
        max_pos_weight=min(ALLOCATION, policy.maximum_position_weight),
        remaining_buy_budget=buy_budget,
        running_exposure=current_exposure,
    )
    return qty


def _validate_shadow_preview_inputs(
    *,
    shadow_snapshot: ShadowPortfolioSnapshot,
    packet: OperationalDualBasisPacket,
    admission: OperationalMarketInputAdmission,
    decision_at: datetime,
    policy: RiskPolicy | None,
) -> tuple[RiskPolicy, PortfolioObservation, datetime, datetime]:
    if type(shadow_snapshot) is not ShadowPortfolioSnapshot:
        raise ShadowStrategyError("shadow_snapshot must be ShadowPortfolioSnapshot")
    if type(packet) is not OperationalDualBasisPacket:
        raise ShadowStrategyError("packet must be OperationalDualBasisPacket")
    if type(admission) is not OperationalMarketInputAdmission:
        raise ShadowStrategyError("admission must be OperationalMarketInputAdmission")

    active_policy = RiskPolicy() if policy is None else policy
    if type(active_policy) is not RiskPolicy:
        raise ShadowStrategyError("policy must be RiskPolicy or None")

    if admission.shadow_market_inputs_admitted is not True:
        raise ShadowStrategyError("market inputs are not shadow-admitted")
    if admission.live_trading_approved is not False:
        raise ShadowStrategyError("market admission cannot approve live trading")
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
    return active_policy, observation, stamp, close_utc


def _extract_raw_quotes(
    packet: OperationalDualBasisPacket,
    admission: OperationalMarketInputAdmission,
    close_utc: datetime,
    *,
    universe: tuple[str, ...] | None = None,
) -> tuple[dict[str, Decimal], tuple[MarketQuote, ...]]:
    target_universe = (
        tuple(item.symbol for item in packet.signal_bars)
        if universe is None
        else universe
    )
    if (
        not target_universe
        or len(set(target_universe)) != len(target_universe)
        or len(packet.execution_bars) != len(target_universe)
    ):
        raise ShadowStrategyError("execution_bars universe mismatch")
    raw_closes: dict[str, Decimal] = {}
    quotes: list[MarketQuote] = []
    for symbol in target_universe:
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
    return raw_closes, tuple(quotes)


def _prepare_a149_inputs(
    *,
    shadow_snapshot: ShadowPortfolioSnapshot,
    packet: OperationalDualBasisPacket,
    admission: OperationalMarketInputAdmission,
    confirmed_candidate: ConfirmedCandidateReference,
    decision_at: datetime,
    policy: RiskPolicy | None = None,
) -> tuple[
    RiskPolicy,
    datetime,
    A149ShadowSignal,
    MarketResearchInput,
    DecisionBatch,
]:
    if type(confirmed_candidate) is not ConfirmedCandidateReference:
        raise ShadowStrategyError(
            "confirmed_candidate must be ConfirmedCandidateReference"
        )
    active_policy, observation, stamp, close_utc = _validate_shadow_preview_inputs(
        shadow_snapshot=shadow_snapshot,
        packet=packet,
        admission=admission,
        decision_at=decision_at,
        policy=policy,
    )
    _ = A149ShadowStrategyEligibility(
        confirmed_candidate=confirmed_candidate,
        market_input_admission=admission,
        shadow_preview_eligible=True,
        live_order_eligible=False,
    )

    signal = compute_a149_shadow_signal(packet)
    raw_closes, quotes = _extract_raw_quotes(
        packet, admission, close_utc, universe=OPERATIONAL_UNIVERSE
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
        quotes=quotes,
        signals=market_signals,
        provider_id=SHADOW_SOURCE_KIND,
        provider_version=SHADOW_STRATEGY_VERSION,
        evidence_available=True,
    )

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
    return active_policy, stamp, signal, research, batch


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
    active_policy, stamp, signal, research, batch = _prepare_a149_inputs(
        shadow_snapshot=shadow_snapshot,
        packet=packet,
        admission=admission,
        confirmed_candidate=confirmed_candidate,
        decision_at=decision_at,
        policy=policy,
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
        if (
            tuple(item.symbol for item in packet.signal_bars) != OPERATIONAL_UNIVERSE
            or tuple(item.symbol for item in packet.execution_bars)
            != OPERATIONAL_UNIVERSE
        ):
            raise ShadowStrategyError(
                "A149ShadowStrategyPipeline requires exact OPERATIONAL_UNIVERSE"
            )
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


def _risk_status_text(evaluation: RiskEvaluation) -> str:
    if evaluation.disposition is RiskDisposition.PREVIEW_APPROVED:
        return "PREVIEW_ONLY"
    if evaluation.disposition is RiskDisposition.BLOCKED:
        return "BLOCKED"
    return "NO_ORDER"


def _shadow_preview_to_pipeline_evaluation(
    *,
    observation: PortfolioObservation,
    preview: ShadowRiskPreview,
    lineage: ShadowStrategyLineage,
    research: MarketResearchInput,
    batch: DecisionBatch,
    policy: RiskPolicy,
    decision_at: datetime,
    strategy_version: str,
    packet: OperationalDualBasisPacket | None = None,
) -> PipelineEvaluation:
    stamp = _require_utc(decision_at, "decision_at")
    eval_by_id = {item.recommendation_id: item for item in preview.evaluations}
    rec_by_id = {item.recommendation_id: item for item in batch.recommendations}
    caveats = tuple(preview.attested_scope_caveats)

    decisions: list[DecisionDisplay] = []
    for evaluation in preview.evaluations:
        rec = rec_by_id[evaluation.recommendation_id]
        rec_diags = [
            f"{diag.kind.value}:{diag.code}:{diag.message}" for diag in rec.diagnostics
        ]
        for caveat in caveats:
            if caveat not in rec_diags:
                rec_diags.append(caveat)
        decisions.append(
            DecisionDisplay(
                symbol=str(evaluation.symbol),
                action=rec.action.value,
                target_quantity=(
                    None
                    if rec.target_quantity is None
                    else canonical_decimal(rec.target_quantity)
                ),
                rationale=rec.rationale,
                evidence_available=rec.evidence_available,
                provider_diagnostics=tuple(rec_diags),
                risk_status=_risk_status_text(evaluation),
                risk_reasons=tuple(code.value for code in evaluation.codes),
                recommendation_id=str(evaluation.recommendation_id),
            )
        )

    preview_legs: list[PreviewLegDisplay] = []
    for leg in preview.order_plan.legs:
        evaluation = eval_by_id[leg.recommendation_id]
        preview_legs.append(
            PreviewLegDisplay(
                symbol=str(leg.symbol),
                side=leg.side.value,
                quantity=canonical_decimal(leg.quantity),
                reference_price=canonical_decimal(leg.reference_price),
                status="PREVIEW_ONLY",
                reasons=tuple(code.value for code in evaluation.codes),
            )
        )
    for evaluation in preview.order_plan.blocked:
        rec = rec_by_id[evaluation.recommendation_id]
        preview_legs.append(
            PreviewLegDisplay(
                symbol=str(evaluation.symbol),
                side=rec.action.value,
                quantity=canonical_decimal(evaluation.order_quantity),
                reference_price=(
                    None
                    if evaluation.price is None
                    else canonical_decimal(evaluation.price)
                ),
                status="BLOCKED",
                reasons=tuple(code.value for code in evaluation.codes),
            )
        )

    presentation = OutcomePresentation(
        portfolio_snapshot_id=observation.snapshot_id,
        research_input_id=UUID(lineage.research_snapshot_id),
        decision_batch_id=UUID(lineage.decision_batch_id),
        strategy_id=lineage.strategy_id,
        strategy_version=strategy_version,
        decision_at=stamp,
        decisions=tuple(decisions),
        preview_legs=tuple(preview_legs),
        diagnostics=(
            "SHADOW_PREVIEW_ONLY: no live or paper order authority.",
            *caveats,
        ),
        arch149_preview=None,
    )

    semantic_inputs: dict[str, object] = {
        "pipeline": strategy_version,
        "strategy_id": lineage.strategy_id,
        "strategy_version": strategy_version,
        "evidence_status": lineage.evidence_status,
        "source_replay_id": lineage.source_replay_id,
        "confirmation_report_id": lineage.confirmation_report_id,
        "confirmation_classification": lineage.confirmation_classification,
        "signal_date": lineage.signal_date,
        "effective_session": lineage.effective_session,
        "target_symbol": lineage.target_symbol,
        "market_input_binding_id": lineage.market_input_binding_id,
        "ranked_scores": [
            {"symbol": symbol, "score": score}
            for symbol, score in lineage.ranked_scores
        ],
        "attested_scope_caveats": list(caveats),
        "research": {
            "provider_id": research.provider_id,
            "provider_version": research.provider_version,
            "evidence_available": research.evidence_available,
            "quotes": [
                {
                    "symbol": str(quote.symbol),
                    "price": canonical_decimal(quote.price),
                    "source_id": quote.source_id,
                }
                for quote in research.quotes
            ],
            "signals": [
                {
                    "symbol": str(sig.symbol),
                    "score": (
                        None if sig.score is None else canonical_decimal(sig.score)
                    ),
                    "rationale": sig.rationale,
                    "evidence_available": sig.evidence_available,
                }
                for sig in research.signals
            ],
        },
        "risk_policy": {
            "maximum_observation_age_seconds": (
                policy.maximum_observation_age.total_seconds()
            ),
            "maximum_quote_age_seconds": policy.maximum_quote_age.total_seconds(),
            "maximum_position_weight": canonical_decimal(
                policy.maximum_position_weight
            ),
            "maximum_total_exposure_weight": canonical_decimal(
                policy.maximum_total_exposure_weight
            ),
            "minimum_cash_reserve_weight": canonical_decimal(
                policy.minimum_cash_reserve_weight
            ),
            "estimated_commission": canonical_decimal(policy.estimated_commission),
            "slippage_bps": canonical_decimal(policy.slippage_bps),
            "maximum_order_notional": (
                None
                if policy.maximum_order_notional is None
                else canonical_decimal(policy.maximum_order_notional)
            ),
        },
        "decisions": [
            {
                "symbol": str(rec.symbol),
                "action": rec.action.value,
                "target_quantity": (
                    None
                    if rec.target_quantity is None
                    else canonical_decimal(rec.target_quantity)
                ),
                "disposition": evaluation.disposition.value,
                "codes": [code.value for code in evaluation.codes],
                "order_side": evaluation.order_side,
                "order_quantity": canonical_decimal(evaluation.order_quantity),
                "estimated_gross_notional": canonical_decimal(
                    evaluation.estimated_gross_notional
                ),
                "estimated_slippage": canonical_decimal(evaluation.estimated_slippage),
                "estimated_commission": canonical_decimal(
                    evaluation.estimated_commission
                ),
            }
            for rec, evaluation in zip(
                batch.recommendations, preview.evaluations, strict=True
            )
        ],
        "preview_legs": [
            {
                "symbol": str(leg.symbol),
                "side": leg.side.value,
                "quantity": canonical_decimal(leg.quantity),
                "reference_price": canonical_decimal(leg.reference_price),
            }
            for leg in preview.order_plan.legs
        ],
    }
    if packet is not None:
        semantic_inputs["signal_dataset_sha256"] = packet.signal_dataset_sha256
        semantic_inputs["execution_dataset_sha256"] = packet.execution_dataset_sha256

    audit_payload: dict[str, object] = {
        "research": {
            "provider_id": research.provider_id,
            "provider_version": research.provider_version,
            "evidence_available": research.evidence_available,
            "input_id": str(research.research_input_id),
            "snapshot_id": str(research.research_input_id),
            "quotes": [
                {
                    "symbol": str(quote.symbol),
                    "price": canonical_decimal(quote.price),
                    "observed_at": quote.observed_at.isoformat(),
                    "source_id": quote.source_id,
                }
                for quote in research.quotes
            ],
            "signals": [
                {
                    "symbol": str(sig.symbol),
                    "score": (
                        None if sig.score is None else canonical_decimal(sig.score)
                    ),
                    "rationale": sig.rationale,
                    "evidence_available": sig.evidence_available,
                }
                for sig in research.signals
            ],
        },
        "research_lineage": lineage.to_dict(),
        "shadow_preview": {
            "shadow_only": True,
            "preview_only": True,
            "dispatch_authorized": False,
            "preview_id": preview.preview_id,
            "attested_scope_caveats": list(caveats),
        },
    }
    return PipelineEvaluation(
        presentation=presentation,
        semantic_inputs=semantic_inputs,
        audit_payload=audit_payload,
        reconciliation_request=None,
    )


class A149ShadowEvaluationPipeline:
    """Adapter exposing A149ShadowStrategyPipeline as PM EvaluationPipeline."""

    __slots__ = ("_shadow_pipeline", "_account_binding", "_attestation")

    def __init__(
        self,
        shadow_pipeline: A149ShadowStrategyPipeline,
        *,
        account_binding: AccountBinding,
        attestation: ShadowObservationAttestation | None = None,
    ) -> None:
        if type(shadow_pipeline) is not A149ShadowStrategyPipeline:
            raise ShadowStrategyError(
                "shadow_pipeline must be A149ShadowStrategyPipeline"
            )
        if not isinstance(account_binding, AccountBinding):
            raise ShadowStrategyError("account_binding must be AccountBinding")
        active_attestation = (
            q6_accepted_account_scope_attestation()
            if attestation is None
            else attestation
        )
        if type(active_attestation) is not ShadowObservationAttestation:
            raise ShadowStrategyError(
                "attestation must be ShadowObservationAttestation or None"
            )
        if account_binding.fingerprint != active_attestation.account_fingerprint:
            raise ShadowStrategyError(
                "account_binding does not match attestation account_fingerprint"
            )
        self._shadow_pipeline = shadow_pipeline
        self._account_binding = account_binding
        self._attestation = active_attestation

    @property
    def shadow_pipeline(self) -> A149ShadowStrategyPipeline:
        return self._shadow_pipeline

    @property
    def account_binding(self) -> AccountBinding:
        return self._account_binding

    @property
    def attestation(self) -> ShadowObservationAttestation:
        return self._attestation

    def __call__(
        self, observation: PortfolioObservation, *, decision_at: datetime
    ) -> PipelineEvaluation:
        shadow_snapshot = adopt_shadow_observation(
            observation,
            self._account_binding,
            attestation=self._attestation,
            as_of=decision_at,
            maximum_observation_age=self._shadow_pipeline.policy.maximum_observation_age,
            allow_live_positions=True,
        )
        preview, lineage = self._shadow_pipeline.preview(
            shadow_snapshot,
            decision_at=decision_at,
        )
        _, _, _, research, batch = _prepare_a149_inputs(
            shadow_snapshot=shadow_snapshot,
            packet=self._shadow_pipeline.packet,
            admission=self._shadow_pipeline.admission,
            confirmed_candidate=self._shadow_pipeline.confirmed_candidate,
            decision_at=decision_at,
            policy=self._shadow_pipeline.policy,
        )
        return _shadow_preview_to_pipeline_evaluation(
            observation=observation,
            preview=preview,
            lineage=lineage,
            research=research,
            batch=batch,
            policy=self._shadow_pipeline.policy,
            decision_at=decision_at,
            strategy_version=SHADOW_STRATEGY_VERSION,
            packet=self._shadow_pipeline.packet,
        )


@dataclass(frozen=True, slots=True)
class BalancedShadowAllocation:
    """Exploratory, unconfirmed balanced top-N cross-asset/equity shadow allocation."""

    allocation_identity: str
    strategy_id: str
    evidence_status: str
    signal_date: date
    valuation_session: date
    selected_targets: tuple[tuple[str, Decimal], ...]
    cash_weight: Decimal
    ranked_scores: tuple[tuple[str, Decimal], ...]
    signal_dataset_sha256: str
    live_trading_approved: bool = False
    benchmark_symbol: str | None = None
    benchmark_momentum_score: Decimal | None = None
    selected_average_momentum: Decimal | None = None
    relative_momentum_vs_benchmark: Decimal | None = None
    maximum_position_weight: Decimal = _MAX_BALANCED_TARGET_WEIGHT
    maximum_total_exposure_weight: Decimal = _MAX_BALANCED_EXPOSURE_WEIGHT
    minimum_cash_reserve_weight: Decimal = _MIN_BALANCED_CASH_WEIGHT
    weighting_mode: str = "equal"
    rank_buffer: int = 0

    def __post_init__(self) -> None:
        try:
            UUID(self.allocation_identity)
        except (TypeError, ValueError):
            raise ShadowStrategyError(
                "allocation_identity must be a valid UUID"
            ) from None
        if self.strategy_id != BALANCED_TOP3_STRATEGY_ID:
            raise ShadowStrategyError(
                f"strategy_id must be {BALANCED_TOP3_STRATEGY_ID}"
            )
        if self.evidence_status != BALANCED_TOP3_EVIDENCE_STATUS:
            raise ShadowStrategyError(
                f"evidence_status must be {BALANCED_TOP3_EVIDENCE_STATUS}"
            )
        if (
            type(self.signal_date) is not date
            or type(self.valuation_session) is not date
        ):
            raise ShadowStrategyError("signal_date and valuation_session must be dates")
        if self.signal_date > self.valuation_session:
            raise ShadowStrategyError("signal_date cannot follow valuation_session")
        if (
            type(self.maximum_position_weight) is not Decimal
            or not self.maximum_position_weight.is_finite()
            or self.maximum_position_weight <= _ZERO
            or self.maximum_position_weight > _ONE
        ):
            raise ShadowStrategyError(
                "maximum_position_weight must be a finite Decimal in (0, 1]"
            )
        if (
            type(self.maximum_total_exposure_weight) is not Decimal
            or not self.maximum_total_exposure_weight.is_finite()
            or self.maximum_total_exposure_weight <= _ZERO
            or self.maximum_total_exposure_weight > _ONE
        ):
            raise ShadowStrategyError(
                "maximum_total_exposure_weight must be a finite Decimal in (0, 1]"
            )
        if (
            type(self.minimum_cash_reserve_weight) is not Decimal
            or not self.minimum_cash_reserve_weight.is_finite()
            or self.minimum_cash_reserve_weight < _ZERO
            or self.minimum_cash_reserve_weight > _ONE
        ):
            raise ShadowStrategyError(
                "minimum_cash_reserve_weight must be a finite Decimal in [0, 1]"
            )
        if (
            type(self.weighting_mode) is not str
            or self.weighting_mode not in _VALID_WEIGHTING_MODES
        ):
            raise ShadowStrategyError(
                "weighting_mode must be 'equal' or 'inverse_volatility'"
            )
        if type(self.rank_buffer) is not int or self.rank_buffer < 0:
            raise ShadowStrategyError("rank_buffer must be a non-negative int")

        ranked = tuple(self.ranked_scores)
        if not ranked or any(
            type(item) is not tuple
            or len(item) != 2
            or type(item[0]) is not str
            or not item[0].strip()
            or type(item[1]) is not Decimal
            or not item[1].is_finite()
            for item in ranked
        ):
            raise ShadowStrategyError(
                "ranked_scores must contain finite Decimal scores for a non-empty "
                "universe"
            )
        ranked_symbols = {sym for sym, _ in ranked}
        if len(ranked_symbols) != len(ranked):
            raise ShadowStrategyError("ranked_scores must contain unique symbols")
        if any(ranked[idx][1] < ranked[idx + 1][1] for idx in range(len(ranked) - 1)):
            raise ShadowStrategyError(
                "ranked_scores must be sorted in descending score order"
            )

        targets = tuple(self.selected_targets)
        if len(targets) > len(ranked) or len({sym for sym, _ in targets}) != len(
            targets
        ):
            raise ShadowStrategyError("selected_targets must contain unique symbols")
        score_by_sym = dict(ranked)
        for item in targets:
            if (
                type(item) is not tuple
                or len(item) != 2
                or type(item[0]) is not str
                or item[0] not in ranked_symbols
                or type(item[1]) is not Decimal
                or not item[1].is_finite()
                or item[1] <= _ZERO
                or item[1] > self.maximum_position_weight
            ):
                raise ShadowStrategyError(
                    "selected_targets weights must be finite Decimals in "
                    f"(0, {self.maximum_position_weight:f}]"
                )
            if score_by_sym[item[0]] <= _ZERO:
                raise ShadowStrategyError(
                    "selected_targets can only include positive-momentum symbols"
                )
        positive_ranked = tuple(sym for sym, score in ranked if score > _ZERO)
        selected_syms = tuple(sym for sym, _ in targets)
        if self.rank_buffer == 0:
            ranked_selected_prefix = positive_ranked[: len(targets)]
            if selected_syms != ranked_selected_prefix:
                raise ShadowStrategyError(
                    "selected_targets must match the top positive-score ranked prefix"
                )
        else:
            buffer_zone = positive_ranked[: len(targets) + self.rank_buffer]
            buffer_indices = [
                buffer_zone.index(sym) for sym in selected_syms if sym in buffer_zone
            ]
            if len(buffer_indices) != len(selected_syms) or buffer_indices != sorted(
                buffer_indices
            ):
                raise ShadowStrategyError(
                    "selected_targets must be ordered within the positive-score "
                    "rank_buffer zone"
                )

        with localcontext(_FIXED_DECIMAL_CONTEXT):
            total_weight = sum((w for _, w in targets), _ZERO)
            expected_cash = _ONE - total_weight
        if total_weight > self.maximum_total_exposure_weight:
            raise ShadowStrategyError(
                "selected_targets total weight cannot exceed "
                f"{self.maximum_total_exposure_weight:f}"
            )
        if type(self.cash_weight) is not Decimal or not self.cash_weight.is_finite():
            raise ShadowStrategyError("cash_weight must be a finite Decimal")
        if (
            self.cash_weight != expected_cash
            or self.cash_weight < self.minimum_cash_reserve_weight
        ):
            raise ShadowStrategyError(
                "cash_weight must equal (1 - sum(weights)) and be at least "
                f"{self.minimum_cash_reserve_weight:f}"
            )

        if (
            type(self.signal_dataset_sha256) is not str
            or _HEX64.fullmatch(self.signal_dataset_sha256) is None
        ):
            raise ShadowStrategyError("signal_dataset_sha256 must be 64 lowercase hex")
        if self.live_trading_approved is not False:
            raise ShadowStrategyError(
                "exploratory balanced allocation never grants live trading approval"
            )

        benchmark_fields = (
            self.benchmark_symbol,
            self.benchmark_momentum_score,
            self.selected_average_momentum,
            self.relative_momentum_vs_benchmark,
        )
        if any(value is not None for value in benchmark_fields):
            if any(value is None for value in benchmark_fields):
                raise ShadowStrategyError(
                    "benchmark fields must all be populated together or all be None"
                )
            if (
                type(self.benchmark_symbol) is not str
                or self.benchmark_symbol not in ranked_symbols
            ):
                raise ShadowStrategyError(
                    "benchmark_symbol must be in ranked_scores when set"
                )
            for name in (
                "benchmark_momentum_score",
                "selected_average_momentum",
                "relative_momentum_vs_benchmark",
            ):
                val = getattr(self, name)
                if type(val) is not Decimal or not val.is_finite():
                    raise ShadowStrategyError(f"{name} must be a finite Decimal")
            if self.benchmark_momentum_score != score_by_sym[self.benchmark_symbol]:
                raise ShadowStrategyError(
                    "benchmark_momentum_score must match ranked_scores"
                )
            with localcontext(_FIXED_DECIMAL_CONTEXT):
                expected_avg = (
                    sum((score_by_sym[sym] for sym, _ in targets), _ZERO)
                    / Decimal(len(targets))
                    if targets
                    else _ZERO
                )
                expected_rel = expected_avg - self.benchmark_momentum_score
            if self.selected_average_momentum != expected_avg:
                raise ShadowStrategyError(
                    "selected_average_momentum must match mean score of "
                    "selected_targets"
                )
            if self.relative_momentum_vs_benchmark != expected_rel:
                raise ShadowStrategyError(
                    "relative_momentum_vs_benchmark must equal "
                    "selected_average_momentum - benchmark_momentum_score"
                )

        object.__setattr__(self, "selected_targets", targets)
        object.__setattr__(self, "ranked_scores", ranked)


def _compute_trailing_volatility(
    packet: OperationalDualBasisPacket,
    symbols: tuple[str, ...],
) -> dict[str, Decimal]:
    """Compute trailing 60-session daily return volatility under Decimal context."""
    sessions = packet.scope.expected_signal_sessions
    signal_date = packet.scope.signal_date
    if signal_date not in sessions:
        raise ShadowStrategyError("signal_date is absent from packet signal sessions")
    signal_idx = sessions.index(signal_date)
    if signal_idx < _VOLATILITY_LOOKBACK:
        raise ShadowStrategyError(
            f"signal_date requires at least {_VOLATILITY_LOOKBACK} prior sessions "
            "for volatility"
        )
    series_by_symbol = {series.symbol: series for series in packet.signal_bars}
    vol_by_symbol: dict[str, Decimal] = {}
    with localcontext(_FIXED_DECIMAL_CONTEXT):
        lookback_count = Decimal(_VOLATILITY_LOOKBACK)
        for symbol in symbols:
            series = series_by_symbol.get(symbol)
            if (
                series is None
                or series.price_basis != OPERATIONAL_SIGNAL_PRICE_BASIS
                or len(series.bars) != len(sessions)
            ):
                raise ShadowStrategyError(
                    f"signal_bars missing or misaligned for volatility symbol {symbol}"
                )
            bars = series.bars
            returns: list[Decimal] = []
            for idx in range(signal_idx - _VOLATILITY_LOOKBACK + 1, signal_idx + 1):
                prev_close = bars[idx - 1].close
                curr_close = bars[idx].close
                if (
                    type(prev_close) is not Decimal
                    or not prev_close.is_finite()
                    or prev_close <= _ZERO
                    or type(curr_close) is not Decimal
                    or not curr_close.is_finite()
                    or curr_close <= _ZERO
                ):
                    raise ShadowStrategyError(
                        f"invalid signal close price for volatility symbol {symbol}"
                    )
                returns.append((curr_close - prev_close) / prev_close)
            mean_ret = sum(returns, _ZERO) / lookback_count
            variance = (
                sum(((ret - mean_ret) * (ret - mean_ret) for ret in returns), _ZERO)
                / lookback_count
            )
            vol = variance.sqrt()
            if not vol.is_finite():
                raise ShadowStrategyError(f"non-finite volatility for {symbol}")
            vol_by_symbol[symbol] = max(vol, _VOLATILITY_FLOOR)
    return vol_by_symbol


def _compute_inverse_volatility_weights(
    selected_symbols: tuple[str, ...],
    vol_by_symbol: dict[str, Decimal],
    *,
    max_position_weight: Decimal,
    effective_max_exposure: Decimal,
) -> tuple[tuple[str, Decimal], ...]:
    """Allocate target weights inversely by volatility with position/total caps."""
    if not selected_symbols:
        return ()
    with localcontext(_FIXED_DECIMAL_CONTEXT):
        inv_vol = {sym: _ONE / vol_by_symbol[sym] for sym in selected_symbols}
        remaining = list(selected_symbols)
        remaining_budget = min(
            effective_max_exposure,
            max_position_weight * Decimal(len(selected_symbols)),
        )
        weights: dict[str, Decimal] = {}
        while remaining and remaining_budget > _ZERO:
            inv_sum = sum((inv_vol[sym] for sym in remaining), _ZERO)
            provisional = {
                sym: remaining_budget * (inv_vol[sym] / inv_sum) for sym in remaining
            }
            over_cap = [
                sym for sym in remaining if provisional[sym] > max_position_weight
            ]
            if not over_cap:
                for sym in remaining:
                    weights[sym] = provisional[sym]
                break
            for sym in over_cap:
                weights[sym] = max_position_weight
                remaining_budget -= max_position_weight
            remaining = [sym for sym in remaining if sym not in over_cap]
        return tuple((sym, weights[sym]) for sym in selected_symbols)


def compute_balanced_top3_shadow_allocation(
    packet: OperationalDualBasisPacket,
    *,
    max_positions: int = 3,
    policy: RiskPolicy | None = None,
    benchmark_symbol: str | None = "SPY",
    weighting_mode: str = "equal",
    rank_buffer: int = 0,
    held_symbols: tuple[str, ...] | frozenset[str] | set[str] = (),
) -> BalancedShadowAllocation:
    """Compute exploratory balanced top-N shadow weights from 12-1m momentum."""
    if type(packet) is not OperationalDualBasisPacket:
        raise ShadowStrategyError("packet must be an OperationalDualBasisPacket")
    active_universe = tuple(item.symbol for item in packet.signal_bars)
    if not active_universe or len(set(active_universe)) != len(active_universe):
        raise ShadowStrategyError(
            "packet signal_bars must define a non-empty unique universe"
        )
    max_allowed_positions = min(len(active_universe), 10)
    if (
        type(max_positions) is not int
        or max_positions < 1
        or max_positions > max_allowed_positions
    ):
        raise ShadowStrategyError(
            f"max_positions must be an int from 1 to {max_allowed_positions}"
        )
    active_policy = RiskPolicy() if policy is None else policy
    if type(active_policy) is not RiskPolicy:
        raise ShadowStrategyError("policy must be RiskPolicy or None")
    if benchmark_symbol is not None and (
        type(benchmark_symbol) is not str or not benchmark_symbol.strip()
    ):
        raise ShadowStrategyError("benchmark_symbol must be nonblank text or None")
    if type(weighting_mode) is not str or weighting_mode not in _VALID_WEIGHTING_MODES:
        raise ShadowStrategyError(
            "weighting_mode must be 'equal' or 'inverse_volatility'"
        )
    if type(rank_buffer) is not int or rank_buffer < 0:
        raise ShadowStrategyError("rank_buffer must be a non-negative int")
    held_set = frozenset(held_symbols)

    ranked_scores = _compute_ranked_momentum(packet, active_universe)
    positive_ranked = [sym for sym, score in ranked_scores if score > _ZERO]
    if rank_buffer > 0 and held_set:
        buffer_zone = positive_ranked[: max_positions + rank_buffer]
        retained = [sym for sym in buffer_zone if sym in held_set][:max_positions]
        fillers = [sym for sym in positive_ranked if sym not in retained][
            : max_positions - len(retained)
        ]
        selected_set = set(retained) | set(fillers)
        positive_symbols = [sym for sym in positive_ranked if sym in selected_set]
    else:
        positive_symbols = positive_ranked[:max_positions]

    with localcontext(_FIXED_DECIMAL_CONTEXT):
        effective_max_exposure = min(
            active_policy.maximum_total_exposure_weight,
            _ONE - active_policy.minimum_cash_reserve_weight,
        )
        if weighting_mode == "equal":
            per_target_weight = min(
                active_policy.maximum_position_weight,
                effective_max_exposure / Decimal(max_positions),
            )
            selected_targets = tuple(
                (sym, per_target_weight) for sym in positive_symbols
            )
        else:
            vol_by_symbol = _compute_trailing_volatility(
                packet, tuple(positive_symbols)
            )
            selected_targets = _compute_inverse_volatility_weights(
                tuple(positive_symbols),
                vol_by_symbol,
                max_position_weight=active_policy.maximum_position_weight,
                effective_max_exposure=effective_max_exposure,
            )
        total_weight = sum((w for _, w in selected_targets), _ZERO)
        cash_weight = _ONE - total_weight

    if benchmark_symbol is not None and benchmark_symbol in active_universe:
        score_by_sym = dict(ranked_scores)
        resolved_benchmark_symbol: str | None = benchmark_symbol
        benchmark_momentum_score: Decimal | None = score_by_sym[benchmark_symbol]
        with localcontext(_FIXED_DECIMAL_CONTEXT):
            selected_average_momentum: Decimal | None = (
                sum((score_by_sym[sym] for sym, _ in selected_targets), _ZERO)
                / Decimal(len(selected_targets))
                if selected_targets
                else _ZERO
            )
            relative_momentum_vs_benchmark: Decimal | None = (
                selected_average_momentum - benchmark_momentum_score
            )
    else:
        resolved_benchmark_symbol = None
        benchmark_momentum_score = None
        selected_average_momentum = None
        relative_momentum_vs_benchmark = None

    signal_date = packet.scope.signal_date
    valuation_session = packet.scope.valuation_session
    allocation_identity = _shadow_uuid5(
        "balanced-top3-shadow-allocation",
        (
            BALANCED_TOP3_STRATEGY_ID,
            BALANCED_TOP3_EVIDENCE_STATUS,
            packet.signal_dataset_identity,
            signal_date.isoformat(),
            valuation_session.isoformat(),
            max_positions,
            weighting_mode,
            rank_buffer,
            canonical_decimal(active_policy.maximum_position_weight),
            canonical_decimal(active_policy.maximum_total_exposure_weight),
            canonical_decimal(active_policy.minimum_cash_reserve_weight),
            tuple((sym, canonical_decimal(w)) for sym, w in selected_targets),
            canonical_decimal(cash_weight),
            tuple((sym, canonical_decimal(val)) for sym, val in ranked_scores),
            resolved_benchmark_symbol,
            (
                None
                if benchmark_momentum_score is None
                else canonical_decimal(benchmark_momentum_score)
            ),
            (
                None
                if selected_average_momentum is None
                else canonical_decimal(selected_average_momentum)
            ),
            (
                None
                if relative_momentum_vs_benchmark is None
                else canonical_decimal(relative_momentum_vs_benchmark)
            ),
        ),
    )
    return BalancedShadowAllocation(
        allocation_identity=allocation_identity,
        strategy_id=BALANCED_TOP3_STRATEGY_ID,
        evidence_status=BALANCED_TOP3_EVIDENCE_STATUS,
        signal_date=signal_date,
        valuation_session=valuation_session,
        selected_targets=selected_targets,
        cash_weight=cash_weight,
        ranked_scores=ranked_scores,
        signal_dataset_sha256=packet.signal_dataset_sha256,
        live_trading_approved=False,
        benchmark_symbol=resolved_benchmark_symbol,
        benchmark_momentum_score=benchmark_momentum_score,
        selected_average_momentum=selected_average_momentum,
        relative_momentum_vs_benchmark=relative_momentum_vs_benchmark,
        maximum_position_weight=active_policy.maximum_position_weight,
        maximum_total_exposure_weight=active_policy.maximum_total_exposure_weight,
        minimum_cash_reserve_weight=active_policy.minimum_cash_reserve_weight,
        weighting_mode=weighting_mode,
        rank_buffer=rank_buffer,
    )


def _prepare_balanced_top3_inputs(
    *,
    shadow_snapshot: ShadowPortfolioSnapshot,
    packet: OperationalDualBasisPacket,
    admission: OperationalMarketInputAdmission,
    decision_at: datetime,
    policy: RiskPolicy | None = None,
    max_positions: int = 3,
    benchmark_symbol: str | None = "SPY",
    weighting_mode: str = "equal",
    rank_buffer: int = 0,
    limit_price_collar_bps: int = 0,
    allow_fractional_shares: bool = False,
    market_quotes: Sequence[MarketQuote] | None = None,
) -> tuple[
    RiskPolicy,
    datetime,
    BalancedShadowAllocation,
    MarketResearchInput,
    DecisionBatch,
]:
    if (
        type(limit_price_collar_bps) is not int
        or limit_price_collar_bps < 0
        or limit_price_collar_bps > _MAX_LIMIT_COLLAR_BPS
    ):
        raise ShadowStrategyError(
            f"limit_price_collar_bps must be an int from 0 to {_MAX_LIMIT_COLLAR_BPS}"
        )
    if not isinstance(allow_fractional_shares, bool):
        raise ShadowStrategyError("allow_fractional_shares must be a bool")
    validated_quotes = _validate_market_quotes(market_quotes)
    active_policy, observation, stamp, close_utc = _validate_shadow_preview_inputs(
        shadow_snapshot=shadow_snapshot,
        packet=packet,
        admission=admission,
        decision_at=decision_at,
        policy=policy,
    )
    active_universe = tuple(item.symbol for item in packet.signal_bars)
    held_qty = {pos.symbol.value: pos.quantity for pos in observation.positions}
    held_positive_symbols = tuple(sym for sym, qty in held_qty.items() if qty > _ZERO)
    allocation = compute_balanced_top3_shadow_allocation(
        packet,
        max_positions=max_positions,
        policy=active_policy,
        benchmark_symbol=benchmark_symbol,
        weighting_mode=weighting_mode,
        rank_buffer=rank_buffer,
        held_symbols=held_positive_symbols,
    )
    raw_closes, quotes = _extract_raw_quotes(
        packet, admission, close_utc, universe=active_universe
    )
    raw_closes, quotes, live_quoted_symbols = _apply_market_quote_overrides(
        raw_closes,
        quotes,
        validated_quotes,
        close_utc=close_utc,
        decision_at=stamp,
    )

    selected_weight_by_symbol = dict(allocation.selected_targets)
    selected_label = ",".join(sym for sym, _ in allocation.selected_targets) or CASH
    score_by_symbol = dict(allocation.ranked_scores)
    market_signals = tuple(
        MarketSignal(
            symbol=Symbol(symbol),
            score=score_by_symbol[symbol],
            rationale=(
                f"Exploratory Balanced Top-{max_positions} 12-1m momentum score as of "
                f"{allocation.signal_date.isoformat()} (selected={selected_label}); "
                "unconfirmed shadow preview only."
            ),
            evidence_available=True,
        )
        for symbol in active_universe
    )
    research_observed_at = (
        max(
            admission.as_of_utc,
            *(
                quote.observed_at
                for quote in quotes
                if quote.symbol.value in live_quoted_symbols
            ),
        )
        if live_quoted_symbols
        else admission.as_of_utc
    )
    research = MarketResearchInput(
        portfolio_snapshot_id=observation.snapshot_id,
        observed_at=research_observed_at,
        quotes=quotes,
        signals=market_signals,
        provider_id=SHADOW_SOURCE_KIND,
        provider_version=BALANCED_TOP3_STRATEGY_VERSION,
        evidence_available=True,
    )

    non_target_held = any(
        held_qty.get(sym, _ZERO) > _ZERO
        for sym in active_universe
        if sym not in selected_weight_by_symbol
    )

    equity = observation.locally_computed_equity
    cash = observation.cash
    bp = observation.buying_power
    unlev_bp = observation.unleveraged_buying_power
    if (
        equity is not None
        and equity > _ZERO
        and cash is not None
        and cash > _ZERO
        and bp is not None
        and bp > _ZERO
        and unlev_bp is not None
        and unlev_bp > _ZERO
    ):
        available_cash = min(cash, bp, unlev_bp)
        reserve = decimal_multiply(equity, active_policy.minimum_cash_reserve_weight)
        remaining_buy_budget = max(
            _ZERO, decimal_sum([available_cash, decimal_negate(reserve)])
        )
    else:
        remaining_buy_budget = _ZERO

    running_exposure = decimal_sum(
        [
            item.market_value
            for item in observation.positions
            if item.market_value is not None and item.quantity > _ZERO
        ]
    )

    # Size unheld selected targets in ranked score order so cumulative cash and
    # exposure headroom respect sell_proceeds_assumed_available == 0.
    sizing_fn = (
        _bounded_fractional_share_buy_qty
        if allow_fractional_shares
        else _bounded_whole_share_buy_qty
    )
    planned_buys: dict[str, Decimal] = {}
    for sym, target_weight in allocation.selected_targets:
        if held_qty.get(sym, _ZERO) > _ZERO or equity is None:
            continue
        buy_qty, gross, outflow = sizing_fn(
            equity=equity,
            price=raw_closes[sym],
            policy=active_policy,
            max_pos_weight=min(target_weight, active_policy.maximum_position_weight),
            remaining_buy_budget=remaining_buy_budget,
            running_exposure=running_exposure,
            limit_price_collar_bps=limit_price_collar_bps,
        )
        planned_buys[sym] = buy_qty
        if buy_qty > _ZERO:
            remaining_buy_budget = max(
                _ZERO, decimal_sum([remaining_buy_budget, decimal_negate(outflow)])
            )
            running_exposure = decimal_sum([running_exposure, gross])

    base_diag = RecommendationDiagnostic(
        code="EXPLORATORY_UNCONFIRMED_SHADOW_ONLY",
        message=(
            "Exploratory Balanced Top-3 shadow preview without confirmation "
            "evidence; no order dispatch authority."
        ),
        kind=RecommendationDiagnosticKind.PROVIDER_LIMITATION,
    )

    sig_date_iso = allocation.signal_date.isoformat()
    recommendations: list[Recommendation] = []
    for symbol in active_universe:
        current = held_qty.get(symbol, _ZERO)
        diagnostics: list[RecommendationDiagnostic] = [base_diag]
        price_source_note = (
            "priced from live quote"
            if symbol in live_quoted_symbols
            else "priced from valuation close"
        )
        action: Action
        target_qty: Decimal | None

        if symbol not in selected_weight_by_symbol:
            if current > _ZERO:
                action = Action.SELL
                target_qty = _ZERO
                rationale = (
                    f"Exploratory Balanced Top-{max_positions} ({sig_date_iso}) "
                    f"selected {selected_label}; shadow exit preview for "
                    f"non-target {symbol} ({price_source_note})."
                )
            else:
                action = Action.HOLD
                target_qty = None
                rationale = (
                    f"Exploratory Balanced Top-{max_positions} ({sig_date_iso}) "
                    f"selected {selected_label}; hold flat on {symbol}."
                )
        elif current > _ZERO:
            action = Action.HOLD
            target_qty = None
            rationale = (
                f"Exploratory Balanced Top-{max_positions} ({sig_date_iso}) "
                f"retains {symbol}; already holding "
                f"{_display_decimal(current)} share(s)."
            )
        else:
            computed_qty = planned_buys.get(symbol, _ZERO)
            if computed_qty > _ZERO:
                action = Action.REBALANCE if non_target_held else Action.BUY
                target_qty = computed_qty
                target_weight = selected_weight_by_symbol[symbol]
                share_unit = "share(s)" if allow_fractional_shares else "whole share(s)"
                rationale = (
                    f"Exploratory Balanced Top-{max_positions} ({sig_date_iso}) "
                    f"selected {symbol} at target weight "
                    f"{_display_weight(target_weight)}; shadow preview for "
                    f"{_display_decimal(computed_qty)} {share_unit} within "
                    f"cumulative budget and exposure limits ({price_source_note})."
                )
            else:
                action = Action.HOLD
                target_qty = None
                if allow_fractional_shares:
                    diagnostics.append(
                        RecommendationDiagnostic(
                            code="INSUFFICIENT_FRACTIONAL_SHARE_BUDGET",
                            message=(
                                "Fractional-share allocation capped by cumulative "
                                "budget, exposure headroom, minimum notional, and "
                                "RiskPolicy yielded zero shares."
                            ),
                            kind=RecommendationDiagnosticKind.RISK_CONTEXT,
                        )
                    )
                    rationale = (
                        f"Exploratory Balanced Top-{max_positions} ({sig_date_iso}) "
                        f"selected {symbol}, but zero fractional shares fit active "
                        "budget/exposure/minimum-notional caps."
                    )
                else:
                    diagnostics.append(
                        RecommendationDiagnostic(
                            code="INSUFFICIENT_WHOLE_SHARE_BUDGET",
                            message=(
                                "Whole-share allocation capped by cumulative budget, "
                                "exposure headroom, and RiskPolicy yielded zero shares."
                            ),
                            kind=RecommendationDiagnosticKind.RISK_CONTEXT,
                        )
                    )
                    rationale = (
                        f"Exploratory Balanced Top-{max_positions} ({sig_date_iso}) "
                        f"selected {symbol}, but zero whole shares fit active "
                        "budget/exposure caps."
                    )

        recommendations.append(
            Recommendation(
                symbol=Symbol(symbol),
                action=action,
                portfolio_snapshot_id=observation.snapshot_id,
                account_fingerprint=observation.account_fingerprint,
                research_input_id=research.research_input_id,
                strategy_id=BALANCED_TOP3_STRATEGY_ID,
                strategy_version=BALANCED_TOP3_STRATEGY_VERSION,
                decision_at=stamp,
                investment_horizon=_BALANCED_SHADOW_HORIZON,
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
        strategy_id=BALANCED_TOP3_STRATEGY_ID,
        strategy_version=BALANCED_TOP3_STRATEGY_VERSION,
        decision_at=stamp,
        recommendations=tuple(recommendations),
        unavailable=(),
    )
    return active_policy, stamp, allocation, research, batch


def build_balanced_top3_shadow_preview(
    *,
    shadow_snapshot: ShadowPortfolioSnapshot,
    packet: OperationalDualBasisPacket,
    admission: OperationalMarketInputAdmission,
    decision_at: datetime,
    policy: RiskPolicy | None = None,
    max_positions: int = 3,
    benchmark_symbol: str | None = "SPY",
    weighting_mode: str = "equal",
    rank_buffer: int = 0,
    limit_price_collar_bps: int = 0,
    allow_fractional_shares: bool = False,
    market_quotes: Sequence[MarketQuote] | None = None,
) -> tuple[ShadowRiskPreview, ShadowStrategyLineage]:
    """Evaluate exploratory Balanced Top-N on an admitted packet and shadow snapshot."""
    active_policy, stamp, allocation, research, batch = _prepare_balanced_top3_inputs(
        shadow_snapshot=shadow_snapshot,
        packet=packet,
        admission=admission,
        decision_at=decision_at,
        policy=policy,
        max_positions=max_positions,
        benchmark_symbol=benchmark_symbol,
        weighting_mode=weighting_mode,
        rank_buffer=rank_buffer,
        limit_price_collar_bps=limit_price_collar_bps,
        allow_fractional_shares=allow_fractional_shares,
        market_quotes=market_quotes,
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

    target_symbol = ",".join(sym for sym, _ in allocation.selected_targets) or CASH
    lineage = ShadowStrategyLineage(
        status=SHADOW_LINEAGE_STATUS,
        evidence_status=BALANCED_TOP3_EVIDENCE_STATUS,
        source_kind=SHADOW_SOURCE_KIND,
        strategy_id=BALANCED_TOP3_STRATEGY_ID,
        source_replay_id="UNCONFIRMED_EXPLORATORY",
        target_symbol=target_symbol,
        signal_date=allocation.signal_date.isoformat(),
        effective_session=allocation.valuation_session.isoformat(),
        market_input_binding_id=admission.manifest_identity,
        market_input_session=allocation.valuation_session.isoformat(),
        sizing_policy=(
            BALANCED_TOP3_SIZING_POLICY.replace(
                "whole-share target", "fractional-share target"
            )
            if allow_fractional_shares
            else BALANCED_TOP3_SIZING_POLICY
        ),
        order_authority=False,
        production_status=SHADOW_PRODUCTION_STATUS,
        ranked_scores=tuple(
            (sym, canonical_decimal(val)) for sym, val in allocation.ranked_scores
        ),
        confirmation_report_id=None,
        confirmation_classification=BALANCED_TOP3_CONFIRMATION_CLASSIFICATION,
        research_snapshot_id=str(research.research_input_id),
        decision_batch_id=str(batch.decision_batch_id),
        shadow_preview_id=preview.preview_id,
    )
    return preview, lineage


class BalancedTop3ShadowStrategyPipeline:
    """Thin callable wrapper holding exploratory Balanced Top-3 shadow inputs."""

    __slots__ = (
        "_packet",
        "_admission",
        "_policy",
        "_max_positions",
        "_benchmark_symbol",
        "_weighting_mode",
        "_rank_buffer",
        "_limit_price_collar_bps",
        "_allow_fractional_shares",
        "_market_quotes",
    )

    def __init__(
        self,
        packet: OperationalDualBasisPacket,
        admission: OperationalMarketInputAdmission,
        policy: RiskPolicy | None = None,
        max_positions: int = 3,
        *,
        benchmark_symbol: str | None = "SPY",
        weighting_mode: str = "equal",
        rank_buffer: int = 0,
        limit_price_collar_bps: int = 0,
        allow_fractional_shares: bool = False,
        market_quotes: Sequence[MarketQuote] | None = None,
    ) -> None:
        if type(packet) is not OperationalDualBasisPacket:
            raise ShadowStrategyError("packet must be OperationalDualBasisPacket")
        if type(admission) is not OperationalMarketInputAdmission:
            raise ShadowStrategyError(
                "admission must be OperationalMarketInputAdmission"
            )
        if admission.shadow_market_inputs_admitted is not True:
            raise ShadowStrategyError("market inputs are not shadow-admitted")
        if admission.live_trading_approved is not False:
            raise ShadowStrategyError("market admission cannot approve live trading")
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
                "admission does not match packet identities or digests"
            )
        active_policy = RiskPolicy() if policy is None else policy
        if type(active_policy) is not RiskPolicy:
            raise ShadowStrategyError("policy must be RiskPolicy or None")
        active_universe = tuple(item.symbol for item in packet.signal_bars)
        if not active_universe or len(set(active_universe)) != len(active_universe):
            raise ShadowStrategyError(
                "packet signal_bars must define a non-empty unique universe"
            )
        max_allowed_positions = min(len(active_universe), 10)
        if (
            type(max_positions) is not int
            or max_positions < 1
            or max_positions > max_allowed_positions
        ):
            raise ShadowStrategyError(
                f"max_positions must be an int from 1 to {max_allowed_positions}"
            )
        if benchmark_symbol is not None and (
            type(benchmark_symbol) is not str or not benchmark_symbol.strip()
        ):
            raise ShadowStrategyError("benchmark_symbol must be nonblank text or None")
        if (
            type(weighting_mode) is not str
            or weighting_mode not in _VALID_WEIGHTING_MODES
        ):
            raise ShadowStrategyError(
                "weighting_mode must be 'equal' or 'inverse_volatility'"
            )
        if type(rank_buffer) is not int or rank_buffer < 0:
            raise ShadowStrategyError("rank_buffer must be a non-negative int")
        if (
            type(limit_price_collar_bps) is not int
            or limit_price_collar_bps < 0
            or limit_price_collar_bps > _MAX_LIMIT_COLLAR_BPS
        ):
            raise ShadowStrategyError(
                f"limit_price_collar_bps must be an int from 0 to "
                f"{_MAX_LIMIT_COLLAR_BPS}"
            )
        if not isinstance(allow_fractional_shares, bool):
            raise ShadowStrategyError("allow_fractional_shares must be a bool")
        validated_quotes = _validate_market_quotes(market_quotes)
        self._packet = packet
        self._admission = admission
        self._policy = active_policy
        self._max_positions = max_positions
        self._benchmark_symbol = benchmark_symbol
        self._weighting_mode = weighting_mode
        self._rank_buffer = rank_buffer
        self._limit_price_collar_bps = limit_price_collar_bps
        self._allow_fractional_shares = allow_fractional_shares
        self._market_quotes = validated_quotes

    @property
    def packet(self) -> OperationalDualBasisPacket:
        return self._packet

    @property
    def admission(self) -> OperationalMarketInputAdmission:
        return self._admission

    @property
    def policy(self) -> RiskPolicy:
        return self._policy

    @property
    def max_positions(self) -> int:
        return self._max_positions

    @property
    def benchmark_symbol(self) -> str | None:
        return self._benchmark_symbol

    @property
    def weighting_mode(self) -> str:
        return self._weighting_mode

    @property
    def rank_buffer(self) -> int:
        return self._rank_buffer

    @property
    def limit_price_collar_bps(self) -> int:
        return self._limit_price_collar_bps

    @property
    def allow_fractional_shares(self) -> bool:
        return self._allow_fractional_shares

    @property
    def market_quotes(self) -> tuple[MarketQuote, ...] | None:
        return self._market_quotes

    def preview(
        self,
        shadow_snapshot: ShadowPortfolioSnapshot,
        *,
        decision_at: datetime,
    ) -> tuple[ShadowRiskPreview, ShadowStrategyLineage]:
        return build_balanced_top3_shadow_preview(
            shadow_snapshot=shadow_snapshot,
            packet=self._packet,
            admission=self._admission,
            decision_at=decision_at,
            policy=self._policy,
            max_positions=self._max_positions,
            benchmark_symbol=self._benchmark_symbol,
            weighting_mode=self._weighting_mode,
            rank_buffer=self._rank_buffer,
            limit_price_collar_bps=self._limit_price_collar_bps,
            allow_fractional_shares=self._allow_fractional_shares,
            market_quotes=self._market_quotes,
        )

    def __call__(
        self,
        shadow_snapshot: ShadowPortfolioSnapshot,
        *,
        decision_at: datetime,
    ) -> tuple[ShadowRiskPreview, ShadowStrategyLineage]:
        return self.preview(shadow_snapshot, decision_at=decision_at)


class BalancedTop3ShadowEvaluationPipeline:
    """Adapter exposing BalancedTop3ShadowStrategyPipeline as PM EvaluationPipeline."""

    __slots__ = ("_shadow_pipeline", "_account_binding", "_attestation")

    def __init__(
        self,
        shadow_pipeline: BalancedTop3ShadowStrategyPipeline,
        *,
        account_binding: AccountBinding,
        attestation: ShadowObservationAttestation | None = None,
    ) -> None:
        if type(shadow_pipeline) is not BalancedTop3ShadowStrategyPipeline:
            raise ShadowStrategyError(
                "shadow_pipeline must be BalancedTop3ShadowStrategyPipeline"
            )
        if not isinstance(account_binding, AccountBinding):
            raise ShadowStrategyError("account_binding must be AccountBinding")
        active_attestation = (
            q6_accepted_account_scope_attestation()
            if attestation is None
            else attestation
        )
        if type(active_attestation) is not ShadowObservationAttestation:
            raise ShadowStrategyError(
                "attestation must be ShadowObservationAttestation or None"
            )
        if account_binding.fingerprint != active_attestation.account_fingerprint:
            raise ShadowStrategyError(
                "account_binding does not match attestation account_fingerprint"
            )
        self._shadow_pipeline = shadow_pipeline
        self._account_binding = account_binding
        self._attestation = active_attestation

    @property
    def shadow_pipeline(self) -> BalancedTop3ShadowStrategyPipeline:
        return self._shadow_pipeline

    @property
    def account_binding(self) -> AccountBinding:
        return self._account_binding

    @property
    def attestation(self) -> ShadowObservationAttestation:
        return self._attestation

    def __call__(
        self, observation: PortfolioObservation, *, decision_at: datetime
    ) -> PipelineEvaluation:
        shadow_snapshot = adopt_shadow_observation(
            observation,
            self._account_binding,
            attestation=self._attestation,
            as_of=decision_at,
            maximum_observation_age=self._shadow_pipeline.policy.maximum_observation_age,
            allow_live_positions=True,
        )
        preview, lineage = self._shadow_pipeline.preview(
            shadow_snapshot,
            decision_at=decision_at,
        )
        _, _, _, research, batch = _prepare_balanced_top3_inputs(
            shadow_snapshot=shadow_snapshot,
            packet=self._shadow_pipeline.packet,
            admission=self._shadow_pipeline.admission,
            decision_at=decision_at,
            policy=self._shadow_pipeline.policy,
            max_positions=self._shadow_pipeline.max_positions,
            benchmark_symbol=self._shadow_pipeline.benchmark_symbol,
            weighting_mode=self._shadow_pipeline.weighting_mode,
            rank_buffer=self._shadow_pipeline.rank_buffer,
            limit_price_collar_bps=self._shadow_pipeline.limit_price_collar_bps,
            allow_fractional_shares=self._shadow_pipeline.allow_fractional_shares,
            market_quotes=self._shadow_pipeline.market_quotes,
        )
        return _shadow_preview_to_pipeline_evaluation(
            observation=observation,
            preview=preview,
            lineage=lineage,
            research=research,
            batch=batch,
            policy=self._shadow_pipeline.policy,
            decision_at=decision_at,
            strategy_version=BALANCED_TOP3_STRATEGY_VERSION,
            packet=self._shadow_pipeline.packet,
        )


def _validate_withdrawal_reserve_fraction(
    withdrawal_reserve_fraction: Decimal,
) -> Decimal:
    if (
        type(withdrawal_reserve_fraction) is not Decimal
        or not withdrawal_reserve_fraction.is_finite()
        or withdrawal_reserve_fraction < _ZERO
        or withdrawal_reserve_fraction > _MAX_WITHDRAWAL_RESERVE
    ):
        raise ShadowStrategyError(
            "withdrawal_reserve_fraction must be a finite Decimal in [0, 0.50]"
        )
    return withdrawal_reserve_fraction


def _require_signal_series(
    signal_bars: Sequence[OperationalSymbolSeries],
    symbol: str,
) -> OperationalSymbolSeries:
    series = next((item for item in signal_bars if item.symbol == symbol), None)
    if series is None or series.price_basis != OPERATIONAL_SIGNAL_PRICE_BASIS:
        raise ShadowStrategyError(
            f"signal_bars missing or invalid price basis for {symbol}"
        )
    return series


def _compute_sma(
    series: OperationalSymbolSeries,
    *,
    end_idx: int,
    window: int,
) -> tuple[Decimal, Decimal]:
    """Return (close[end_idx], SMA(window)) using explicit Decimal context."""
    bars = series.bars
    if end_idx < window - 1 or end_idx >= len(bars):
        raise ShadowStrategyError(
            f"{series.symbol} requires at least {window} signal bars "
            f"(got {end_idx + 1})"
        )
    with localcontext(_FIXED_DECIMAL_CONTEXT):
        closes: list[Decimal] = []
        for idx in range(end_idx - window + 1, end_idx + 1):
            close = bars[idx].close
            if type(close) is not Decimal or not close.is_finite() or close <= _ZERO:
                raise ShadowStrategyError(
                    f"invalid signal close price for {series.symbol}"
                )
            closes.append(close)
        sma = sum(closes, _ZERO) / Decimal(window)
        if not sma.is_finite():
            raise ShadowStrategyError(f"non-finite SMA for {series.symbol}")
        return closes[-1], sma


def _select_treasury_safe_haven(
    signal_bars: Sequence[OperationalSymbolSeries],
    safe_symbols: tuple[str, ...] = _SAFE_HAVEN_SYMBOLS,
    lookback_sessions: int = _SAFE_HAVEN_LOOKBACK,
    *,
    signal_idx: int | None = None,
) -> str:
    """Pick the highest strictly positive lookback-session return, else 'SHY'."""
    if (
        not isinstance(safe_symbols, tuple)
        or not safe_symbols
        or len(set(safe_symbols)) != len(safe_symbols)
    ):
        raise ShadowStrategyError("safe_symbols must be a non-empty tuple of symbols")
    if type(lookback_sessions) is not int or lookback_sessions < 1:
        raise ShadowStrategyError("lookback_sessions must be a positive int")

    best_symbol = "SHY"
    best_return: Decimal | None = None
    with localcontext(_FIXED_DECIMAL_CONTEXT):
        for symbol in safe_symbols:
            series = _require_signal_series(signal_bars, symbol)
            bars = series.bars
            end_idx = len(bars) - 1 if signal_idx is None else signal_idx
            if end_idx < lookback_sessions or end_idx >= len(bars):
                raise ShadowStrategyError(
                    f"{symbol} requires at least {lookback_sessions + 1} signal bars "
                    f"(got {end_idx + 1})"
                )
            recent = bars[end_idx].close
            prior = bars[end_idx - lookback_sessions].close
            if (
                type(recent) is not Decimal
                or not recent.is_finite()
                or recent <= _ZERO
                or type(prior) is not Decimal
                or not prior.is_finite()
                or prior <= _ZERO
            ):
                raise ShadowStrategyError(f"invalid signal close price for {symbol}")
            ret = recent / prior - _ONE
            if not ret.is_finite():
                raise ShadowStrategyError(f"non-finite safe-haven return for {symbol}")
            if ret > _ZERO and (best_return is None or ret > best_return):
                best_return = ret
                best_symbol = symbol
    return best_symbol


def _compute_subset_ranked_momentum(
    packet: OperationalDualBasisPacket,
    symbols: tuple[str, ...],
) -> tuple[tuple[str, Decimal], ...]:
    """Compute exact A149 12-1m momentum for a subset of packet.signal_bars."""
    sessions = packet.scope.expected_signal_sessions
    signal_date = packet.scope.signal_date
    if signal_date not in sessions:
        raise ShadowStrategyError("signal_date is absent from packet signal sessions")
    signal_idx = sessions.index(signal_date)
    if signal_idx < RANK_LOOKBACK:
        raise ShadowStrategyError(
            f"signal_date requires at least {RANK_LOOKBACK + 1} completed sessions"
        )
    series_by_symbol = {series.symbol: series for series in packet.signal_bars}
    scores: list[tuple[str, Decimal]] = []
    with localcontext(DECIMAL_CONTEXT):
        for symbol in symbols:
            series = series_by_symbol.get(symbol)
            if (
                series is None
                or series.price_basis != OPERATIONAL_SIGNAL_PRICE_BASIS
                or len(series.bars) != len(sessions)
            ):
                raise ShadowStrategyError(
                    f"signal_bars missing or misaligned for momentum symbol {symbol}"
                )
            prior = series.bars[signal_idx - RANK_LOOKBACK].close
            recent = series.bars[signal_idx - SIGNAL_LOOKBACK].close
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
    return tuple(sorted(scores, key=lambda item: (-item[1], symbols.index(item[0]))))


def low_turn_dual_trend_risk_policy(
    withdrawal_reserve_fraction: Decimal = _ZERO,
) -> RiskPolicy:
    """Return a RiskPolicy compatible with 50%-100% single-ETF dual-trend weights."""
    reserve = _validate_withdrawal_reserve_fraction(withdrawal_reserve_fraction)
    return RiskPolicy(
        maximum_position_weight=Decimal("1.00"),
        maximum_total_exposure_weight=Decimal("1.00"),
        minimum_cash_reserve_weight=reserve,
    )


def strategy_k_risk_policy(
    withdrawal_reserve_fraction: Decimal = _ZERO,
) -> RiskPolicy:
    """Return a RiskPolicy compatible with Strategy K 50%-100% single-ETF weights."""
    reserve = _validate_withdrawal_reserve_fraction(withdrawal_reserve_fraction)
    return RiskPolicy(
        maximum_position_weight=Decimal("1.00"),
        maximum_total_exposure_weight=Decimal("1.00"),
        minimum_cash_reserve_weight=reserve,
    )


@dataclass(frozen=True, slots=True)
class LowTurnDualTrendAllocation:
    """Deterministic Low-Turn Dual Trend allocation (shadow-only, unconfirmed)."""

    allocation_identity: str
    strategy_id: str
    evidence_status: str
    signal_date: date
    valuation_session: date
    spy_above_sma200: bool
    qqq_above_sma200: bool
    safe_haven_symbol: str
    sleeve_1_symbol: str
    sleeve_2_symbol: str
    selected_targets: tuple[tuple[str, Decimal], ...]
    cash_weight: Decimal
    withdrawal_reserve_fraction: Decimal
    signal_dataset_sha256: str
    live_trading_approved: bool = False

    def __post_init__(self) -> None:
        try:
            UUID(self.allocation_identity)
        except (TypeError, ValueError):
            raise ShadowStrategyError(
                "allocation_identity must be a valid UUID"
            ) from None
        if self.strategy_id != LOW_TURN_DUAL_TREND_STRATEGY_ID:
            raise ShadowStrategyError(
                f"strategy_id must be {LOW_TURN_DUAL_TREND_STRATEGY_ID}"
            )
        if self.evidence_status != LOW_TURN_DUAL_TREND_EVIDENCE_STATUS:
            raise ShadowStrategyError(
                f"evidence_status must be {LOW_TURN_DUAL_TREND_EVIDENCE_STATUS}"
            )
        if (
            type(self.signal_date) is not date
            or type(self.valuation_session) is not date
            or self.signal_date > self.valuation_session
        ):
            raise ShadowStrategyError("invalid signal_date / valuation_session")
        if self.safe_haven_symbol not in _SAFE_HAVEN_SYMBOLS:
            raise ShadowStrategyError("safe_haven_symbol must be SHY or IEF")
        _validate_withdrawal_reserve_fraction(self.withdrawal_reserve_fraction)
        if (
            type(self.signal_dataset_sha256) is not str
            or _HEX64.fullmatch(self.signal_dataset_sha256) is None
        ):
            raise ShadowStrategyError("signal_dataset_sha256 must be 64 lowercase hex")
        if self.live_trading_approved is not False:
            raise ShadowStrategyError(
                "low-turn dual-trend allocation never grants live trading approval"
            )
        targets = tuple(self.selected_targets)
        with localcontext(_FIXED_DECIMAL_CONTEXT):
            total_weight = sum((w for _, w in targets), _ZERO)
            expected_cash = _ONE - total_weight
        if (
            type(self.cash_weight) is not Decimal
            or not self.cash_weight.is_finite()
            or self.cash_weight != expected_cash
        ):
            raise ShadowStrategyError("cash_weight must equal (1 - sum(weights))")
        object.__setattr__(self, "selected_targets", targets)


def compute_low_turn_dual_trend_allocation(
    packet: OperationalDualBasisPacket,
    *,
    withdrawal_reserve_fraction: Decimal = _ZERO,
) -> LowTurnDualTrendAllocation:
    """Compute deterministic Low-Turn Dual Trend target weights from signal_bars."""
    if type(packet) is not OperationalDualBasisPacket:
        raise ShadowStrategyError("packet must be an OperationalDualBasisPacket")
    reserve = _validate_withdrawal_reserve_fraction(withdrawal_reserve_fraction)

    sessions = packet.scope.expected_signal_sessions
    signal_date = packet.scope.signal_date
    if signal_date not in sessions:
        raise ShadowStrategyError("signal_date is absent from packet signal sessions")
    signal_idx = sessions.index(signal_date)

    spy_series = _require_signal_series(packet.signal_bars, "SPY")
    qqq_series = _require_signal_series(packet.signal_bars, "QQQ")
    spy_close, spy_sma200 = _compute_sma(
        spy_series, end_idx=signal_idx, window=_SMA200_WINDOW
    )
    qqq_close, qqq_sma200 = _compute_sma(
        qqq_series, end_idx=signal_idx, window=_SMA200_WINDOW
    )
    safe_haven = _select_treasury_safe_haven(
        packet.signal_bars,
        safe_symbols=_SAFE_HAVEN_SYMBOLS,
        lookback_sessions=_SAFE_HAVEN_LOOKBACK,
        signal_idx=signal_idx,
    )

    spy_above = spy_close > spy_sma200
    qqq_above = qqq_close > qqq_sma200
    sleeve_1 = "SPY" if spy_above else safe_haven
    sleeve_2 = "QQQ" if qqq_above else safe_haven

    with localcontext(_FIXED_DECIMAL_CONTEXT):
        scale = _ONE - reserve
        raw_weights: dict[str, Decimal] = {}
        for sym in (sleeve_1, sleeve_2):
            raw_weights[sym] = raw_weights.get(sym, _ZERO) + _HALF
        scaled_items = [
            (sym, weight * scale)
            for sym, weight in raw_weights.items()
            if weight * scale > _ZERO
        ]
        selected_targets = tuple(
            sorted(
                scaled_items,
                key=lambda item: (
                    -item[1],
                    LOW_TURN_DUAL_TREND_UNIVERSE.index(item[0]),
                ),
            )
        )
        total_weight = sum((w for _, w in selected_targets), _ZERO)
        cash_weight = _ONE - total_weight

    valuation_session = packet.scope.valuation_session
    allocation_identity = _shadow_uuid5(
        "low-turn-dual-trend-allocation",
        (
            LOW_TURN_DUAL_TREND_STRATEGY_ID,
            LOW_TURN_DUAL_TREND_EVIDENCE_STATUS,
            packet.signal_dataset_identity,
            signal_date.isoformat(),
            valuation_session.isoformat(),
            spy_above,
            qqq_above,
            safe_haven,
            canonical_decimal(reserve),
            tuple((sym, canonical_decimal(w)) for sym, w in selected_targets),
            canonical_decimal(cash_weight),
        ),
    )
    return LowTurnDualTrendAllocation(
        allocation_identity=allocation_identity,
        strategy_id=LOW_TURN_DUAL_TREND_STRATEGY_ID,
        evidence_status=LOW_TURN_DUAL_TREND_EVIDENCE_STATUS,
        signal_date=signal_date,
        valuation_session=valuation_session,
        spy_above_sma200=spy_above,
        qqq_above_sma200=qqq_above,
        safe_haven_symbol=safe_haven,
        sleeve_1_symbol=sleeve_1,
        sleeve_2_symbol=sleeve_2,
        selected_targets=selected_targets,
        cash_weight=cash_weight,
        withdrawal_reserve_fraction=reserve,
        signal_dataset_sha256=packet.signal_dataset_sha256,
        live_trading_approved=False,
    )


@dataclass(frozen=True, slots=True)
class StrategyKAllocation:
    """Deterministic Strategy K dual-sleeve allocation (shadow-only, unconfirmed)."""

    allocation_identity: str
    strategy_id: str
    evidence_status: str
    signal_date: date
    valuation_session: date
    qqq_above_sma200: bool
    spy_below_sma200: bool
    safe_haven_symbol: str
    sleeve_a_symbol: str
    sleeve_b_sectors: tuple[str, ...]
    sleeve_b_assignments: tuple[str, ...]
    bear_guard_triggered_count: int
    rank_buffer: int
    selected_targets: tuple[tuple[str, Decimal], ...]
    cash_weight: Decimal
    withdrawal_reserve_fraction: Decimal
    ranked_sector_scores: tuple[tuple[str, Decimal], ...]
    signal_dataset_sha256: str
    live_trading_approved: bool = False

    def __post_init__(self) -> None:
        try:
            UUID(self.allocation_identity)
        except (TypeError, ValueError):
            raise ShadowStrategyError(
                "allocation_identity must be a valid UUID"
            ) from None
        if self.strategy_id != STRATEGY_K_STRATEGY_ID:
            raise ShadowStrategyError(f"strategy_id must be {STRATEGY_K_STRATEGY_ID}")
        if self.evidence_status != STRATEGY_K_EVIDENCE_STATUS:
            raise ShadowStrategyError(
                f"evidence_status must be {STRATEGY_K_EVIDENCE_STATUS}"
            )
        if (
            type(self.signal_date) is not date
            or type(self.valuation_session) is not date
            or self.signal_date > self.valuation_session
        ):
            raise ShadowStrategyError("invalid signal_date / valuation_session")
        if self.safe_haven_symbol not in _SAFE_HAVEN_SYMBOLS:
            raise ShadowStrategyError("safe_haven_symbol must be SHY or IEF")
        if type(self.rank_buffer) is not int or self.rank_buffer < 0:
            raise ShadowStrategyError("rank_buffer must be a non-negative int")
        _validate_withdrawal_reserve_fraction(self.withdrawal_reserve_fraction)
        if (
            type(self.signal_dataset_sha256) is not str
            or _HEX64.fullmatch(self.signal_dataset_sha256) is None
        ):
            raise ShadowStrategyError("signal_dataset_sha256 must be 64 lowercase hex")
        if self.live_trading_approved is not False:
            raise ShadowStrategyError(
                "Strategy K allocation never grants live trading approval"
            )
        targets = tuple(self.selected_targets)
        with localcontext(_FIXED_DECIMAL_CONTEXT):
            total_weight = sum((w for _, w in targets), _ZERO)
            expected_cash = _ONE - total_weight
        if (
            type(self.cash_weight) is not Decimal
            or not self.cash_weight.is_finite()
            or self.cash_weight != expected_cash
        ):
            raise ShadowStrategyError("cash_weight must equal (1 - sum(weights))")
        object.__setattr__(self, "selected_targets", targets)
        object.__setattr__(self, "sleeve_b_sectors", tuple(self.sleeve_b_sectors))
        object.__setattr__(
            self, "sleeve_b_assignments", tuple(self.sleeve_b_assignments)
        )
        object.__setattr__(
            self, "ranked_sector_scores", tuple(self.ranked_sector_scores)
        )


def compute_strategy_k_allocation(
    packet: OperationalDualBasisPacket,
    *,
    current_holdings: tuple[str, ...] | frozenset[str] | set[str] = (),
    rank_buffer: int = 2,
    withdrawal_reserve_fraction: Decimal = _ZERO,
) -> StrategyKAllocation:
    """Compute deterministic Strategy K dual-sleeve allocation from signal_bars."""
    if type(packet) is not OperationalDualBasisPacket:
        raise ShadowStrategyError("packet must be an OperationalDualBasisPacket")
    if type(rank_buffer) is not int or rank_buffer < 0:
        raise ShadowStrategyError("rank_buffer must be a non-negative int")
    reserve = _validate_withdrawal_reserve_fraction(withdrawal_reserve_fraction)

    sessions = packet.scope.expected_signal_sessions
    signal_date = packet.scope.signal_date
    if signal_date not in sessions:
        raise ShadowStrategyError("signal_date is absent from packet signal sessions")
    signal_idx = sessions.index(signal_date)
    if signal_idx < RANK_LOOKBACK:
        raise ShadowStrategyError(
            f"Strategy K requires at least {RANK_LOOKBACK + 1} signal bars"
        )

    spy_series = _require_signal_series(packet.signal_bars, "SPY")
    qqq_series = _require_signal_series(packet.signal_bars, "QQQ")
    spy_close, spy_sma200 = _compute_sma(
        spy_series, end_idx=signal_idx, window=_SMA200_WINDOW
    )
    qqq_close, qqq_sma200 = _compute_sma(
        qqq_series, end_idx=signal_idx, window=_SMA200_WINDOW
    )
    safe_haven = _select_treasury_safe_haven(
        packet.signal_bars,
        safe_symbols=_SAFE_HAVEN_SYMBOLS,
        lookback_sessions=_SAFE_HAVEN_LOOKBACK,
        signal_idx=signal_idx,
    )

    qqq_above = qqq_close > qqq_sma200
    spy_below = spy_close < spy_sma200
    sleeve_a = "QQQ" if qqq_above else safe_haven

    ranked_sector_scores = _compute_subset_ranked_momentum(packet, STRATEGY_K_SECTORS)
    score_by_sector = dict(ranked_sector_scores)
    ranked_symbols = [sym for sym, _ in ranked_sector_scores]
    held_set = frozenset(current_holdings)

    if rank_buffer > 0 and held_set:
        buffer_zone = ranked_symbols[: 3 + rank_buffer]
        retained = [sym for sym in buffer_zone if sym in held_set][:3]
        fillers = [sym for sym in ranked_symbols if sym not in retained][
            : 3 - len(retained)
        ]
        chosen_set = set(retained) | set(fillers)
        sleeve_b_sectors = tuple(sym for sym in ranked_symbols if sym in chosen_set)
    else:
        sleeve_b_sectors = tuple(ranked_symbols[:3])

    sleeve_b_assignments_list: list[str] = []
    bear_guard_count = 0
    for sector in sleeve_b_sectors:
        if spy_below and score_by_sector[sector] < _ZERO:
            sleeve_b_assignments_list.append(safe_haven)
            bear_guard_count += 1
        else:
            sleeve_b_assignments_list.append(sector)
    sleeve_b_assignments = tuple(sleeve_b_assignments_list)

    # Accumulate exact rational sixths (Sleeve A = 3/6, each Sleeve B slot = 1/6)
    # so combined weights like 3/6 + 3/6 = 1 are exact in Decimal.
    sixths_by_symbol: dict[str, int] = {sleeve_a: 3}
    for sym in sleeve_b_assignments:
        sixths_by_symbol[sym] = sixths_by_symbol.get(sym, 0) + 1

    with localcontext(_FIXED_DECIMAL_CONTEXT):
        scale = _ONE - reserve
        scaled_items = [
            (sym, (Decimal(sixths) / _SIX) * scale)
            for sym, sixths in sixths_by_symbol.items()
            if sixths > 0 and scale > _ZERO
        ]
        selected_targets = tuple(
            sorted(
                scaled_items,
                key=lambda item: (-item[1], STRATEGY_K_UNIVERSE.index(item[0])),
            )
        )
        total_weight = sum((w for _, w in selected_targets), _ZERO)
        cash_weight = _ONE - total_weight

    valuation_session = packet.scope.valuation_session
    allocation_identity = _shadow_uuid5(
        "strategy-k-allocation",
        (
            STRATEGY_K_STRATEGY_ID,
            STRATEGY_K_EVIDENCE_STATUS,
            packet.signal_dataset_identity,
            signal_date.isoformat(),
            valuation_session.isoformat(),
            qqq_above,
            spy_below,
            safe_haven,
            rank_buffer,
            sleeve_b_sectors,
            sleeve_b_assignments,
            canonical_decimal(reserve),
            tuple((sym, canonical_decimal(w)) for sym, w in selected_targets),
            canonical_decimal(cash_weight),
            tuple((sym, canonical_decimal(val)) for sym, val in ranked_sector_scores),
        ),
    )
    return StrategyKAllocation(
        allocation_identity=allocation_identity,
        strategy_id=STRATEGY_K_STRATEGY_ID,
        evidence_status=STRATEGY_K_EVIDENCE_STATUS,
        signal_date=signal_date,
        valuation_session=valuation_session,
        qqq_above_sma200=qqq_above,
        spy_below_sma200=spy_below,
        safe_haven_symbol=safe_haven,
        sleeve_a_symbol=sleeve_a,
        sleeve_b_sectors=sleeve_b_sectors,
        sleeve_b_assignments=sleeve_b_assignments,
        bear_guard_triggered_count=bear_guard_count,
        rank_buffer=rank_buffer,
        selected_targets=selected_targets,
        cash_weight=cash_weight,
        withdrawal_reserve_fraction=reserve,
        ranked_sector_scores=ranked_sector_scores,
        signal_dataset_sha256=packet.signal_dataset_sha256,
        live_trading_approved=False,
    )


def _prepare_target_weights_shadow_inputs(
    *,
    shadow_snapshot: ShadowPortfolioSnapshot,
    packet: OperationalDualBasisPacket,
    admission: OperationalMarketInputAdmission,
    decision_at: datetime,
    policy: RiskPolicy,
    strategy_id: str,
    strategy_version: str,
    horizon: InvestmentHorizon,
    universe: tuple[str, ...],
    selected_targets: tuple[tuple[str, Decimal], ...],
    signal_scores: dict[str, Decimal],
    signal_date: date,
    strategy_label: str,
    limit_price_collar_bps: int = 0,
    allow_fractional_shares: bool = False,
    market_quotes: Sequence[MarketQuote] | None = None,
) -> tuple[
    RiskPolicy,
    datetime,
    MarketResearchInput,
    DecisionBatch,
]:
    if (
        type(limit_price_collar_bps) is not int
        or limit_price_collar_bps < 0
        or limit_price_collar_bps > _MAX_LIMIT_COLLAR_BPS
    ):
        raise ShadowStrategyError(
            f"limit_price_collar_bps must be an int from 0 to {_MAX_LIMIT_COLLAR_BPS}"
        )
    if not isinstance(allow_fractional_shares, bool):
        raise ShadowStrategyError("allow_fractional_shares must be a bool")
    validated_quotes = _validate_market_quotes(market_quotes)
    active_policy, observation, stamp, close_utc = _validate_shadow_preview_inputs(
        shadow_snapshot=shadow_snapshot,
        packet=packet,
        admission=admission,
        decision_at=decision_at,
        policy=policy,
    )
    active_universe = tuple(item.symbol for item in packet.signal_bars)
    for required_sym in universe:
        if required_sym not in active_universe:
            raise ShadowStrategyError(
                f"packet missing required symbol {required_sym} for {strategy_id}"
            )
    raw_closes, quotes = _extract_raw_quotes(
        packet, admission, close_utc, universe=active_universe
    )
    raw_closes, quotes, live_quoted_symbols = _apply_market_quote_overrides(
        raw_closes,
        quotes,
        validated_quotes,
        close_utc=close_utc,
        decision_at=stamp,
    )

    selected_weight_by_symbol = dict(selected_targets)
    selected_label = ",".join(sym for sym, _ in selected_targets) or CASH
    sig_date_iso = signal_date.isoformat()
    market_signals = tuple(
        MarketSignal(
            symbol=Symbol(symbol),
            score=signal_scores.get(symbol, _ZERO),
            rationale=(
                f"{strategy_label} signal as of {sig_date_iso} "
                f"(selected={selected_label}); unconfirmed shadow preview only."
            ),
            evidence_available=True,
        )
        for symbol in active_universe
    )
    research_observed_at = (
        max(
            admission.as_of_utc,
            *(
                quote.observed_at
                for quote in quotes
                if quote.symbol.value in live_quoted_symbols
            ),
        )
        if live_quoted_symbols
        else admission.as_of_utc
    )
    research = MarketResearchInput(
        portfolio_snapshot_id=observation.snapshot_id,
        observed_at=research_observed_at,
        quotes=quotes,
        signals=market_signals,
        provider_id=SHADOW_SOURCE_KIND,
        provider_version=strategy_version,
        evidence_available=True,
    )

    held_qty = {pos.symbol.value: pos.quantity for pos in observation.positions}
    non_target_held = any(
        held_qty.get(sym, _ZERO) > _ZERO
        for sym in active_universe
        if sym not in selected_weight_by_symbol
    )

    equity = observation.locally_computed_equity
    cash = observation.cash
    bp = observation.buying_power
    unlev_bp = observation.unleveraged_buying_power
    if (
        equity is not None
        and equity > _ZERO
        and cash is not None
        and cash > _ZERO
        and bp is not None
        and bp > _ZERO
        and unlev_bp is not None
        and unlev_bp > _ZERO
    ):
        available_cash = min(cash, bp, unlev_bp)
        reserve = decimal_multiply(equity, active_policy.minimum_cash_reserve_weight)
        remaining_buy_budget = max(
            _ZERO, decimal_sum([available_cash, decimal_negate(reserve)])
        )
    else:
        remaining_buy_budget = _ZERO

    running_exposure = decimal_sum(
        [
            item.market_value
            for item in observation.positions
            if item.market_value is not None and item.quantity > _ZERO
        ]
    )

    sizing_fn = (
        _bounded_fractional_share_buy_qty
        if allow_fractional_shares
        else _bounded_whole_share_buy_qty
    )
    planned_buys: dict[str, Decimal] = {}
    planned_topups: dict[str, tuple[Decimal, Decimal]] = {}
    planned_trims: dict[str, tuple[Decimal, Decimal]] = {}
    for sym, target_weight in selected_targets:
        if equity is None or equity <= _ZERO:
            continue
        current = held_qty.get(sym, _ZERO)
        effective_target_weight = min(
            target_weight, active_policy.maximum_position_weight
        )
        if current <= _ZERO:
            buy_qty, gross, outflow = sizing_fn(
                equity=equity,
                price=raw_closes[sym],
                policy=active_policy,
                max_pos_weight=effective_target_weight,
                remaining_buy_budget=remaining_buy_budget,
                running_exposure=running_exposure,
                limit_price_collar_bps=limit_price_collar_bps,
            )
            planned_buys[sym] = buy_qty
            if buy_qty > _ZERO:
                remaining_buy_budget = max(
                    _ZERO, decimal_sum([remaining_buy_budget, decimal_negate(outflow)])
                )
                running_exposure = decimal_sum([running_exposure, gross])
            continue

        price = raw_closes[sym]
        current_value = decimal_multiply(current, price)
        target_value = decimal_multiply(equity, effective_target_weight)
        with localcontext(_FIXED_DECIMAL_CONTEXT):
            weight_delta = (target_value - current_value) / equity
        if weight_delta > _ZERO and remaining_buy_budget > _ZERO:
            delta_qty, gross, outflow = sizing_fn(
                equity=equity,
                price=price,
                policy=active_policy,
                max_pos_weight=weight_delta,
                remaining_buy_budget=remaining_buy_budget,
                running_exposure=running_exposure,
                limit_price_collar_bps=limit_price_collar_bps,
            )
            if delta_qty > _ZERO:
                planned_topups[sym] = (
                    decimal_sum([current, delta_qty]),
                    weight_delta,
                )
                remaining_buy_budget = max(
                    _ZERO, decimal_sum([remaining_buy_budget, decimal_negate(outflow)])
                )
                running_exposure = decimal_sum([running_exposure, gross])
        elif decimal_negate(weight_delta) > _TARGET_DRIFT_DEADBAND_WEIGHT:
            excess_value = decimal_sum([current_value, decimal_negate(target_value)])
            with localcontext(_FIXED_DECIMAL_CONTEXT):
                raw_trim = excess_value / price
                if allow_fractional_shares:
                    trim_qty = raw_trim.quantize(Decimal("0.000001"))
                else:
                    trim_qty = Decimal(int(raw_trim))
            if (
                trim_qty > _ZERO
                and trim_qty < current
                and decimal_multiply(trim_qty, price) >= _MIN_FRACTIONAL_ORDER_NOTIONAL
            ):
                planned_trims[sym] = (
                    decimal_sum([current, decimal_negate(trim_qty)]),
                    decimal_negate(weight_delta),
                )

    base_diag = RecommendationDiagnostic(
        code="EXPLORATORY_UNCONFIRMED_SHADOW_ONLY",
        message=(
            f"{strategy_label} shadow preview without confirmation evidence; "
            "no order dispatch authority."
        ),
        kind=RecommendationDiagnosticKind.PROVIDER_LIMITATION,
    )

    recommendations: list[Recommendation] = []
    for symbol in active_universe:
        current = held_qty.get(symbol, _ZERO)
        diagnostics: list[RecommendationDiagnostic] = [base_diag]
        price_source_note = (
            "priced from live quote"
            if symbol in live_quoted_symbols
            else "priced from valuation close"
        )
        action: Action
        target_qty: Decimal | None

        if symbol not in selected_weight_by_symbol:
            if current > _ZERO:
                action = Action.SELL
                target_qty = _ZERO
                rationale = (
                    f"{strategy_label} ({sig_date_iso}) selected {selected_label}; "
                    f"shadow exit preview for non-target {symbol} "
                    f"({price_source_note})."
                )
            else:
                action = Action.HOLD
                target_qty = None
                rationale = (
                    f"{strategy_label} ({sig_date_iso}) selected {selected_label}; "
                    f"hold flat on {symbol}."
                )
        elif symbol in planned_topups:
            new_target_qty, shortfall_weight = planned_topups[symbol]
            action = (
                Action.REBALANCE if (non_target_held or planned_trims) else Action.BUY
            )
            target_qty = new_target_qty
            target_weight = selected_weight_by_symbol[symbol]
            share_unit = "share(s)" if allow_fractional_shares else "whole share(s)"
            rationale = (
                f"{strategy_label} ({sig_date_iso}) tops up {symbol} from "
                f"{_display_decimal(current)} to {_display_decimal(new_target_qty)} "
                f"{share_unit} toward target weight {_display_weight(target_weight)} "
                f"(underweight by {_display_weight(shortfall_weight)}; "
                f"{price_source_note})."
            )
        elif symbol in planned_trims:
            new_target_qty, excess_weight = planned_trims[symbol]
            action = Action.REDUCE
            target_qty = new_target_qty
            target_weight = selected_weight_by_symbol[symbol]
            share_unit = "share(s)" if allow_fractional_shares else "whole share(s)"
            rationale = (
                f"{strategy_label} ({sig_date_iso}) trims {symbol} from "
                f"{_display_decimal(current)} to {_display_decimal(new_target_qty)} "
                f"{share_unit} toward target weight {_display_weight(target_weight)} "
                f"(overweight by {_display_weight(excess_weight)}; "
                f"{price_source_note})."
            )
        elif current > _ZERO:
            action = Action.HOLD
            target_qty = None
            rationale = (
                f"{strategy_label} ({sig_date_iso}) retains {symbol}; already holding "
                f"{_display_decimal(current)} share(s)."
            )
        else:
            computed_qty = planned_buys.get(symbol, _ZERO)
            if computed_qty > _ZERO:
                action = Action.REBALANCE if non_target_held else Action.BUY
                target_qty = computed_qty
                target_weight = selected_weight_by_symbol[symbol]
                share_unit = "share(s)" if allow_fractional_shares else "whole share(s)"
                rationale = (
                    f"{strategy_label} ({sig_date_iso}) selected {symbol} at target "
                    f"weight {_display_weight(target_weight)}; shadow preview for "
                    f"{_display_decimal(computed_qty)} {share_unit} within "
                    f"cumulative budget and exposure limits ({price_source_note})."
                )
            else:
                action = Action.HOLD
                target_qty = None
                if allow_fractional_shares:
                    diagnostics.append(
                        RecommendationDiagnostic(
                            code="INSUFFICIENT_FRACTIONAL_SHARE_BUDGET",
                            message=(
                                "Fractional-share allocation capped by cumulative "
                                "budget, exposure headroom, minimum notional, and "
                                "RiskPolicy yielded zero shares."
                            ),
                            kind=RecommendationDiagnosticKind.RISK_CONTEXT,
                        )
                    )
                    rationale = (
                        f"{strategy_label} ({sig_date_iso}) selected {symbol}, but "
                        "zero fractional shares fit active "
                        "budget/exposure/minimum-notional caps."
                    )
                else:
                    diagnostics.append(
                        RecommendationDiagnostic(
                            code="INSUFFICIENT_WHOLE_SHARE_BUDGET",
                            message=(
                                "Whole-share allocation capped by cumulative budget, "
                                "exposure headroom, and RiskPolicy yielded zero shares."
                            ),
                            kind=RecommendationDiagnosticKind.RISK_CONTEXT,
                        )
                    )
                    rationale = (
                        f"{strategy_label} ({sig_date_iso}) selected {symbol}, but "
                        "zero whole shares fit active budget/exposure caps."
                    )

        recommendations.append(
            Recommendation(
                symbol=Symbol(symbol),
                action=action,
                portfolio_snapshot_id=observation.snapshot_id,
                account_fingerprint=observation.account_fingerprint,
                research_input_id=research.research_input_id,
                strategy_id=strategy_id,
                strategy_version=strategy_version,
                decision_at=stamp,
                investment_horizon=horizon,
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
        strategy_id=strategy_id,
        strategy_version=strategy_version,
        decision_at=stamp,
        recommendations=tuple(recommendations),
        unavailable=(),
    )
    return active_policy, stamp, research, batch


def _validate_packet_and_admission(
    packet: OperationalDualBasisPacket,
    admission: OperationalMarketInputAdmission,
) -> None:
    if type(packet) is not OperationalDualBasisPacket:
        raise ShadowStrategyError("packet must be OperationalDualBasisPacket")
    if type(admission) is not OperationalMarketInputAdmission:
        raise ShadowStrategyError("admission must be OperationalMarketInputAdmission")
    if admission.shadow_market_inputs_admitted is not True:
        raise ShadowStrategyError("market inputs are not shadow-admitted")
    if admission.live_trading_approved is not False:
        raise ShadowStrategyError("market admission cannot approve live trading")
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
            "admission does not match packet identities or digests"
        )


def build_low_turn_dual_trend_shadow_preview(
    *,
    shadow_snapshot: ShadowPortfolioSnapshot,
    packet: OperationalDualBasisPacket,
    admission: OperationalMarketInputAdmission,
    decision_at: datetime,
    policy: RiskPolicy | None = None,
    withdrawal_reserve_fraction: Decimal = _ZERO,
    limit_price_collar_bps: int = 0,
    allow_fractional_shares: bool = False,
    market_quotes: Sequence[MarketQuote] | None = None,
) -> tuple[ShadowRiskPreview, ShadowStrategyLineage]:
    """Evaluate Low-Turn Dual Trend on an admitted packet and shadow snapshot."""
    reserve = _validate_withdrawal_reserve_fraction(withdrawal_reserve_fraction)
    active_policy = (
        low_turn_dual_trend_risk_policy(reserve) if policy is None else policy
    )
    allocation = compute_low_turn_dual_trend_allocation(
        packet,
        withdrawal_reserve_fraction=reserve,
    )
    weight_scores = dict(allocation.selected_targets)
    active_policy, stamp, research, batch = _prepare_target_weights_shadow_inputs(
        shadow_snapshot=shadow_snapshot,
        packet=packet,
        admission=admission,
        decision_at=decision_at,
        policy=active_policy,
        strategy_id=LOW_TURN_DUAL_TREND_STRATEGY_ID,
        strategy_version=LOW_TURN_DUAL_TREND_STRATEGY_VERSION,
        horizon=_LOW_TURN_DUAL_TREND_HORIZON,
        universe=LOW_TURN_DUAL_TREND_UNIVERSE,
        selected_targets=allocation.selected_targets,
        signal_scores=weight_scores,
        signal_date=allocation.signal_date,
        strategy_label="Low-Turn Dual Trend",
        limit_price_collar_bps=limit_price_collar_bps,
        allow_fractional_shares=allow_fractional_shares,
        market_quotes=market_quotes,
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

    target_symbol = ",".join(sym for sym, _ in allocation.selected_targets) or CASH
    ranked_weights = tuple(
        (sym, canonical_decimal(weight_scores.get(sym, _ZERO)))
        for sym in LOW_TURN_DUAL_TREND_UNIVERSE
    )
    lineage = ShadowStrategyLineage(
        status=SHADOW_LINEAGE_STATUS,
        evidence_status=LOW_TURN_DUAL_TREND_EVIDENCE_STATUS,
        source_kind=SHADOW_SOURCE_KIND,
        strategy_id=LOW_TURN_DUAL_TREND_STRATEGY_ID,
        source_replay_id="UNCONFIRMED_EXPLORATORY",
        target_symbol=target_symbol,
        signal_date=allocation.signal_date.isoformat(),
        effective_session=allocation.valuation_session.isoformat(),
        market_input_binding_id=admission.manifest_identity,
        market_input_session=allocation.valuation_session.isoformat(),
        sizing_policy=(
            LOW_TURN_DUAL_TREND_SIZING_POLICY.replace(
                "whole-share target", "fractional-share target"
            )
            if allow_fractional_shares
            else LOW_TURN_DUAL_TREND_SIZING_POLICY
        ),
        order_authority=False,
        production_status=SHADOW_PRODUCTION_STATUS,
        ranked_scores=ranked_weights,
        confirmation_report_id=None,
        confirmation_classification=LOW_TURN_DUAL_TREND_CONFIRMATION_CLASSIFICATION,
        research_snapshot_id=str(research.research_input_id),
        decision_batch_id=str(batch.decision_batch_id),
        shadow_preview_id=preview.preview_id,
    )
    return preview, lineage


class LowTurnDualTrendShadowStrategyPipeline:
    """Thin callable wrapper holding Low-Turn Dual Trend shadow inputs."""

    __slots__ = (
        "_packet",
        "_admission",
        "_policy",
        "_withdrawal_reserve_fraction",
        "_limit_price_collar_bps",
        "_allow_fractional_shares",
        "_market_quotes",
    )

    def __init__(
        self,
        packet: OperationalDualBasisPacket,
        admission: OperationalMarketInputAdmission,
        policy: RiskPolicy | None = None,
        *,
        withdrawal_reserve_fraction: Decimal = _ZERO,
        limit_price_collar_bps: int = 0,
        allow_fractional_shares: bool = False,
        market_quotes: Sequence[MarketQuote] | None = None,
    ) -> None:
        _validate_packet_and_admission(packet, admission)
        reserve = _validate_withdrawal_reserve_fraction(withdrawal_reserve_fraction)
        active_policy = (
            low_turn_dual_trend_risk_policy(reserve) if policy is None else policy
        )
        if type(active_policy) is not RiskPolicy:
            raise ShadowStrategyError("policy must be RiskPolicy or None")
        if (
            type(limit_price_collar_bps) is not int
            or limit_price_collar_bps < 0
            or limit_price_collar_bps > _MAX_LIMIT_COLLAR_BPS
        ):
            raise ShadowStrategyError(
                f"limit_price_collar_bps must be an int from 0 to "
                f"{_MAX_LIMIT_COLLAR_BPS}"
            )
        if not isinstance(allow_fractional_shares, bool):
            raise ShadowStrategyError("allow_fractional_shares must be a bool")
        validated_quotes = _validate_market_quotes(market_quotes)
        self._packet = packet
        self._admission = admission
        self._policy = active_policy
        self._withdrawal_reserve_fraction = reserve
        self._limit_price_collar_bps = limit_price_collar_bps
        self._allow_fractional_shares = allow_fractional_shares
        self._market_quotes = validated_quotes

    @property
    def packet(self) -> OperationalDualBasisPacket:
        return self._packet

    @property
    def admission(self) -> OperationalMarketInputAdmission:
        return self._admission

    @property
    def policy(self) -> RiskPolicy:
        return self._policy

    @property
    def withdrawal_reserve_fraction(self) -> Decimal:
        return self._withdrawal_reserve_fraction

    @property
    def limit_price_collar_bps(self) -> int:
        return self._limit_price_collar_bps

    @property
    def allow_fractional_shares(self) -> bool:
        return self._allow_fractional_shares

    @property
    def market_quotes(self) -> tuple[MarketQuote, ...] | None:
        return self._market_quotes

    def preview(
        self,
        shadow_snapshot: ShadowPortfolioSnapshot,
        *,
        decision_at: datetime,
    ) -> tuple[ShadowRiskPreview, ShadowStrategyLineage]:
        return build_low_turn_dual_trend_shadow_preview(
            shadow_snapshot=shadow_snapshot,
            packet=self._packet,
            admission=self._admission,
            decision_at=decision_at,
            policy=self._policy,
            withdrawal_reserve_fraction=self._withdrawal_reserve_fraction,
            limit_price_collar_bps=self._limit_price_collar_bps,
            allow_fractional_shares=self._allow_fractional_shares,
            market_quotes=self._market_quotes,
        )

    def __call__(
        self,
        shadow_snapshot: ShadowPortfolioSnapshot,
        *,
        decision_at: datetime,
    ) -> tuple[ShadowRiskPreview, ShadowStrategyLineage]:
        return self.preview(shadow_snapshot, decision_at=decision_at)


class LowTurnDualTrendShadowEvaluationPipeline:
    """Adapter exposing LowTurnDualTrendShadowStrategyPipeline as EvaluationPipeline."""

    __slots__ = ("_shadow_pipeline", "_account_binding", "_attestation")

    def __init__(
        self,
        shadow_pipeline: LowTurnDualTrendShadowStrategyPipeline,
        *,
        account_binding: AccountBinding,
        attestation: ShadowObservationAttestation | None = None,
    ) -> None:
        if type(shadow_pipeline) is not LowTurnDualTrendShadowStrategyPipeline:
            raise ShadowStrategyError(
                "shadow_pipeline must be LowTurnDualTrendShadowStrategyPipeline"
            )
        if not isinstance(account_binding, AccountBinding):
            raise ShadowStrategyError("account_binding must be AccountBinding")
        active_attestation = (
            q6_accepted_account_scope_attestation()
            if attestation is None
            else attestation
        )
        if type(active_attestation) is not ShadowObservationAttestation:
            raise ShadowStrategyError(
                "attestation must be ShadowObservationAttestation or None"
            )
        if account_binding.fingerprint != active_attestation.account_fingerprint:
            raise ShadowStrategyError(
                "account_binding does not match attestation account_fingerprint"
            )
        self._shadow_pipeline = shadow_pipeline
        self._account_binding = account_binding
        self._attestation = active_attestation

    @property
    def shadow_pipeline(self) -> LowTurnDualTrendShadowStrategyPipeline:
        return self._shadow_pipeline

    @property
    def account_binding(self) -> AccountBinding:
        return self._account_binding

    @property
    def attestation(self) -> ShadowObservationAttestation:
        return self._attestation

    def __call__(
        self, observation: PortfolioObservation, *, decision_at: datetime
    ) -> PipelineEvaluation:
        shadow_snapshot = adopt_shadow_observation(
            observation,
            self._account_binding,
            attestation=self._attestation,
            as_of=decision_at,
            maximum_observation_age=self._shadow_pipeline.policy.maximum_observation_age,
            allow_live_positions=True,
        )
        preview, lineage = self._shadow_pipeline.preview(
            shadow_snapshot,
            decision_at=decision_at,
        )
        allocation = compute_low_turn_dual_trend_allocation(
            self._shadow_pipeline.packet,
            withdrawal_reserve_fraction=self._shadow_pipeline.withdrawal_reserve_fraction,
        )
        _, _, research, batch = _prepare_target_weights_shadow_inputs(
            shadow_snapshot=shadow_snapshot,
            packet=self._shadow_pipeline.packet,
            admission=self._shadow_pipeline.admission,
            decision_at=decision_at,
            policy=self._shadow_pipeline.policy,
            strategy_id=LOW_TURN_DUAL_TREND_STRATEGY_ID,
            strategy_version=LOW_TURN_DUAL_TREND_STRATEGY_VERSION,
            horizon=_LOW_TURN_DUAL_TREND_HORIZON,
            universe=LOW_TURN_DUAL_TREND_UNIVERSE,
            selected_targets=allocation.selected_targets,
            signal_scores=dict(allocation.selected_targets),
            signal_date=allocation.signal_date,
            strategy_label="Low-Turn Dual Trend",
            limit_price_collar_bps=self._shadow_pipeline.limit_price_collar_bps,
            allow_fractional_shares=self._shadow_pipeline.allow_fractional_shares,
            market_quotes=self._shadow_pipeline.market_quotes,
        )
        return _shadow_preview_to_pipeline_evaluation(
            observation=observation,
            preview=preview,
            lineage=lineage,
            research=research,
            batch=batch,
            policy=self._shadow_pipeline.policy,
            decision_at=decision_at,
            strategy_version=LOW_TURN_DUAL_TREND_STRATEGY_VERSION,
            packet=self._shadow_pipeline.packet,
        )


def build_strategy_k_shadow_preview(
    *,
    shadow_snapshot: ShadowPortfolioSnapshot,
    packet: OperationalDualBasisPacket,
    admission: OperationalMarketInputAdmission,
    decision_at: datetime,
    policy: RiskPolicy | None = None,
    rank_buffer: int = 2,
    withdrawal_reserve_fraction: Decimal = _ZERO,
    limit_price_collar_bps: int = 0,
    allow_fractional_shares: bool = False,
    market_quotes: Sequence[MarketQuote] | None = None,
) -> tuple[ShadowRiskPreview, ShadowStrategyLineage]:
    """Evaluate Strategy K on an admitted packet and shadow snapshot."""
    reserve = _validate_withdrawal_reserve_fraction(withdrawal_reserve_fraction)
    active_policy = strategy_k_risk_policy(reserve) if policy is None else policy
    if type(shadow_snapshot) is not ShadowPortfolioSnapshot:
        raise ShadowStrategyError("shadow_snapshot must be ShadowPortfolioSnapshot")
    held_positive = tuple(
        pos.symbol.value
        for pos in shadow_snapshot.observation.positions
        if pos.quantity > _ZERO
    )
    allocation = compute_strategy_k_allocation(
        packet,
        current_holdings=held_positive,
        rank_buffer=rank_buffer,
        withdrawal_reserve_fraction=reserve,
    )
    signal_scores = dict(allocation.ranked_sector_scores)
    for sym, weight in allocation.selected_targets:
        signal_scores.setdefault(sym, weight)
    active_policy, stamp, research, batch = _prepare_target_weights_shadow_inputs(
        shadow_snapshot=shadow_snapshot,
        packet=packet,
        admission=admission,
        decision_at=decision_at,
        policy=active_policy,
        strategy_id=STRATEGY_K_STRATEGY_ID,
        strategy_version=STRATEGY_K_STRATEGY_VERSION,
        horizon=_STRATEGY_K_HORIZON,
        universe=STRATEGY_K_UNIVERSE,
        selected_targets=allocation.selected_targets,
        signal_scores=signal_scores,
        signal_date=allocation.signal_date,
        strategy_label="Strategy K Dual-Sleeve",
        limit_price_collar_bps=limit_price_collar_bps,
        allow_fractional_shares=allow_fractional_shares,
        market_quotes=market_quotes,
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

    target_symbol = ",".join(sym for sym, _ in allocation.selected_targets) or CASH
    lineage = ShadowStrategyLineage(
        status=SHADOW_LINEAGE_STATUS,
        evidence_status=STRATEGY_K_EVIDENCE_STATUS,
        source_kind=SHADOW_SOURCE_KIND,
        strategy_id=STRATEGY_K_STRATEGY_ID,
        source_replay_id="UNCONFIRMED_EXPLORATORY",
        target_symbol=target_symbol,
        signal_date=allocation.signal_date.isoformat(),
        effective_session=allocation.valuation_session.isoformat(),
        market_input_binding_id=admission.manifest_identity,
        market_input_session=allocation.valuation_session.isoformat(),
        sizing_policy=(
            STRATEGY_K_SIZING_POLICY.replace(
                "whole-share target", "fractional-share target"
            )
            if allow_fractional_shares
            else STRATEGY_K_SIZING_POLICY
        ),
        order_authority=False,
        production_status=SHADOW_PRODUCTION_STATUS,
        ranked_scores=tuple(
            (sym, canonical_decimal(val))
            for sym, val in allocation.ranked_sector_scores
        ),
        confirmation_report_id=None,
        confirmation_classification=STRATEGY_K_CONFIRMATION_CLASSIFICATION,
        research_snapshot_id=str(research.research_input_id),
        decision_batch_id=str(batch.decision_batch_id),
        shadow_preview_id=preview.preview_id,
    )
    return preview, lineage


class StrategyKShadowStrategyPipeline:
    """Thin callable wrapper holding Strategy K shadow inputs."""

    __slots__ = (
        "_packet",
        "_admission",
        "_policy",
        "_rank_buffer",
        "_withdrawal_reserve_fraction",
        "_limit_price_collar_bps",
        "_allow_fractional_shares",
        "_market_quotes",
    )

    def __init__(
        self,
        packet: OperationalDualBasisPacket,
        admission: OperationalMarketInputAdmission,
        policy: RiskPolicy | None = None,
        *,
        rank_buffer: int = 2,
        withdrawal_reserve_fraction: Decimal = _ZERO,
        limit_price_collar_bps: int = 0,
        allow_fractional_shares: bool = False,
        market_quotes: Sequence[MarketQuote] | None = None,
    ) -> None:
        _validate_packet_and_admission(packet, admission)
        reserve = _validate_withdrawal_reserve_fraction(withdrawal_reserve_fraction)
        active_policy = strategy_k_risk_policy(reserve) if policy is None else policy
        if type(active_policy) is not RiskPolicy:
            raise ShadowStrategyError("policy must be RiskPolicy or None")
        if type(rank_buffer) is not int or rank_buffer < 0:
            raise ShadowStrategyError("rank_buffer must be a non-negative int")
        if (
            type(limit_price_collar_bps) is not int
            or limit_price_collar_bps < 0
            or limit_price_collar_bps > _MAX_LIMIT_COLLAR_BPS
        ):
            raise ShadowStrategyError(
                f"limit_price_collar_bps must be an int from 0 to "
                f"{_MAX_LIMIT_COLLAR_BPS}"
            )
        if not isinstance(allow_fractional_shares, bool):
            raise ShadowStrategyError("allow_fractional_shares must be a bool")
        validated_quotes = _validate_market_quotes(market_quotes)
        self._packet = packet
        self._admission = admission
        self._policy = active_policy
        self._rank_buffer = rank_buffer
        self._withdrawal_reserve_fraction = reserve
        self._limit_price_collar_bps = limit_price_collar_bps
        self._allow_fractional_shares = allow_fractional_shares
        self._market_quotes = validated_quotes

    @property
    def packet(self) -> OperationalDualBasisPacket:
        return self._packet

    @property
    def admission(self) -> OperationalMarketInputAdmission:
        return self._admission

    @property
    def policy(self) -> RiskPolicy:
        return self._policy

    @property
    def rank_buffer(self) -> int:
        return self._rank_buffer

    @property
    def withdrawal_reserve_fraction(self) -> Decimal:
        return self._withdrawal_reserve_fraction

    @property
    def limit_price_collar_bps(self) -> int:
        return self._limit_price_collar_bps

    @property
    def allow_fractional_shares(self) -> bool:
        return self._allow_fractional_shares

    @property
    def market_quotes(self) -> tuple[MarketQuote, ...] | None:
        return self._market_quotes

    def preview(
        self,
        shadow_snapshot: ShadowPortfolioSnapshot,
        *,
        decision_at: datetime,
    ) -> tuple[ShadowRiskPreview, ShadowStrategyLineage]:
        return build_strategy_k_shadow_preview(
            shadow_snapshot=shadow_snapshot,
            packet=self._packet,
            admission=self._admission,
            decision_at=decision_at,
            policy=self._policy,
            rank_buffer=self._rank_buffer,
            withdrawal_reserve_fraction=self._withdrawal_reserve_fraction,
            limit_price_collar_bps=self._limit_price_collar_bps,
            allow_fractional_shares=self._allow_fractional_shares,
            market_quotes=self._market_quotes,
        )

    def __call__(
        self,
        shadow_snapshot: ShadowPortfolioSnapshot,
        *,
        decision_at: datetime,
    ) -> tuple[ShadowRiskPreview, ShadowStrategyLineage]:
        return self.preview(shadow_snapshot, decision_at=decision_at)


class StrategyKShadowEvaluationPipeline:
    """Adapter exposing StrategyKShadowStrategyPipeline as PM EvaluationPipeline."""

    __slots__ = ("_shadow_pipeline", "_account_binding", "_attestation")

    def __init__(
        self,
        shadow_pipeline: StrategyKShadowStrategyPipeline,
        *,
        account_binding: AccountBinding,
        attestation: ShadowObservationAttestation | None = None,
    ) -> None:
        if type(shadow_pipeline) is not StrategyKShadowStrategyPipeline:
            raise ShadowStrategyError(
                "shadow_pipeline must be StrategyKShadowStrategyPipeline"
            )
        if not isinstance(account_binding, AccountBinding):
            raise ShadowStrategyError("account_binding must be AccountBinding")
        active_attestation = (
            q6_accepted_account_scope_attestation()
            if attestation is None
            else attestation
        )
        if type(active_attestation) is not ShadowObservationAttestation:
            raise ShadowStrategyError(
                "attestation must be ShadowObservationAttestation or None"
            )
        if account_binding.fingerprint != active_attestation.account_fingerprint:
            raise ShadowStrategyError(
                "account_binding does not match attestation account_fingerprint"
            )
        self._shadow_pipeline = shadow_pipeline
        self._account_binding = account_binding
        self._attestation = active_attestation

    @property
    def shadow_pipeline(self) -> StrategyKShadowStrategyPipeline:
        return self._shadow_pipeline

    @property
    def account_binding(self) -> AccountBinding:
        return self._account_binding

    @property
    def attestation(self) -> ShadowObservationAttestation:
        return self._attestation

    def __call__(
        self, observation: PortfolioObservation, *, decision_at: datetime
    ) -> PipelineEvaluation:
        shadow_snapshot = adopt_shadow_observation(
            observation,
            self._account_binding,
            attestation=self._attestation,
            as_of=decision_at,
            maximum_observation_age=self._shadow_pipeline.policy.maximum_observation_age,
            allow_live_positions=True,
        )
        preview, lineage = self._shadow_pipeline.preview(
            shadow_snapshot,
            decision_at=decision_at,
        )
        held_positive = tuple(
            pos.symbol.value for pos in observation.positions if pos.quantity > _ZERO
        )
        allocation = compute_strategy_k_allocation(
            self._shadow_pipeline.packet,
            current_holdings=held_positive,
            rank_buffer=self._shadow_pipeline.rank_buffer,
            withdrawal_reserve_fraction=self._shadow_pipeline.withdrawal_reserve_fraction,
        )
        signal_scores = dict(allocation.ranked_sector_scores)
        for sym, weight in allocation.selected_targets:
            signal_scores.setdefault(sym, weight)
        _, _, research, batch = _prepare_target_weights_shadow_inputs(
            shadow_snapshot=shadow_snapshot,
            packet=self._shadow_pipeline.packet,
            admission=self._shadow_pipeline.admission,
            decision_at=decision_at,
            policy=self._shadow_pipeline.policy,
            strategy_id=STRATEGY_K_STRATEGY_ID,
            strategy_version=STRATEGY_K_STRATEGY_VERSION,
            horizon=_STRATEGY_K_HORIZON,
            universe=STRATEGY_K_UNIVERSE,
            selected_targets=allocation.selected_targets,
            signal_scores=signal_scores,
            signal_date=allocation.signal_date,
            strategy_label="Strategy K Dual-Sleeve",
            limit_price_collar_bps=self._shadow_pipeline.limit_price_collar_bps,
            allow_fractional_shares=self._shadow_pipeline.allow_fractional_shares,
            market_quotes=self._shadow_pipeline.market_quotes,
        )
        return _shadow_preview_to_pipeline_evaluation(
            observation=observation,
            preview=preview,
            lineage=lineage,
            research=research,
            batch=batch,
            policy=self._shadow_pipeline.policy,
            decision_at=decision_at,
            strategy_version=STRATEGY_K_STRATEGY_VERSION,
            packet=self._shadow_pipeline.packet,
        )


__all__ = [
    "BALANCED_TOP3_CONFIRMATION_CLASSIFICATION",
    "BALANCED_TOP3_EVIDENCE_STATUS",
    "BALANCED_TOP3_SIZING_POLICY",
    "BALANCED_TOP3_STRATEGY_ID",
    "BALANCED_TOP3_STRATEGY_VERSION",
    "CONFIRMATION_CLASSIFICATION_REQUIRED",
    "LOW_TURN_DUAL_TREND_CONFIRMATION_CLASSIFICATION",
    "LOW_TURN_DUAL_TREND_EVIDENCE_STATUS",
    "LOW_TURN_DUAL_TREND_SIZING_POLICY",
    "LOW_TURN_DUAL_TREND_STRATEGY_ID",
    "LOW_TURN_DUAL_TREND_STRATEGY_VERSION",
    "LOW_TURN_DUAL_TREND_UNIVERSE",
    "SHADOW_EVIDENCE_STATUS",
    "SHADOW_LINEAGE_SCHEMA",
    "SHADOW_LINEAGE_STATUS",
    "SHADOW_PRODUCTION_STATUS",
    "SHADOW_SIZING_POLICY",
    "SHADOW_SOURCE_KIND",
    "SHADOW_STRATEGY_VERSION",
    "STRATEGY_K_CONFIRMATION_CLASSIFICATION",
    "STRATEGY_K_EVIDENCE_STATUS",
    "STRATEGY_K_SECTORS",
    "STRATEGY_K_SIZING_POLICY",
    "STRATEGY_K_STRATEGY_ID",
    "STRATEGY_K_STRATEGY_VERSION",
    "STRATEGY_K_UNIVERSE",
    "A149ShadowEvaluationPipeline",
    "A149ShadowSignal",
    "A149ShadowStrategyEligibility",
    "A149ShadowStrategyPipeline",
    "BalancedShadowAllocation",
    "BalancedTop3ShadowEvaluationPipeline",
    "BalancedTop3ShadowStrategyPipeline",
    "ConfirmedCandidateReference",
    "LowTurnDualTrendAllocation",
    "LowTurnDualTrendShadowEvaluationPipeline",
    "LowTurnDualTrendShadowStrategyPipeline",
    "ShadowStrategyError",
    "ShadowStrategyLineage",
    "StrategyKAllocation",
    "StrategyKShadowEvaluationPipeline",
    "StrategyKShadowStrategyPipeline",
    "build_a149_shadow_preview",
    "build_balanced_top3_shadow_preview",
    "build_low_turn_dual_trend_shadow_preview",
    "build_strategy_k_shadow_preview",
    "compute_a149_shadow_signal",
    "compute_balanced_top3_shadow_allocation",
    "compute_low_turn_dual_trend_allocation",
    "compute_strategy_k_allocation",
    "low_turn_dual_trend_risk_policy",
    "q2_confirmed_a149_reference",
    "strategy_k_risk_policy",
]
