"""Tiered live graduation policy, drawdown circuit breaker, and arming expiry (Phase 5).

Provides reviewed, fail-closed live risk tiers for graduating the Portfolio
Manager from Micro-Pilot (``$50/$100`` default, ``$250/$500`` hard ceiling) to
Scaled Portfolio operation without weakening any safety invariant:
- ``MICRO_PILOT`` (default): strict micro-pilot notional/order ceilings.
- ``SCALED_PORTFOLIO``: percentage-of-equity order/turnover caps bounded by
  explicit owner-configured hard dollar ceilings.
- Automatic **Drawdown Circuit Breaker** (pure ``Decimal`` high-water-mark
  evaluation; caller engages durable kill switch when tripped).
- Expiring **Arming Window** (``1`` to ``30`` days) so live authority never
  runs indefinitely without periodic owner re-confirmation.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import ROUND_DOWN, Decimal, InvalidOperation, localcontext
from enum import StrEnum
from pathlib import Path
from typing import Final

from trading_bot.domain._validation import normalize_utc
from trading_bot.portfolio_manager.gui_preferences import (
    DEFAULT_PM_DATA_ROOT,
    resolve_data_dirs,
)
from trading_bot.portfolio_manager.supervised_pilot_cli import (
    PILOT_HARD_MAX_ORDER_NOTIONAL,
    PILOT_HARD_MAX_ORDERS_PER_SESSION,
    PILOT_HARD_MAX_SESSION_NOTIONAL,
)

GRADUATION_POLICY_SCHEMA: Final[str] = "pm-live-graduation-policy/v1"
GRADUATION_POLICY_FILENAME: Final[str] = "live_graduation_policy.json"
DEFAULT_WEEKLY_ARMING_VALIDITY_DAYS: Final[int] = 7
SCALED_HARD_MAX_ORDER_NOTIONAL: Final[Decimal] = Decimal("100000.00")
SCALED_HARD_MAX_SESSION_NOTIONAL: Final[Decimal] = Decimal("250000.00")
SCALED_HARD_MAX_ORDERS_PER_SESSION: Final[int] = 10
_SCALED_HARD_MAX_ORDER_NOTIONAL: Final[Decimal] = SCALED_HARD_MAX_ORDER_NOTIONAL
_SCALED_HARD_MAX_SESSION_NOTIONAL: Final[Decimal] = SCALED_HARD_MAX_SESSION_NOTIONAL
_SCALED_HARD_MAX_ORDERS_PER_SESSION: Final[int] = SCALED_HARD_MAX_ORDERS_PER_SESSION
_ZERO: Final[Decimal] = Decimal("0")
_HUNDRED: Final[Decimal] = Decimal("100")
_CENT: Final[Decimal] = Decimal("0.01")


class LiveGraduationPolicyError(ValueError):
    """Fail-closed error for invalid or out-of-bounds graduation policy."""


class LivePolicyTier(StrEnum):
    """Reviewed live-trading risk policy tiers."""

    MICRO_PILOT = "MICRO_PILOT"
    SCALED_PORTFOLIO = "SCALED_PORTFOLIO"


@dataclass(frozen=True, slots=True)
class LiveGraduationPolicy:
    """Validated, secret-free live graduation policy persisted in config/."""

    tier: LivePolicyTier = LivePolicyTier.MICRO_PILOT
    max_order_notional_usd: Decimal = Decimal("50.00")
    max_session_notional_usd: Decimal = Decimal("100.00")
    max_orders_per_session: int = 2
    max_order_equity_pct: Decimal = Decimal("25.0")
    max_daily_turnover_pct: Decimal = Decimal("50.0")
    drawdown_circuit_breaker_pct: Decimal = Decimal("10.0")
    arming_validity_days: int = DEFAULT_WEEKLY_ARMING_VALIDITY_DAYS

    def __post_init__(self) -> None:
        if not isinstance(self.tier, LivePolicyTier):
            raise LiveGraduationPolicyError("INVALID_POLICY_TIER")
        order_cap = (
            PILOT_HARD_MAX_ORDER_NOTIONAL
            if self.tier is LivePolicyTier.MICRO_PILOT
            else _SCALED_HARD_MAX_ORDER_NOTIONAL
        )
        session_cap = (
            PILOT_HARD_MAX_SESSION_NOTIONAL
            if self.tier is LivePolicyTier.MICRO_PILOT
            else _SCALED_HARD_MAX_SESSION_NOTIONAL
        )
        max_orders_cap = (
            PILOT_HARD_MAX_ORDERS_PER_SESSION
            if self.tier is LivePolicyTier.MICRO_PILOT
            else _SCALED_HARD_MAX_ORDERS_PER_SESSION
        )
        if (
            not isinstance(self.max_order_notional_usd, Decimal)
            or not self.max_order_notional_usd.is_finite()
            or self.max_order_notional_usd <= _ZERO
            or self.max_order_notional_usd > order_cap
        ):
            raise LiveGraduationPolicyError("MAX_ORDER_NOTIONAL_OUT_OF_BOUNDS")
        if (
            not isinstance(self.max_session_notional_usd, Decimal)
            or not self.max_session_notional_usd.is_finite()
            or self.max_session_notional_usd <= _ZERO
            or self.max_session_notional_usd > session_cap
        ):
            raise LiveGraduationPolicyError("MAX_SESSION_NOTIONAL_OUT_OF_BOUNDS")
        if self.max_order_notional_usd > self.max_session_notional_usd:
            raise LiveGraduationPolicyError("ORDER_CAP_EXCEEDS_SESSION_CAP")
        if type(self.max_orders_per_session) is not int or not (
            1 <= self.max_orders_per_session <= max_orders_cap
        ):
            raise LiveGraduationPolicyError("MAX_ORDERS_PER_SESSION_OUT_OF_BOUNDS")
        if (
            not isinstance(self.max_order_equity_pct, Decimal)
            or not self.max_order_equity_pct.is_finite()
            or self.max_order_equity_pct <= _ZERO
            or self.max_order_equity_pct > Decimal("50.0")
        ):
            raise LiveGraduationPolicyError("MAX_ORDER_EQUITY_PCT_OUT_OF_BOUNDS")
        if (
            not isinstance(self.max_daily_turnover_pct, Decimal)
            or not self.max_daily_turnover_pct.is_finite()
            or self.max_daily_turnover_pct <= _ZERO
            or self.max_daily_turnover_pct > _HUNDRED
        ):
            raise LiveGraduationPolicyError("MAX_DAILY_TURNOVER_PCT_OUT_OF_BOUNDS")
        if (
            not isinstance(self.drawdown_circuit_breaker_pct, Decimal)
            or not self.drawdown_circuit_breaker_pct.is_finite()
            or self.drawdown_circuit_breaker_pct < Decimal("1.0")
            or self.drawdown_circuit_breaker_pct > Decimal("30.0")
        ):
            raise LiveGraduationPolicyError("DRAWDOWN_BREAKER_PCT_OUT_OF_BOUNDS")
        if type(self.arming_validity_days) is not int or not (
            1 <= self.arming_validity_days <= 30
        ):
            raise LiveGraduationPolicyError("ARMING_VALIDITY_DAYS_OUT_OF_BOUNDS")

    def to_dict(self) -> dict[str, object]:
        return {
            "schema": GRADUATION_POLICY_SCHEMA,
            "tier": self.tier.value,
            "max_order_notional_usd": format(self.max_order_notional_usd, "f"),
            "max_session_notional_usd": format(self.max_session_notional_usd, "f"),
            "max_orders_per_session": self.max_orders_per_session,
            "max_order_equity_pct": format(self.max_order_equity_pct, "f"),
            "max_daily_turnover_pct": format(self.max_daily_turnover_pct, "f"),
            "drawdown_circuit_breaker_pct": format(
                self.drawdown_circuit_breaker_pct, "f"
            ),
            "arming_validity_days": self.arming_validity_days,
        }


@dataclass(frozen=True, slots=True)
class EffectiveSessionCaps:
    """Resolved per-session dollar caps after applying tier and equity bounds."""

    tier: LivePolicyTier
    effective_order_cap_usd: Decimal
    effective_session_cap_usd: Decimal
    max_orders_per_session: int


@dataclass(frozen=True, slots=True)
class CircuitBreakerEvaluation:
    """Deterministic drawdown circuit breaker check against high-water mark."""

    tripped: bool
    drawdown_pct: Decimal
    threshold_pct: Decimal
    reason: str


@dataclass(frozen=True, slots=True)
class ArmingExpiryEvaluation:
    """Deterministic check of whether a live-arming window has expired."""

    expired: bool
    expires_at_utc: datetime
    remaining_seconds: int
    reason: str


def resolve_effective_session_caps(
    portfolio_equity: Decimal,
    policy: LiveGraduationPolicy,
) -> EffectiveSessionCaps:
    """Compute effective dollar caps for ``portfolio_equity`` under ``policy``."""
    if not isinstance(portfolio_equity, Decimal) or not portfolio_equity.is_finite():
        raise LiveGraduationPolicyError("INVALID_PORTFOLIO_EQUITY")
    if portfolio_equity <= _ZERO:
        raise LiveGraduationPolicyError("NONPOSITIVE_PORTFOLIO_EQUITY")
    if not isinstance(policy, LiveGraduationPolicy):
        raise TypeError("policy must be LiveGraduationPolicy")

    if policy.tier is LivePolicyTier.MICRO_PILOT:
        return EffectiveSessionCaps(
            tier=policy.tier,
            effective_order_cap_usd=policy.max_order_notional_usd,
            effective_session_cap_usd=policy.max_session_notional_usd,
            max_orders_per_session=policy.max_orders_per_session,
        )

    with localcontext() as ctx:
        ctx.prec = 28
        pct_order = (
            (portfolio_equity * policy.max_order_equity_pct) / _HUNDRED
        ).quantize(_CENT, rounding=ROUND_DOWN)
        pct_session = (
            (portfolio_equity * policy.max_daily_turnover_pct) / _HUNDRED
        ).quantize(_CENT, rounding=ROUND_DOWN)
        eff_order = min(policy.max_order_notional_usd, max(_CENT, pct_order))
        eff_session = min(policy.max_session_notional_usd, max(eff_order, pct_session))
    return EffectiveSessionCaps(
        tier=policy.tier,
        effective_order_cap_usd=eff_order,
        effective_session_cap_usd=eff_session,
        max_orders_per_session=policy.max_orders_per_session,
    )


def evaluate_drawdown_circuit_breaker(
    *,
    current_equity: Decimal,
    high_water_mark_equity: Decimal,
    policy: LiveGraduationPolicy,
) -> CircuitBreakerEvaluation:
    """Evaluate portfolio drawdown against ``policy.drawdown_circuit_breaker_pct``."""
    if not isinstance(current_equity, Decimal) or not current_equity.is_finite():
        raise LiveGraduationPolicyError("INVALID_CURRENT_EQUITY")
    if (
        not isinstance(high_water_mark_equity, Decimal)
        or not high_water_mark_equity.is_finite()
        or high_water_mark_equity <= _ZERO
    ):
        raise LiveGraduationPolicyError("INVALID_HIGH_WATER_MARK")
    if current_equity <= _ZERO:
        return CircuitBreakerEvaluation(
            tripped=True,
            drawdown_pct=_HUNDRED,
            threshold_pct=policy.drawdown_circuit_breaker_pct,
            reason="DRAWDOWN_CIRCUIT_BREAKER_TRIPPED:NONPOSITIVE_EQUITY",
        )

    with localcontext() as ctx:
        ctx.prec = 28
        if current_equity >= high_water_mark_equity:
            dd_pct = _ZERO
        else:
            dd_pct = (
                ((high_water_mark_equity - current_equity) / high_water_mark_equity)
                * _HUNDRED
            ).quantize(_CENT)

    tripped = dd_pct >= policy.drawdown_circuit_breaker_pct
    reason = (
        f"DRAWDOWN_CIRCUIT_BREAKER_TRIPPED:{dd_pct}%>="
        f"{policy.drawdown_circuit_breaker_pct}%"
        if tripped
        else f"OK:{dd_pct}%<{policy.drawdown_circuit_breaker_pct}%"
    )
    return CircuitBreakerEvaluation(
        tripped=tripped,
        drawdown_pct=dd_pct,
        threshold_pct=policy.drawdown_circuit_breaker_pct,
        reason=reason,
    )


def evaluate_arming_expiry(
    *,
    armed_at_utc: datetime,
    now_utc: datetime,
    policy: LiveGraduationPolicy,
) -> ArmingExpiryEvaluation:
    """Fail-closed check that live arming has not exceeded ``arming_validity_days``."""
    armed = normalize_utc(armed_at_utc, field_name="armed_at_utc")
    now = normalize_utc(now_utc, field_name="now_utc")
    expires_at = armed + timedelta(days=policy.arming_validity_days)
    remaining = int((expires_at - now).total_seconds())
    if remaining <= 0:
        return ArmingExpiryEvaluation(
            expired=True,
            expires_at_utc=expires_at,
            remaining_seconds=0,
            reason="ARMING_WINDOW_EXPIRED_RECONFIRMATION_REQUIRED",
        )
    return ArmingExpiryEvaluation(
        expired=False,
        expires_at_utc=expires_at,
        remaining_seconds=remaining,
        reason="ARMING_WINDOW_ACTIVE",
    )


def _parse_dec(raw: object, name: str) -> Decimal:
    try:
        val = Decimal(str(raw))
    except InvalidOperation as exc:
        raise LiveGraduationPolicyError(f"INVALID_DECIMAL:{name}") from exc
    if not val.is_finite():
        raise LiveGraduationPolicyError(f"NONFINITE_DECIMAL:{name}")
    return val


def load_graduation_policy(
    data_root: str | Path = DEFAULT_PM_DATA_ROOT,
) -> LiveGraduationPolicy:
    """Load persisted graduation policy, defaulting safely to ``MICRO_PILOT``."""
    dirs = resolve_data_dirs(data_root)
    path = dirs.config_dir / GRADUATION_POLICY_FILENAME
    if not path.is_file():
        return LiveGraduationPolicy()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise LiveGraduationPolicyError(f"UNREADABLE_GRADUATION_POLICY:{exc}") from exc
    if not isinstance(raw, dict) or raw.get("schema") != GRADUATION_POLICY_SCHEMA:
        raise LiveGraduationPolicyError("GRADUATION_POLICY_SCHEMA_MISMATCH")
    try:
        tier = LivePolicyTier(str(raw["tier"]))
    except (KeyError, ValueError) as exc:
        raise LiveGraduationPolicyError("INVALID_POLICY_TIER") from exc
    return LiveGraduationPolicy(
        tier=tier,
        max_order_notional_usd=_parse_dec(
            raw.get("max_order_notional_usd"), "max_order_notional_usd"
        ),
        max_session_notional_usd=_parse_dec(
            raw.get("max_session_notional_usd"), "max_session_notional_usd"
        ),
        max_orders_per_session=int(raw.get("max_orders_per_session", 2)),
        max_order_equity_pct=_parse_dec(
            raw.get("max_order_equity_pct", "25.0"), "max_order_equity_pct"
        ),
        max_daily_turnover_pct=_parse_dec(
            raw.get("max_daily_turnover_pct", "50.0"), "max_daily_turnover_pct"
        ),
        drawdown_circuit_breaker_pct=_parse_dec(
            raw.get("drawdown_circuit_breaker_pct", "10.0"),
            "drawdown_circuit_breaker_pct",
        ),
        arming_validity_days=int(
            raw.get("arming_validity_days", DEFAULT_WEEKLY_ARMING_VALIDITY_DAYS)
        ),
    )


def save_graduation_policy(
    policy: LiveGraduationPolicy,
    data_root: str | Path = DEFAULT_PM_DATA_ROOT,
) -> Path:
    """Atomically persist ``policy`` under ``<data_root>/config/``."""
    if not isinstance(policy, LiveGraduationPolicy):
        raise TypeError("policy must be LiveGraduationPolicy")
    dirs = resolve_data_dirs(data_root)
    dirs.ensure_exists()
    target = dirs.config_dir / GRADUATION_POLICY_FILENAME
    tmp = dirs.config_dir / f".{GRADUATION_POLICY_FILENAME}.tmp"
    tmp.write_text(
        json.dumps(policy.to_dict(), indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    os.replace(tmp, target)
    return target


__all__ = [
    "ArmingExpiryEvaluation",
    "CircuitBreakerEvaluation",
    "DEFAULT_WEEKLY_ARMING_VALIDITY_DAYS",
    "EffectiveSessionCaps",
    "GRADUATION_POLICY_FILENAME",
    "GRADUATION_POLICY_SCHEMA",
    "LiveGraduationPolicy",
    "LiveGraduationPolicyError",
    "LivePolicyTier",
    "SCALED_HARD_MAX_ORDERS_PER_SESSION",
    "SCALED_HARD_MAX_ORDER_NOTIONAL",
    "SCALED_HARD_MAX_SESSION_NOTIONAL",
    "evaluate_arming_expiry",
    "evaluate_drawdown_circuit_breaker",
    "load_graduation_policy",
    "resolve_effective_session_caps",
    "save_graduation_policy",
]
