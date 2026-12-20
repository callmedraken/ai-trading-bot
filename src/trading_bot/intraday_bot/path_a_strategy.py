"""Bot 2 Path A (`E1c_All24`) Diversified ETF IBS Mean-Reversion Strategy Engine.

Pure, deterministic decision engine (zero network, filesystem, or broker side
effects). Implements the 11-year out-of-sample validated Path A rules:
- Universe: 24 liquid US ETFs (Core 12 + Disjoint 12).
- Schedule: Once per trading day at 15:50 ET using completed 15:49 ET intraday
  High/Low/Price and prior completed session's Daily High.
- Exits first: Exit any held Bot 2 slot when ``current_price > prior_day_high``
  OR ``trading_days_held >= 5``.
- Entries second: Among non-held universe ETFs with
  ``IBS = (price - day_low) / (day_high - day_low) <= 0.20``, rank lowest IBS
  first (deterministic symbol tie-break) and fill up to ``max_positions = 4``.
- Long-only, cash-funded ``<= 1.0x`` of Bot 2's allocated equity share (default
  50% of account equity, optionally capped by ``hard_capital_cap_usd``).
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import ROUND_DOWN, ROUND_HALF_UP, Context, Decimal, localcontext
from enum import StrEnum
from typing import Final

from trading_bot.domain._validation import normalize_utc

PATH_A_STRATEGY_ID: Final[str] = "BOT2_PATH_A_ETF_IBS_V1"
PATH_A_STRATEGY_VERSION: Final[str] = "1.0.0"

PATH_A_CORE_12: Final[tuple[str, ...]] = (
    "SPY",
    "QQQ",
    "IWM",
    "DIA",
    "XLK",
    "XLF",
    "XLE",
    "XLV",
    "XLI",
    "XLP",
    "TLT",
    "GLD",
)
PATH_A_DISJOINT_12: Final[tuple[str, ...]] = (
    "MDY",
    "XLY",
    "XLU",
    "XLB",
    "XHB",
    "KRE",
    "SMH",
    "XBI",
    "EFA",
    "EEM",
    "IEF",
    "SLV",
)
PATH_A_UNIVERSE: Final[tuple[str, ...]] = PATH_A_CORE_12 + PATH_A_DISJOINT_12

_FIXED_DECIMAL_CONTEXT: Final[Context] = Context(prec=28, rounding=ROUND_HALF_UP)
_UUID_NAMESPACE: Final[uuid.UUID] = uuid.uuid5(
    uuid.NAMESPACE_URL,
    "https://ai-trading-bot.local/intraday-bot/path-a-etf-ibs/v1",
)
_ZERO: Final[Decimal] = Decimal("0")
_ONE: Final[Decimal] = Decimal("1")
_HALF: Final[Decimal] = Decimal("0.5")
_TEN_THOUSAND: Final[Decimal] = Decimal("10000")
_PENNY: Final[Decimal] = Decimal("0.01")
_SHARE_QUANT: Final[Decimal] = Decimal("0.000001")


class PathAStrategyError(ValueError):
    """Fail-closed validation or decision error for Bot 2 Path A."""


class PathAExitReason(StrEnum):
    """Deterministic exit reason for a Bot 2 Path A position."""

    PRIOR_DAY_HIGH_BREAK = "PRIOR_DAY_HIGH_BREAK"
    MAX_HOLD_EXPIRED = "MAX_HOLD_EXPIRED"
    EMERGENCY_FLATTEN = "EMERGENCY_FLATTEN"


def _require_finite_decimal(
    value: object, name: str, *, allow_zero: bool = False
) -> Decimal:
    if (
        isinstance(value, bool)
        or not isinstance(value, Decimal)
        or not value.is_finite()
    ):
        raise PathAStrategyError(f"INVALID_DECIMAL:{name}")
    if allow_zero:
        if value < _ZERO:
            raise PathAStrategyError(f"NEGATIVE_DECIMAL:{name}")
    elif value <= _ZERO:
        raise PathAStrategyError(f"NON_POSITIVE_DECIMAL:{name}")
    return value


def _quantize_penny(price: Decimal) -> Decimal:
    with localcontext(_FIXED_DECIMAL_CONTEXT):
        return price.quantize(_PENNY, rounding=ROUND_HALF_UP)


def _stable_uuid5(kind: str, parts: Sequence[str]) -> str:
    canonical = "|".join((PATH_A_STRATEGY_ID, PATH_A_STRATEGY_VERSION, kind, *parts))
    return str(uuid.uuid5(_UUID_NAMESPACE, canonical))


@dataclass(frozen=True, slots=True)
class PathAConfig:
    """Validated configuration for Bot 2 Path A (`E1c_All24`)."""

    universe: tuple[str, ...] = PATH_A_UNIVERSE
    ibs_entry_threshold: Decimal = Decimal("0.20")
    max_positions: int = 4
    max_hold_trading_days: int = 5
    account_allocation_fraction: Decimal = Decimal("0.50")
    hard_capital_cap_usd: Decimal | None = None
    allow_fractional_shares: bool = True
    min_order_notional_usd: Decimal = Decimal("1.00")
    limit_collar_bps: Decimal = Decimal("5")
    max_spread_bps: Decimal = Decimal("15")
    decision_hour_et: int = 15
    decision_minute_et: int = 50

    def __post_init__(self) -> None:
        if not self.universe or len(set(self.universe)) != len(self.universe):
            raise PathAStrategyError("INVALID_UNIVERSE")
        for sym in self.universe:
            if not isinstance(sym, str) or not sym.strip() or sym != sym.upper():
                raise PathAStrategyError(f"INVALID_SYMBOL:{sym!r}")
        ibs = _require_finite_decimal(self.ibs_entry_threshold, "ibs_entry_threshold")
        if ibs > _ONE:
            raise PathAStrategyError("IBS_THRESHOLD_OUT_OF_RANGE")
        if type(self.max_positions) is not int or not (
            1 <= self.max_positions <= len(self.universe)
        ):
            raise PathAStrategyError("INVALID_MAX_POSITIONS")
        if type(self.max_hold_trading_days) is not int or not (
            1 <= self.max_hold_trading_days <= 20
        ):
            raise PathAStrategyError("INVALID_MAX_HOLD_TRADING_DAYS")
        alloc = _require_finite_decimal(
            self.account_allocation_fraction, "account_allocation_fraction"
        )
        if alloc > _ONE:
            raise PathAStrategyError("ALLOCATION_FRACTION_EXCEEDS_ONE")
        if self.hard_capital_cap_usd is not None:
            _require_finite_decimal(self.hard_capital_cap_usd, "hard_capital_cap_usd")
        if not isinstance(self.allow_fractional_shares, bool):
            raise PathAStrategyError("INVALID_ALLOW_FRACTIONAL_SHARES")
        min_notional = _require_finite_decimal(
            self.min_order_notional_usd, "min_order_notional_usd"
        )
        if min_notional < _ONE:
            raise PathAStrategyError("MIN_ORDER_NOTIONAL_BELOW_ONE_DOLLAR")
        collar = _require_finite_decimal(
            self.limit_collar_bps, "limit_collar_bps", allow_zero=True
        )
        if collar > Decimal("100"):
            raise PathAStrategyError("LIMIT_COLLAR_TOO_WIDE")
        _require_finite_decimal(self.max_spread_bps, "max_spread_bps")
        if type(self.decision_hour_et) is not int or not (
            9 <= self.decision_hour_et <= 15
        ):
            raise PathAStrategyError("INVALID_DECISION_HOUR_ET")
        if type(self.decision_minute_et) is not int or not (
            0 <= self.decision_minute_et <= 59
        ):
            raise PathAStrategyError("INVALID_DECISION_MINUTE_ET")


@dataclass(frozen=True, slots=True)
class PathASymbolSnapshot:
    """Completed intraday + prior-day snapshot for one Path A ETF at 15:50 ET."""

    symbol: str
    session_date: date
    day_open: Decimal
    day_high: Decimal
    day_low: Decimal
    current_price: Decimal
    prior_day_high: Decimal
    as_of_utc: datetime
    bid_price: Decimal | None = None
    ask_price: Decimal | None = None

    def __post_init__(self) -> None:
        if (
            not isinstance(self.symbol, str)
            or not self.symbol
            or self.symbol != self.symbol.upper()
        ):
            raise PathAStrategyError(f"INVALID_SNAPSHOT_SYMBOL:{self.symbol!r}")
        if not isinstance(self.session_date, date):
            raise PathAStrategyError("INVALID_SESSION_DATE")
        _require_finite_decimal(self.day_open, "day_open")
        high = _require_finite_decimal(self.day_high, "day_high")
        low = _require_finite_decimal(self.day_low, "day_low")
        price = _require_finite_decimal(self.current_price, "current_price")
        _require_finite_decimal(self.prior_day_high, "prior_day_high")
        if high < low:
            raise PathAStrategyError(f"HIGH_BELOW_LOW:{self.symbol}")
        if price < _ZERO:
            raise PathAStrategyError(f"INVALID_PRICE:{self.symbol}")
        object.__setattr__(
            self, "as_of_utc", normalize_utc(self.as_of_utc, "as_of_utc")
        )
        if self.bid_price is not None:
            _require_finite_decimal(self.bid_price, "bid_price")
        if self.ask_price is not None:
            _require_finite_decimal(self.ask_price, "ask_price")
        if (
            self.bid_price is not None
            and self.ask_price is not None
            and self.ask_price < self.bid_price
        ):
            raise PathAStrategyError(f"CROSSED_QUOTE:{self.symbol}")

    @property
    def has_valid_range(self) -> bool:
        return self.day_high > self.day_low

    @property
    def ibs(self) -> Decimal:
        """Internal Bar Strength = (price - low) / (high - low); 0.5 if flat bar."""
        with localcontext(_FIXED_DECIMAL_CONTEXT):
            span = self.day_high - self.day_low
            if span <= _ZERO:
                return _HALF
            return (self.current_price - self.day_low) / span

    @property
    def spread_bps(self) -> Decimal | None:
        """Quoted bid-ask spread in basis points, if both bid and ask are present."""
        if self.bid_price is None or self.ask_price is None:
            return None
        with localcontext(_FIXED_DECIMAL_CONTEXT):
            mid = (self.bid_price + self.ask_price) / Decimal("2")
            if mid <= _ZERO:
                return None
            return ((self.ask_price - self.bid_price) / mid) * _TEN_THOUSAND


@dataclass(frozen=True, slots=True)
class PathAOpenPosition:
    """Persisted multi-day Bot 2 Path A lot (isolated from Bot 1 PM shares)."""

    position_id: str
    symbol: str
    shares: Decimal
    entry_session_date: date
    entry_price: Decimal
    entry_broker_order_id: str | None
    trading_days_held: int
    shadow_only: bool

    def __post_init__(self) -> None:
        if not isinstance(self.position_id, str) or not self.position_id.strip():
            raise PathAStrategyError("INVALID_POSITION_ID")
        if (
            not isinstance(self.symbol, str)
            or not self.symbol
            or self.symbol != self.symbol.upper()
        ):
            raise PathAStrategyError("INVALID_POSITION_SYMBOL")
        if type(self.shares) is int:
            shares_dec = Decimal(self.shares)
        elif isinstance(self.shares, Decimal):
            shares_dec = self.shares
        else:
            raise PathAStrategyError("INVALID_POSITION_SHARES")
        if not shares_dec.is_finite() or shares_dec <= _ZERO:
            raise PathAStrategyError("INVALID_POSITION_SHARES")
        object.__setattr__(self, "shares", shares_dec)
        _require_finite_decimal(self.entry_price, "entry_price")
        if type(self.trading_days_held) is not int or self.trading_days_held < 0:
            raise PathAStrategyError("INVALID_TRADING_DAYS_HELD")


@dataclass(frozen=True, slots=True)
class PathAExitIntent:
    """Deterministic exit order intent for an open Bot 2 Path A slot."""

    intent_id: str
    position_id: str
    symbol: str
    shares: Decimal
    reference_price: Decimal
    limit_price: Decimal
    reason: PathAExitReason
    session_date: date


@dataclass(frozen=True, slots=True)
class PathAEntryIntent:
    """Deterministic entry order intent for a new Bot 2 Path A slot."""

    intent_id: str
    symbol: str
    shares: Decimal
    reference_price: Decimal
    limit_price: Decimal
    ibs: Decimal
    slot_budget_usd: Decimal
    session_date: date


@dataclass(frozen=True, slots=True)
class PathARejectedCandidate:
    """Auditable rejection record for a Path A candidate."""

    symbol: str
    ibs: Decimal
    reason: str


@dataclass(frozen=True, slots=True)
class PathADecisionPlan:
    """Complete deterministic 15:50 ET decision plan for one trading session."""

    plan_id: str
    session_date: date
    evaluated_at_utc: datetime
    account_equity_usd: Decimal
    allocated_budget_usd: Decimal
    slot_budget_usd: Decimal
    exit_intents: tuple[PathAExitIntent, ...]
    entry_intents: tuple[PathAEntryIntent, ...]
    rejected_candidates: tuple[PathARejectedCandidate, ...]
    watchlist_ibs: tuple[tuple[str, Decimal], ...]


def compute_allocated_budget(
    *,
    account_equity_usd: Decimal,
    config: PathAConfig,
) -> tuple[Decimal, Decimal]:
    """Return ``(allocated_budget_usd, slot_budget_usd)`` for Bot 2 Path A."""
    equity = _require_finite_decimal(account_equity_usd, "account_equity_usd")
    with localcontext(_FIXED_DECIMAL_CONTEXT):
        budget = equity * config.account_allocation_fraction
        if (
            config.hard_capital_cap_usd is not None
            and budget > config.hard_capital_cap_usd
        ):
            budget = config.hard_capital_cap_usd
        allocated = _quantize_penny(budget)
        slot_budget = _quantize_penny(allocated / Decimal(config.max_positions))
    return allocated, slot_budget


def evaluate_path_a_decision(
    *,
    session_date: date,
    evaluated_at_utc: datetime,
    account_equity_usd: Decimal,
    snapshots_by_symbol: Mapping[str, PathASymbolSnapshot],
    open_positions: Sequence[PathAOpenPosition],
    config: PathAConfig | None = None,
) -> PathADecisionPlan:
    """Evaluate exact 15:50 ET Path A exits and entries deterministically."""
    cfg = config or PathAConfig()
    eval_utc = normalize_utc(evaluated_at_utc, "evaluated_at_utc")
    allocated_budget, slot_budget = compute_allocated_budget(
        account_equity_usd=account_equity_usd,
        config=cfg,
    )

    # Validate snapshot session dates and symbols
    for sym, snap in snapshots_by_symbol.items():
        if snap.symbol != sym:
            raise PathAStrategyError(f"SNAPSHOT_KEY_MISMATCH:{sym}:{snap.symbol}")
        if snap.session_date != session_date:
            raise PathAStrategyError(
                f"SNAPSHOT_DATE_MISMATCH:{sym}:{snap.session_date}:{session_date}"
            )

    held_by_symbol: dict[str, PathAOpenPosition] = {}
    for pos in open_positions:
        if pos.symbol in held_by_symbol:
            raise PathAStrategyError(f"DUPLICATE_OPEN_POSITION:{pos.symbol}")
        held_by_symbol[pos.symbol] = pos

    with localcontext(_FIXED_DECIMAL_CONTEXT):
        collar_mult_buy = _ONE + (cfg.limit_collar_bps / _TEN_THOUSAND)
        collar_mult_sell = _ONE - (cfg.limit_collar_bps / _TEN_THOUSAND)

    # 1. Exits first (strictly deterministic symbol order)
    exit_intents: list[PathAExitIntent] = []
    exiting_symbols: set[str] = set()
    for sym in sorted(held_by_symbol):
        pos = held_by_symbol[sym]
        snap = snapshots_by_symbol.get(sym)
        if snap is None:
            raise PathAStrategyError(f"MISSING_OPEN_POSITION_SNAPSHOT:{sym}")
        reason: PathAExitReason | None = None
        if snap.current_price > snap.prior_day_high:
            reason = PathAExitReason.PRIOR_DAY_HIGH_BREAK
        elif pos.trading_days_held >= cfg.max_hold_trading_days:
            reason = PathAExitReason.MAX_HOLD_EXPIRED
        if reason is not None:
            with localcontext(_FIXED_DECIMAL_CONTEXT):
                limit_px = _quantize_penny(snap.current_price * collar_mult_sell)
            intent_id = _stable_uuid5(
                "exit",
                (session_date.isoformat(), pos.position_id, sym, reason.value),
            )
            exit_intents.append(
                PathAExitIntent(
                    intent_id=intent_id,
                    position_id=pos.position_id,
                    symbol=sym,
                    shares=pos.shares,
                    reference_price=snap.current_price,
                    limit_price=limit_px,
                    reason=reason,
                    session_date=session_date,
                )
            )
            exiting_symbols.add(sym)

    # 2. Entries second: rank IBS <= threshold ascending, tie-break by symbol
    remaining_held = len(held_by_symbol) - len(exiting_symbols)
    open_slots = max(0, cfg.max_positions - remaining_held)

    watchlist: list[tuple[str, Decimal]] = []
    qualifying: list[tuple[Decimal, str, PathASymbolSnapshot]] = []
    rejected: list[PathARejectedCandidate] = []

    for sym in cfg.universe:
        snap = snapshots_by_symbol.get(sym)
        if snap is None:
            rejected.append(
                PathARejectedCandidate(symbol=sym, ibs=_HALF, reason="MISSING_SNAPSHOT")
            )
            continue
        ibs_val = snap.ibs
        watchlist.append((sym, ibs_val))
        if sym in held_by_symbol:
            continue
        if not snap.has_valid_range:
            rejected.append(
                PathARejectedCandidate(symbol=sym, ibs=ibs_val, reason="FLAT_DAY_RANGE")
            )
            continue
        if ibs_val > cfg.ibs_entry_threshold:
            continue
        spread = snap.spread_bps
        if spread is not None and spread > cfg.max_spread_bps:
            rejected.append(
                PathARejectedCandidate(
                    symbol=sym,
                    ibs=ibs_val,
                    reason=f"SPREAD_TOO_WIDE:{spread:.2f}bps",
                )
            )
            continue
        qualifying.append((ibs_val, sym, snap))

    qualifying.sort(key=lambda item: (item[0], item[1]))
    watchlist.sort(key=lambda item: (item[1], item[0]))

    entry_intents: list[PathAEntryIntent] = []
    for ibs_val, sym, snap in qualifying:
        if len(entry_intents) >= open_slots:
            rejected.append(
                PathARejectedCandidate(
                    symbol=sym, ibs=ibs_val, reason="MAX_POSITIONS_FULL"
                )
            )
            continue
        with localcontext(_FIXED_DECIMAL_CONTEXT):
            limit_px = _quantize_penny(snap.current_price * collar_mult_buy)
            if cfg.allow_fractional_shares:
                if slot_budget < cfg.min_order_notional_usd:
                    rejected.append(
                        PathARejectedCandidate(
                            symbol=sym,
                            ibs=ibs_val,
                            reason="INSUFFICIENT_SLOT_BUDGET_BELOW_MIN_NOTIONAL",
                        )
                    )
                    continue
                shares = (slot_budget / limit_px).quantize(
                    _SHARE_QUANT, rounding=ROUND_DOWN
                )
                if shares <= _ZERO:
                    rejected.append(
                        PathARejectedCandidate(
                            symbol=sym,
                            ibs=ibs_val,
                            reason="INSUFFICIENT_SLOT_BUDGET_FOR_FRACTIONAL_SHARE",
                        )
                    )
                    continue
            else:
                shares = (slot_budget / limit_px).to_integral_value(rounding=ROUND_DOWN)
                if shares < _ONE:
                    rejected.append(
                        PathARejectedCandidate(
                            symbol=sym,
                            ibs=ibs_val,
                            reason="INSUFFICIENT_SLOT_BUDGET_FOR_1_SHARE",
                        )
                    )
                    continue
        intent_id = _stable_uuid5(
            "entry",
            (session_date.isoformat(), sym, format(shares, "f"), str(limit_px)),
        )
        entry_intents.append(
            PathAEntryIntent(
                intent_id=intent_id,
                symbol=sym,
                shares=shares,
                reference_price=snap.current_price,
                limit_price=limit_px,
                ibs=ibs_val,
                slot_budget_usd=slot_budget,
                session_date=session_date,
            )
        )

    plan_id = _stable_uuid5(
        "plan",
        (
            session_date.isoformat(),
            str(allocated_budget),
            ",".join(i.intent_id for i in exit_intents),
            ",".join(i.intent_id for i in entry_intents),
        ),
    )
    return PathADecisionPlan(
        plan_id=plan_id,
        session_date=session_date,
        evaluated_at_utc=eval_utc,
        account_equity_usd=account_equity_usd,
        allocated_budget_usd=allocated_budget,
        slot_budget_usd=slot_budget,
        exit_intents=tuple(exit_intents),
        entry_intents=tuple(entry_intents),
        rejected_candidates=tuple(rejected),
        watchlist_ibs=tuple(watchlist),
    )
