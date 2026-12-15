"""Bot 2 deterministic intraday risk engine and cash-bounded sleeve guard.

Reuses Phase 0 ``BotCapitalSleevePolicy`` (``LIMITED_MARGIN_NO_PDT``,
``borrow_allowed=False``, ``short_selling_allowed=False``,
``max_gross_exposure_ratio <= 1.0``) without modifying Bot 1.

Source-only: zero network, credential, or broker calls.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_DOWN, Decimal, localcontext
from enum import StrEnum
from typing import Final

from trading_bot.intraday_bot.signal_engine import ApprovedEntryIntent
from trading_bot.portfolio_manager.bot_isolation import (
    BotCapitalSleevePolicy,
    BotId,
    default_bot2_micro_pilot_sleeve,
)

_ZERO: Final[Decimal] = Decimal("0")
_HUNDRED: Final[Decimal] = Decimal("100")
_CENT: Final[Decimal] = Decimal("0.01")
_SHARE_QUANT: Final[Decimal] = Decimal("0.0001")


class IntradayRiskError(ValueError):
    """Fail-closed configuration error in Bot 2 intraday risk policy."""


class RiskRejectionReason(StrEnum):
    """Closed set of fail-closed Bot 2 entry risk rejection reasons."""

    KILL_SWITCH_ACTIVE = "KILL_SWITCH_ACTIVE"
    DAILY_LOSS_BREAKER_TRIPPED = "DAILY_LOSS_BREAKER_TRIPPED"
    SYMBOL_ALREADY_OPEN = "SYMBOL_ALREADY_OPEN"
    MAX_CONCURRENT_POSITIONS_REACHED = "MAX_CONCURRENT_POSITIONS_REACHED"
    MAX_TRADES_PER_SESSION_REACHED = "MAX_TRADES_PER_SESSION_REACHED"
    SLEEVE_BUDGET_INSUFFICIENT = "SLEEVE_BUDGET_INSUFFICIENT"
    BELOW_MIN_ORDER_NOTIONAL = "BELOW_MIN_ORDER_NOTIONAL"


@dataclass(frozen=True, slots=True)
class IntradayRiskPolicy:
    """Frozen, fail-closed intraday risk limits for Bot 2."""

    sleeve_policy: BotCapitalSleevePolicy = default_bot2_micro_pilot_sleeve()
    max_order_notional_usd: Decimal = Decimal("250.00")
    min_order_notional_usd: Decimal = Decimal("10.00")
    max_concurrent_positions: int = 1
    max_trades_per_session: int = 4
    daily_loss_breaker_usd: Decimal = Decimal("20.00")
    daily_loss_breaker_pct: Decimal = Decimal("2.5")
    whole_shares_only: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.sleeve_policy, BotCapitalSleevePolicy):
            raise IntradayRiskError("INVALID_SLEEVE_POLICY")
        if self.sleeve_policy.bot_id is not BotId.INTRADAY_BOT2:
            raise IntradayRiskError("SLEEVE_MUST_BELONG_TO_BOT2")
        for field_name in (
            "max_order_notional_usd",
            "min_order_notional_usd",
            "daily_loss_breaker_usd",
            "daily_loss_breaker_pct",
        ):
            val = getattr(self, field_name)
            if (
                isinstance(val, bool)
                or not isinstance(val, Decimal)
                or not val.is_finite()
                or val <= _ZERO
            ):
                raise IntradayRiskError(f"INVALID_{field_name.upper()}")
        if self.min_order_notional_usd > self.max_order_notional_usd:
            raise IntradayRiskError("MIN_NOTIONAL_EXCEEDS_MAX_NOTIONAL")
        if self.daily_loss_breaker_pct > Decimal("25"):
            raise IntradayRiskError("DAILY_LOSS_BREAKER_PCT_TOO_HIGH")
        if type(self.max_concurrent_positions) is not int or not (
            1 <= self.max_concurrent_positions <= 10
        ):
            raise IntradayRiskError("INVALID_MAX_CONCURRENT_POSITIONS")
        if type(self.max_trades_per_session) is not int or not (
            1 <= self.max_trades_per_session <= 20
        ):
            raise IntradayRiskError("INVALID_MAX_TRADES_PER_SESSION")
        if type(self.whole_shares_only) is not bool:
            raise IntradayRiskError("INVALID_WHOLE_SHARES_BOOL")


@dataclass(frozen=True, slots=True)
class Bot2AccountSnapshot:
    """Point-in-time Bot 2 capital & session PnL state for risk checks."""

    account_equity_usd: Decimal
    available_buying_power_usd: Decimal
    open_positions_notional_usd: Decimal
    realized_session_pnl_usd: Decimal
    unrealized_session_pnl_usd: Decimal
    trades_executed_today: int
    kill_switch_active: bool = False

    @property
    def total_session_pnl_usd(self) -> Decimal:
        with localcontext() as ctx:
            ctx.prec = 28
            return self.realized_session_pnl_usd + self.unrealized_session_pnl_usd


@dataclass(frozen=True, slots=True)
class RiskApprovalDecision:
    """Deterministic approval or fail-closed rejection for one entry intent."""

    approved: bool
    reason: RiskRejectionReason | None
    allocated_notional_usd: Decimal
    quantity: Decimal
    effective_sleeve_budget_usd: Decimal
    remaining_sleeve_cash_usd: Decimal
    daily_loss_limit_usd: Decimal


class IntradayRiskEngine:
    """Deterministic, cash-bounded risk validator for Bot 2 entry intents."""

    def __init__(self, policy: IntradayRiskPolicy | None = None) -> None:
        self._policy = policy or IntradayRiskPolicy()

    @property
    def policy(self) -> IntradayRiskPolicy:
        return self._policy

    def compute_daily_loss_limit(self, effective_sleeve_budget_usd: Decimal) -> Decimal:
        """Return positive USD loss ceiling (tighter of fixed USD and sleeve %)."""
        with localcontext() as ctx:
            ctx.prec = 28
            pct_limit = (
                effective_sleeve_budget_usd * self._policy.daily_loss_breaker_pct
            ) / _HUNDRED
            return min(self._policy.daily_loss_breaker_usd, pct_limit).quantize(
                _CENT, rounding=ROUND_DOWN
            )

    def evaluate_entry_intent(
        self,
        *,
        intent: ApprovedEntryIntent,
        account: Bot2AccountSnapshot,
        open_symbols: frozenset[str],
    ) -> RiskApprovalDecision:
        """Validate one ApprovedEntryIntent against all Bot 2 risk invariants."""
        eff_budget = self._policy.sleeve_policy.compute_effective_sleeve_budget(
            account_equity=account.account_equity_usd,
            available_buying_power=account.available_buying_power_usd,
        )
        loss_limit = self.compute_daily_loss_limit(eff_budget)
        with localcontext() as ctx:
            ctx.prec = 28
            rem_cash = max(
                _ZERO, eff_budget - account.open_positions_notional_usd
            ).quantize(_CENT, rounding=ROUND_DOWN)

        def _reject(reason: RiskRejectionReason) -> RiskApprovalDecision:
            return RiskApprovalDecision(
                approved=False,
                reason=reason,
                allocated_notional_usd=_ZERO,
                quantity=_ZERO,
                effective_sleeve_budget_usd=eff_budget,
                remaining_sleeve_cash_usd=rem_cash,
                daily_loss_limit_usd=loss_limit,
            )

        if account.kill_switch_active:
            return _reject(RiskRejectionReason.KILL_SWITCH_ACTIVE)
        if loss_limit > _ZERO and account.total_session_pnl_usd <= -loss_limit:
            return _reject(RiskRejectionReason.DAILY_LOSS_BREAKER_TRIPPED)
        if intent.symbol in open_symbols:
            return _reject(RiskRejectionReason.SYMBOL_ALREADY_OPEN)
        if len(open_symbols) >= self._policy.max_concurrent_positions:
            return _reject(RiskRejectionReason.MAX_CONCURRENT_POSITIONS_REACHED)
        if account.trades_executed_today >= self._policy.max_trades_per_session:
            return _reject(RiskRejectionReason.MAX_TRADES_PER_SESSION_REACHED)
        if rem_cash <= _ZERO:
            return _reject(RiskRejectionReason.SLEEVE_BUDGET_INSUFFICIENT)

        with localcontext() as ctx:
            ctx.prec = 28
            alloc = min(rem_cash, self._policy.max_order_notional_usd).quantize(
                _CENT, rounding=ROUND_DOWN
            )
            if alloc < self._policy.min_order_notional_usd:
                return _reject(RiskRejectionReason.BELOW_MIN_ORDER_NOTIONAL)
            raw_qty = alloc / intent.limit_price_cap
            if self._policy.whole_shares_only:
                qty = raw_qty.to_integral_value(rounding=ROUND_DOWN)
            else:
                qty = raw_qty.quantize(_SHARE_QUANT, rounding=ROUND_DOWN)
            if qty <= _ZERO:
                return _reject(RiskRejectionReason.BELOW_MIN_ORDER_NOTIONAL)
            actual_notional = (qty * intent.limit_price_cap).quantize(
                _CENT, rounding=ROUND_DOWN
            )
            if actual_notional < self._policy.min_order_notional_usd:
                return _reject(RiskRejectionReason.BELOW_MIN_ORDER_NOTIONAL)

        return RiskApprovalDecision(
            approved=True,
            reason=None,
            allocated_notional_usd=actual_notional,
            quantity=qty,
            effective_sleeve_budget_usd=eff_budget,
            remaining_sleeve_cash_usd=rem_cash,
            daily_loss_limit_usd=loss_limit,
        )
