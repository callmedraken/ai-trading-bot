"""Fail-closed supervised execution safety, no-resend store, and reconciliation."""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Protocol
from uuid import UUID

from trading_bot.domain import Symbol
from trading_bot.domain._validation import normalize_utc
from trading_bot.portfolio_manager.models import (
    AccountBinding,
    ObservationCondition,
    OrderCoverage,
    OrderOwnership,
    PortfolioObservation,
    _identity,
    canonical_decimal,
    decimal_multiply,
    decimal_subtract,
    decimal_sum,
)
from trading_bot.portfolio_manager.trading_window import (
    TradingWindowAssessment,
    TradingWindowError,
    TradingWindowEvaluator,
)

_ZERO = Decimal("0")
_HEX64 = re.compile(r"[0-9a-f]{64}\Z")
_SCHEMA = "portfolio-manager-supervised-execution/v1"
_REQUIRED_TABLES = frozenset(
    {
        "store_metadata",
        "broker_execution_intents",
        "broker_execution_events",
        "kill_switch_state",
    }
)
_STORE_METADATA_COLUMNS = frozenset({"name", "value"})
_INTENT_COLUMNS = frozenset(
    {
        "intent_id",
        "leg_id",
        "ref_id",
        "symbol",
        "side",
        "quantity",
        "limit_price",
        "order_notional",
        "preview_digest",
        "observation_snapshot_id",
        "status",
        "provider_order_id",
        "filled_quantity",
        "ambiguous_hold",
        "reason",
        "created_at",
        "updated_at",
    }
)
_EVENT_COLUMNS = frozenset(
    {
        "sequence",
        "event_type",
        "intent_id",
        "leg_id",
        "actor",
        "detail_json",
        "occurred_at",
    }
)
_KILL_SWITCH_COLUMNS = frozenset(
    {"id", "engaged", "reason", "updated_at", "updated_by"}
)
_DISPATCH_STATUSES = frozenset({"SUBMITTED", "AMBIGUOUS_HOLD", "REJECTED"})
_FILL_STATUSES = frozenset(
    {
        "SUBMITTED",
        "PARTIALLY_FILLED",
        "FILLED",
        "CANCELLED",
        "CANCELED",
        "REJECTED",
        "EXPIRED",
    }
)
_EPOCH_UTC = "1970-01-01T00:00:00+00:00"
_MAX_APPROVED_SYMBOLS = 20


class SupervisedExecutionError(RuntimeError):
    """Fail-closed supervised execution boundary violation or durable store failure."""


def _require_nonblank(value: str, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be a nonblank string")
    return value


def _require_hex64(value: str, field_name: str) -> str:
    if not isinstance(value, str) or _HEX64.fullmatch(value) is None:
        raise ValueError(f"{field_name} must be 64 lowercase hex characters")
    return value


def _require_bool(value: bool, field_name: str) -> bool:
    if type(value) is not bool:
        raise TypeError(f"{field_name} must be a bool")
    return value


def _require_int(value: int, field_name: str, *, minimum: int) -> int:
    if type(value) is not int:
        raise TypeError(f"{field_name} must be an int")
    if value < minimum:
        raise ValueError(f"{field_name} must be >= {minimum}")
    return value


def _require_finite_decimal(
    value: Decimal, field_name: str, *, allow_zero: bool
) -> Decimal:
    if not isinstance(value, Decimal):
        raise TypeError(f"{field_name} must be a Decimal")
    if not value.is_finite():
        raise ValueError(f"{field_name} must be finite")
    if allow_zero:
        if value < _ZERO:
            raise ValueError(f"{field_name} must be nonnegative")
    elif value <= _ZERO:
        raise ValueError(f"{field_name} must be positive")
    return _ZERO if value == _ZERO else value


def _canonical_json(payload: dict[str, object]) -> str:
    return json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    )


@dataclass(frozen=True, slots=True, kw_only=True)
class SupervisedExecutionPolicy:
    """Bounded, disarmed-by-default policy for supervised equity order execution."""

    live_order_dispatch_enabled: bool = False
    max_order_notional_usd: Decimal
    max_equity_drift_usd: Decimal = _ZERO
    approval_ttl_ns: int = 30_000_000_000
    approved_symbols: frozenset[Symbol]
    whole_shares_only: bool = True
    limit_orders_only: bool = True
    maximum_observation_age: timedelta = timedelta(minutes=5)

    def __post_init__(self) -> None:
        _require_bool(self.live_order_dispatch_enabled, "live_order_dispatch_enabled")
        object.__setattr__(
            self,
            "max_order_notional_usd",
            _require_finite_decimal(
                self.max_order_notional_usd,
                "max_order_notional_usd",
                allow_zero=False,
            ),
        )
        object.__setattr__(
            self,
            "max_equity_drift_usd",
            _require_finite_decimal(
                self.max_equity_drift_usd,
                "max_equity_drift_usd",
                allow_zero=True,
            ),
        )
        _require_int(self.approval_ttl_ns, "approval_ttl_ns", minimum=1)
        if not isinstance(self.approved_symbols, frozenset):
            raise TypeError("approved_symbols must be a frozenset[Symbol]")
        if not self.approved_symbols:
            raise ValueError("approved_symbols must be nonempty")
        if len(self.approved_symbols) > _MAX_APPROVED_SYMBOLS:
            raise ValueError(
                f"approved_symbols cannot exceed {_MAX_APPROVED_SYMBOLS} symbols"
            )
        if any(not isinstance(item, Symbol) for item in self.approved_symbols):
            raise TypeError("approved_symbols must contain Symbol values")
        _require_bool(self.whole_shares_only, "whole_shares_only")
        if self.whole_shares_only is not True:
            raise ValueError("whole_shares_only must be True")
        _require_bool(self.limit_orders_only, "limit_orders_only")
        if self.limit_orders_only is not True:
            raise ValueError("limit_orders_only must be True")
        if not isinstance(self.maximum_observation_age, timedelta):
            raise TypeError("maximum_observation_age must be a timedelta")
        if self.maximum_observation_age <= timedelta(0):
            raise ValueError("maximum_observation_age must be positive")


@dataclass(frozen=True, slots=True)
class SupervisedOrderIntent:
    """Single-leg regular-hours GFD limit or fractional dollar-amount market intent."""

    intent_id: str
    leg_id: str
    account_fingerprint: str
    symbol: Symbol
    side: str
    quantity: int | None = None
    limit_price: Decimal | None = None
    preview_digest: str = ""
    observation_snapshot_id: UUID | None = None
    time_in_force: str = "gfd"
    market_hours: str = "regular_hours"
    order_type: str = "limit"
    dollar_amount: Decimal | None = None

    def __post_init__(self) -> None:
        _require_nonblank(self.intent_id, "intent_id")
        try:
            parsed_intent = UUID(self.intent_id)
        except ValueError:
            raise ValueError("intent_id must be a valid UUID string") from None
        object.__setattr__(self, "intent_id", str(parsed_intent))
        _require_nonblank(self.leg_id, "leg_id")
        _require_hex64(self.account_fingerprint, "account_fingerprint")
        if not isinstance(self.symbol, Symbol):
            raise TypeError("symbol must be a Symbol")
        if self.side not in {"BUY", "SELL"}:
            raise ValueError("side must be 'BUY' or 'SELL'")
        _require_hex64(self.preview_digest, "preview_digest")
        if not isinstance(self.observation_snapshot_id, UUID):
            raise TypeError("observation_snapshot_id must be a UUID")
        if self.time_in_force != "gfd":
            raise ValueError("time_in_force must be 'gfd'")
        if self.market_hours != "regular_hours":
            raise ValueError("market_hours must be 'regular_hours'")
        if self.order_type not in {"limit", "market"}:
            raise ValueError("order_type must be 'limit' or 'market'")
        if self.order_type == "limit":
            if self.dollar_amount is not None:
                raise ValueError("dollar_amount must be None for limit orders")
            if self.quantity is None:
                raise ValueError("quantity is required for limit orders")
            _require_int(self.quantity, "quantity", minimum=1)
            if self.limit_price is None:
                raise ValueError("limit_price is required for limit orders")
            object.__setattr__(
                self,
                "limit_price",
                _require_finite_decimal(
                    self.limit_price, "limit_price", allow_zero=False
                ),
            )
        else:
            if self.quantity is not None:
                raise ValueError("quantity must be None for market orders")
            if self.limit_price is not None:
                raise ValueError("limit_price must be None for market orders")
            if self.dollar_amount is None:
                raise ValueError("dollar_amount is required for market orders")
            validated_amount = _require_finite_decimal(
                self.dollar_amount, "dollar_amount", allow_zero=False
            )
            if validated_amount < Decimal("1.00"):
                raise ValueError("dollar_amount must be >= 1.00")
            exp = validated_amount.as_tuple().exponent
            if isinstance(exp, int) and exp < -2:
                raise ValueError("dollar_amount must have at most 2 decimal places")
            object.__setattr__(self, "dollar_amount", validated_amount)

    @property
    def order_notional(self) -> Decimal:
        """Exact order notional computed without consulting ambient Decimal context."""
        if self.order_type == "market":
            assert self.dollar_amount is not None
            return self.dollar_amount
        assert self.quantity is not None and self.limit_price is not None
        return decimal_multiply(Decimal(self.quantity), self.limit_price)

    @property
    def ref_id(self) -> str:
        """Deterministic UUID5 from versioned canonical intent material."""
        return str(
            _identity(
                "supervised-order-ref",
                (
                    self.account_fingerprint,
                    self.intent_id,
                    self.leg_id,
                    self.preview_digest,
                ),
            )
        )


@dataclass(frozen=True, slots=True)
class SupervisedApproval:
    """Explicit bounded human approval tied to one intent and monotonic TTL."""

    intent: SupervisedOrderIntent
    approved_by: str
    approved_at: datetime
    approved_monotonic_ns: int
    ttl_ns: int

    def __post_init__(self) -> None:
        if not isinstance(self.intent, SupervisedOrderIntent):
            raise TypeError("intent must be a SupervisedOrderIntent")
        _require_nonblank(self.approved_by, "approved_by")
        object.__setattr__(
            self, "approved_at", normalize_utc(self.approved_at, "approved_at")
        )
        _require_int(self.approved_monotonic_ns, "approved_monotonic_ns", minimum=0)
        _require_int(self.ttl_ns, "ttl_ns", minimum=1)


@dataclass(frozen=True, slots=True)
class KillSwitchState:
    """Durable fail-closed emergency stop state."""

    engaged: bool
    reason: str | None
    updated_at: datetime
    updated_by: str

    def __post_init__(self) -> None:
        _require_bool(self.engaged, "engaged")
        if self.reason is not None:
            _require_nonblank(self.reason, "reason")
        if self.engaged and self.reason is None:
            raise ValueError("engaged kill switch requires a nonblank reason")
        object.__setattr__(
            self, "updated_at", normalize_utc(self.updated_at, "updated_at")
        )
        _require_nonblank(self.updated_by, "updated_by")


@dataclass(frozen=True, slots=True)
class ReconciliationGateReport:
    """Deterministic pre-dispatch broker reconciliation gate result."""

    clean: bool
    blockers: tuple[str, ...]
    out_of_band_order_ids: tuple[str, ...]
    working_partial_order_ids: tuple[str, ...]
    unsettled_sell_proceeds_blocked: bool
    equity_drift_usd: Decimal
    checked_at: datetime
    peer_bot_order_ids: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _require_bool(self.clean, "clean")
        blockers = tuple(self.blockers)
        out_of_band = tuple(self.out_of_band_order_ids)
        working_partial = tuple(self.working_partial_order_ids)
        peer_bot = tuple(self.peer_bot_order_ids)
        for label, group in (
            ("blockers", blockers),
            ("out_of_band_order_ids", out_of_band),
            ("working_partial_order_ids", working_partial),
            ("peer_bot_order_ids", peer_bot),
        ):
            for item in group:
                _require_nonblank(item, label)
        _require_bool(
            self.unsettled_sell_proceeds_blocked, "unsettled_sell_proceeds_blocked"
        )
        object.__setattr__(
            self,
            "equity_drift_usd",
            _require_finite_decimal(
                self.equity_drift_usd, "equity_drift_usd", allow_zero=True
            ),
        )
        object.__setattr__(
            self, "checked_at", normalize_utc(self.checked_at, "checked_at")
        )
        if self.clean and (
            blockers
            or out_of_band
            or working_partial
            or self.unsettled_sell_proceeds_blocked
        ):
            raise ValueError("clean reconciliation report cannot contain blockers")
        object.__setattr__(self, "blockers", blockers)
        object.__setattr__(self, "out_of_band_order_ids", out_of_band)
        object.__setattr__(self, "working_partial_order_ids", working_partial)
        object.__setattr__(self, "peer_bot_order_ids", peer_bot)


@dataclass(frozen=True, slots=True)
class SupervisedDispatchResult:
    """Result of one supervised order dispatch attempt."""

    intent_id: str
    leg_id: str
    ref_id: str
    status: str
    provider_order_id: str | None
    reason: str
    ambiguous_hold_latched: bool
    dispatched: bool

    def __post_init__(self) -> None:
        _require_nonblank(self.intent_id, "intent_id")
        _require_nonblank(self.leg_id, "leg_id")
        _require_nonblank(self.ref_id, "ref_id")
        if self.status not in _DISPATCH_STATUSES:
            raise ValueError(f"unsupported dispatch status: {self.status!r}")
        if self.provider_order_id is not None:
            _require_nonblank(self.provider_order_id, "provider_order_id")
        _require_nonblank(self.reason, "reason")
        _require_bool(self.ambiguous_hold_latched, "ambiguous_hold_latched")
        _require_bool(self.dispatched, "dispatched")


@dataclass(frozen=True, slots=True)
class StoredExecutionIntent:
    """Persisted intent reservation and lifecycle record."""

    intent_id: str
    leg_id: str
    ref_id: str
    symbol: Symbol
    side: str
    quantity: int | None
    limit_price: Decimal | None
    order_notional: Decimal
    preview_digest: str
    observation_snapshot_id: UUID
    status: str
    provider_order_id: str | None
    filled_quantity: int
    ambiguous_hold: bool
    reason: str | None
    created_at: datetime
    updated_at: datetime

    @property
    def order_type(self) -> str:
        """Infer order type from persisted quantity/limit_price fields."""
        return (
            "market" if self.quantity is None and self.limit_price is None else "limit"
        )

    @property
    def dollar_amount(self) -> Decimal | None:
        """Return dollar_amount for fractional market orders, else None."""
        return self.order_notional if self.order_type == "market" else None


class BrokerExecutionTransport(Protocol):
    """Injected broker transport boundary (fake in tests; no real credentials)."""

    def review_equity_order(
        self,
        *,
        account_fingerprint: str,
        symbol: str,
        side: str,
        quantity: int | None = None,
        limit_price: Decimal | None = None,
        time_in_force: str,
        market_hours: str,
        order_type: str = "limit",
        dollar_amount: Decimal | None = None,
    ) -> Mapping[str, object]: ...

    def place_equity_order(
        self,
        *,
        account_fingerprint: str,
        symbol: str,
        side: str,
        quantity: int | None = None,
        limit_price: Decimal | None = None,
        time_in_force: str,
        market_hours: str,
        ref_id: str,
        order_type: str = "limit",
        dollar_amount: Decimal | None = None,
    ) -> Mapping[str, object]: ...

    def cancel_equity_order(
        self,
        *,
        account_fingerprint: str,
        provider_order_id: str,
    ) -> Mapping[str, object]: ...


class _SupervisedStoreTransaction:
    def __init__(
        self, path: Path, account_fingerprint: str, *, read_only: bool = False
    ) -> None:
        self._path = path
        self._account_fingerprint = account_fingerprint
        self._read_only = read_only
        self._connection: sqlite3.Connection | None = None

    def __enter__(self) -> sqlite3.Connection:
        connection: sqlite3.Connection | None = None
        try:
            if not self._read_only:
                self._path.parent.mkdir(parents=True, exist_ok=True)
            connection = sqlite3.connect(self._path, timeout=2.0)
            connection.execute("PRAGMA busy_timeout = 2000")
            if self._read_only:
                connection.execute("PRAGMA query_only = ON")
                connection.execute("BEGIN")
                _validate_existing_schema(connection, self._account_fingerprint)
            else:
                connection.execute("PRAGMA journal_mode = DELETE")
                connection.execute("PRAGMA synchronous = FULL")
                connection.execute("BEGIN IMMEDIATE")
                _initialize_schema(connection, self._account_fingerprint)
        except SupervisedExecutionError:
            if connection is not None:
                connection.rollback()
                connection.close()
            raise
        except (OSError, sqlite3.Error):
            if connection is not None:
                connection.rollback()
                connection.close()
            raise SupervisedExecutionError(
                "supervised execution database is unavailable"
            ) from None
        self._connection = connection
        return connection

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: object | None,
    ) -> bool:
        connection = self._connection
        if connection is not None:
            try:
                if self._read_only or exc_type is not None:
                    connection.rollback()
                else:
                    connection.commit()
            except sqlite3.Error:
                connection.rollback()
                raise SupervisedExecutionError(
                    "supervised execution transaction failed"
                ) from None
            finally:
                connection.close()
        return False


def _initialize_schema(
    connection: sqlite3.Connection, account_fingerprint: str
) -> None:
    existing_tables = {
        row[0]
        for row in connection.execute(
            "SELECT name FROM sqlite_master "
            "WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
    }
    if not existing_tables:
        connection.execute(
            "CREATE TABLE store_metadata (name TEXT PRIMARY KEY, value TEXT NOT NULL)"
        )
        connection.execute(
            "CREATE TABLE broker_execution_intents ("
            "intent_id TEXT NOT NULL, "
            "leg_id TEXT NOT NULL, "
            "ref_id TEXT NOT NULL UNIQUE, "
            "symbol TEXT NOT NULL, "
            "side TEXT NOT NULL CHECK(side IN ('BUY', 'SELL')), "
            "quantity INTEGER CHECK(quantity IS NULL OR quantity > 0), "
            "limit_price TEXT, "
            "order_notional TEXT NOT NULL, "
            "preview_digest TEXT NOT NULL, "
            "observation_snapshot_id TEXT NOT NULL, "
            "status TEXT NOT NULL, "
            "provider_order_id TEXT, "
            "filled_quantity INTEGER NOT NULL DEFAULT 0 CHECK(filled_quantity >= 0), "
            "ambiguous_hold INTEGER NOT NULL DEFAULT 0 "
            "CHECK(ambiguous_hold IN (0, 1)), "
            "reason TEXT, "
            "created_at TEXT NOT NULL, "
            "updated_at TEXT NOT NULL, "
            "PRIMARY KEY (intent_id, leg_id))"
        )
        connection.execute(
            "CREATE TABLE broker_execution_events ("
            "sequence INTEGER PRIMARY KEY AUTOINCREMENT, "
            "event_type TEXT NOT NULL, "
            "intent_id TEXT, "
            "leg_id TEXT, "
            "actor TEXT, "
            "detail_json TEXT NOT NULL, "
            "occurred_at TEXT NOT NULL)"
        )
        connection.execute(
            "CREATE TABLE kill_switch_state ("
            "id INTEGER PRIMARY KEY CHECK (id = 1), "
            "engaged INTEGER NOT NULL CHECK (engaged IN (0, 1)), "
            "reason TEXT, "
            "updated_at TEXT NOT NULL, "
            "updated_by TEXT NOT NULL)"
        )
        connection.executemany(
            "INSERT INTO store_metadata (name, value) VALUES (?, ?)",
            (("schema", _SCHEMA), ("account_fingerprint", account_fingerprint)),
        )
        connection.execute(
            "INSERT INTO kill_switch_state "
            "(id, engaged, reason, updated_at, updated_by) "
            "VALUES (1, 0, NULL, ?, 'system')",
            (_EPOCH_UTC,),
        )
        return

    _validate_existing_schema(
        connection, account_fingerprint, existing_tables=existing_tables
    )


def _validate_existing_schema(
    connection: sqlite3.Connection,
    account_fingerprint: str,
    *,
    existing_tables: set[str] | None = None,
) -> None:
    if existing_tables is None:
        existing_tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master "
                "WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        }
    if frozenset(existing_tables) != _REQUIRED_TABLES:
        raise SupervisedExecutionError(
            "supervised execution database schema is incomplete"
        )
    metadata = dict(
        connection.execute("SELECT name, value FROM store_metadata").fetchall()
    )
    if (
        metadata.get("schema") != _SCHEMA
        or metadata.get("account_fingerprint") != account_fingerprint
    ):
        raise SupervisedExecutionError(
            "supervised execution database identity or schema mismatch"
        )
    _require_columns(connection, "store_metadata", _STORE_METADATA_COLUMNS)
    _require_columns(connection, "broker_execution_intents", _INTENT_COLUMNS)
    _require_columns(connection, "broker_execution_events", _EVENT_COLUMNS)
    _require_columns(connection, "kill_switch_state", _KILL_SWITCH_COLUMNS)
    row = connection.execute("SELECT id FROM kill_switch_state WHERE id = 1").fetchone()
    if row is None:
        raise SupervisedExecutionError("kill_switch_state row is missing")


def _require_columns(
    connection: sqlite3.Connection, table: str, expected: frozenset[str]
) -> None:
    columns = {
        row[1] for row in connection.execute(f"PRAGMA table_info({table})").fetchall()
    }
    if columns != expected:
        raise SupervisedExecutionError(
            f"supervised execution table {table} schema mismatch"
        )


def _append_event(
    connection: sqlite3.Connection,
    *,
    event_type: str,
    intent_id: str | None,
    leg_id: str | None,
    actor: str | None,
    detail: dict[str, object],
    occurred_at: datetime,
) -> None:
    connection.execute(
        "INSERT INTO broker_execution_events "
        "(event_type, intent_id, leg_id, actor, detail_json, occurred_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (
            event_type,
            intent_id,
            leg_id,
            actor,
            _canonical_json(detail),
            occurred_at.astimezone(UTC).isoformat(),
        ),
    )


def _read_kill_switch(connection: sqlite3.Connection) -> KillSwitchState:
    row = connection.execute(
        "SELECT engaged, reason, updated_at, updated_by "
        "FROM kill_switch_state WHERE id = 1"
    ).fetchone()
    if row is None:
        raise SupervisedExecutionError("kill_switch_state row is missing")
    engaged_raw, reason, updated_at_raw, updated_by = row
    if type(engaged_raw) is not int or engaged_raw not in (0, 1):
        raise SupervisedExecutionError("stored kill switch flag is malformed")
    try:
        return KillSwitchState(
            engaged=(engaged_raw == 1),
            reason=None if reason is None else str(reason),
            updated_at=datetime.fromisoformat(str(updated_at_raw)),
            updated_by=str(updated_by),
        )
    except (TypeError, ValueError) as exc:
        raise SupervisedExecutionError("stored kill switch state is malformed") from exc


def _has_ambiguous_hold(connection: sqlite3.Connection) -> bool:
    row = connection.execute(
        "SELECT 1 FROM broker_execution_intents "
        "WHERE ambiguous_hold = 1 OR status IN ('AMBIGUOUS_HOLD', 'RESERVED') LIMIT 1"
    ).fetchone()
    return row is not None


def _row_to_stored_intent(row: tuple[object, ...]) -> StoredExecutionIntent:
    (
        intent_id,
        leg_id,
        ref_id,
        symbol_raw,
        side,
        quantity,
        limit_price_raw,
        order_notional_raw,
        preview_digest,
        snapshot_id_raw,
        status,
        provider_order_id,
        filled_quantity,
        ambiguous_hold_raw,
        reason,
        created_at_raw,
        updated_at_raw,
    ) = row
    if (quantity is None) != (limit_price_raw is None):
        raise SupervisedExecutionError(
            "stored intent quantity/limit_price is malformed"
        )
    if quantity is not None:
        if type(quantity) is not int or quantity <= 0:
            raise SupervisedExecutionError("stored intent quantity is malformed")
        if type(filled_quantity) is not int or not 0 <= filled_quantity <= quantity:
            raise SupervisedExecutionError("stored intent filled_quantity is malformed")
    elif type(filled_quantity) is not int or filled_quantity < 0:
        raise SupervisedExecutionError("stored intent filled_quantity is malformed")
    if type(ambiguous_hold_raw) is not int or ambiguous_hold_raw not in (0, 1):
        raise SupervisedExecutionError("stored intent ambiguous_hold flag is malformed")
    try:
        return StoredExecutionIntent(
            intent_id=str(intent_id),
            leg_id=str(leg_id),
            ref_id=str(ref_id),
            symbol=Symbol(str(symbol_raw)),
            side=str(side),
            quantity=quantity,
            limit_price=(
                None if limit_price_raw is None else Decimal(str(limit_price_raw))
            ),
            order_notional=Decimal(str(order_notional_raw)),
            preview_digest=str(preview_digest),
            observation_snapshot_id=UUID(str(snapshot_id_raw)),
            status=str(status),
            provider_order_id=(
                None if provider_order_id is None else str(provider_order_id)
            ),
            filled_quantity=filled_quantity,
            ambiguous_hold=(ambiguous_hold_raw == 1),
            reason=None if reason is None else str(reason),
            created_at=normalize_utc(
                datetime.fromisoformat(str(created_at_raw)), "created_at"
            ),
            updated_at=normalize_utc(
                datetime.fromisoformat(str(updated_at_raw)), "updated_at"
            ),
        )
    except Exception as exc:
        raise SupervisedExecutionError("stored execution intent is malformed") from exc


_INTENT_SELECT = (
    "SELECT intent_id, leg_id, ref_id, symbol, side, quantity, limit_price, "
    "order_notional, preview_digest, observation_snapshot_id, status, "
    "provider_order_id, filled_quantity, ambiguous_hold, reason, created_at, "
    "updated_at "
    "FROM broker_execution_intents"
)


class SupervisedExecutionStore:
    """Account-namespaced SQLite durability for supervised intents and kill switch."""

    def __init__(self, state_root: str | Path, account_fingerprint: str) -> None:
        if not isinstance(state_root, (str, Path)) or not str(state_root).strip():
            raise ValueError("state_root must be a nonblank path")
        _require_hex64(account_fingerprint, "account_fingerprint")
        self._account_fingerprint = account_fingerprint
        self._path = (
            Path(state_root).expanduser()
            / account_fingerprint
            / "supervised-execution.sqlite3"
        )

    @property
    def path(self) -> Path:
        """Return the account-namespaced database path without opening it."""
        return self._path

    @property
    def account_fingerprint(self) -> str:
        """Return the bound account fingerprint."""
        return self._account_fingerprint

    def _transaction(self, *, read_only: bool = False) -> _SupervisedStoreTransaction:
        return _SupervisedStoreTransaction(
            self._path, self._account_fingerprint, read_only=read_only
        )

    def kill_switch_state(self) -> KillSwitchState:
        if not self._path.exists():
            return KillSwitchState(
                engaged=False,
                reason=None,
                updated_at=datetime.fromisoformat(_EPOCH_UTC),
                updated_by="system",
            )
        with self._transaction(read_only=True) as connection:
            return _read_kill_switch(connection)

    def engage_kill_switch(
        self, reason: str, *, actor: str, at: datetime
    ) -> KillSwitchState:
        _require_nonblank(reason, "reason")
        _require_nonblank(actor, "actor")
        at_utc = normalize_utc(at, "at")
        with self._transaction() as connection:
            connection.execute(
                "UPDATE kill_switch_state "
                "SET engaged = 1, reason = ?, updated_at = ?, updated_by = ? "
                "WHERE id = 1",
                (reason, at_utc.isoformat(), actor),
            )
            _append_event(
                connection,
                event_type="KILL_SWITCH_ENGAGED",
                intent_id=None,
                leg_id=None,
                actor=actor,
                detail={"reason": reason},
                occurred_at=at_utc,
            )
            return _read_kill_switch(connection)

    def reset_kill_switch(self, *, actor: str, at: datetime) -> KillSwitchState:
        _require_nonblank(actor, "actor")
        at_utc = normalize_utc(at, "at")
        with self._transaction() as connection:
            if _has_ambiguous_hold(connection):
                raise SupervisedExecutionError("AMBIGUOUS_HOLD_ACTIVE")
            connection.execute(
                "UPDATE kill_switch_state "
                "SET engaged = 0, reason = NULL, updated_at = ?, updated_by = ? "
                "WHERE id = 1",
                (at_utc.isoformat(), actor),
            )
            _append_event(
                connection,
                event_type="KILL_SWITCH_RESET",
                intent_id=None,
                leg_id=None,
                actor=actor,
                detail={},
                occurred_at=at_utc,
            )
            return _read_kill_switch(connection)

    def has_ambiguous_hold(self) -> bool:
        if not self._path.exists():
            return False
        with self._transaction(read_only=True) as connection:
            return _has_ambiguous_hold(connection)

    def reserve_intent(
        self, intent: SupervisedOrderIntent, *, at: datetime
    ) -> StoredExecutionIntent:
        if not isinstance(intent, SupervisedOrderIntent):
            raise TypeError("intent must be a SupervisedOrderIntent")
        if intent.account_fingerprint != self._account_fingerprint:
            raise SupervisedExecutionError("ACCOUNT_FINGERPRINT_MISMATCH")
        at_utc = normalize_utc(at, "at")
        at_iso = at_utc.isoformat()
        with self._transaction() as connection:
            if _read_kill_switch(connection).engaged:
                raise SupervisedExecutionError("KILL_SWITCH_ENGAGED")
            if _has_ambiguous_hold(connection):
                raise SupervisedExecutionError("AMBIGUOUS_HOLD_ACTIVE")
            existing = connection.execute(
                "SELECT 1 FROM broker_execution_intents "
                "WHERE (intent_id = ? AND leg_id = ?) OR ref_id = ? LIMIT 1",
                (intent.intent_id, intent.leg_id, intent.ref_id),
            ).fetchone()
            if existing is not None:
                raise SupervisedExecutionError("DUPLICATE_ORDER_INTENT")
            connection.execute(
                "INSERT INTO broker_execution_intents ("
                "intent_id, leg_id, ref_id, symbol, side, quantity, limit_price, "
                "order_notional, preview_digest, observation_snapshot_id, status, "
                "provider_order_id, filled_quantity, ambiguous_hold, reason, "
                "created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'RESERVED', NULL, 0, 0, "
                "'RESERVED', ?, ?)",
                (
                    intent.intent_id,
                    intent.leg_id,
                    intent.ref_id,
                    str(intent.symbol),
                    intent.side,
                    intent.quantity,
                    (
                        None
                        if intent.limit_price is None
                        else canonical_decimal(intent.limit_price)
                    ),
                    canonical_decimal(intent.order_notional),
                    intent.preview_digest,
                    str(intent.observation_snapshot_id),
                    at_iso,
                    at_iso,
                ),
            )
            _append_event(
                connection,
                event_type="INTENT_RESERVED",
                intent_id=intent.intent_id,
                leg_id=intent.leg_id,
                actor="coordinator",
                detail={
                    "ref_id": intent.ref_id,
                    "symbol": str(intent.symbol),
                    "side": intent.side,
                    "order_type": intent.order_type,
                    "quantity": intent.quantity,
                    "limit_price": (
                        None
                        if intent.limit_price is None
                        else canonical_decimal(intent.limit_price)
                    ),
                    "dollar_amount": (
                        None
                        if intent.dollar_amount is None
                        else canonical_decimal(intent.dollar_amount)
                    ),
                },
                occurred_at=at_utc,
            )
            row = connection.execute(
                f"{_INTENT_SELECT} WHERE intent_id = ? AND leg_id = ?",
                (intent.intent_id, intent.leg_id),
            ).fetchone()
            assert row is not None
            return _row_to_stored_intent(row)

    def mark_submitted(
        self,
        intent_id: str,
        leg_id: str,
        *,
        provider_order_id: str,
        at: datetime,
    ) -> StoredExecutionIntent:
        _require_nonblank(intent_id, "intent_id")
        _require_nonblank(leg_id, "leg_id")
        provider_id = _require_nonblank(provider_order_id, "provider_order_id").strip()
        at_utc = normalize_utc(at, "at")
        with self._transaction() as connection:
            row = connection.execute(
                f"{_INTENT_SELECT} WHERE intent_id = ? AND leg_id = ?",
                (intent_id, leg_id),
            ).fetchone()
            if row is None:
                raise SupervisedExecutionError("INTENT_NOT_FOUND")
            stored = _row_to_stored_intent(row)
            if stored.status != "RESERVED" or stored.ambiguous_hold:
                raise SupervisedExecutionError(
                    f"cannot mark_submitted from status {stored.status}"
                )
            connection.execute(
                "UPDATE broker_execution_intents "
                "SET status = 'SUBMITTED', provider_order_id = ?, "
                "reason = 'SUBMITTED', updated_at = ? "
                "WHERE intent_id = ? AND leg_id = ?",
                (provider_id, at_utc.isoformat(), intent_id, leg_id),
            )
            _append_event(
                connection,
                event_type="INTENT_SUBMITTED",
                intent_id=intent_id,
                leg_id=leg_id,
                actor="coordinator",
                detail={"provider_order_id": provider_id},
                occurred_at=at_utc,
            )
            updated = connection.execute(
                f"{_INTENT_SELECT} WHERE intent_id = ? AND leg_id = ?",
                (intent_id, leg_id),
            ).fetchone()
            assert updated is not None
            return _row_to_stored_intent(updated)

    def mark_rejected(
        self,
        intent_id: str,
        leg_id: str,
        *,
        reason: str,
        provider_order_id: str | None = None,
        at: datetime,
    ) -> StoredExecutionIntent:
        _require_nonblank(intent_id, "intent_id")
        _require_nonblank(leg_id, "leg_id")
        _require_nonblank(reason, "reason")
        provider_id: str | None = None
        if provider_order_id is not None:
            provider_id = _require_nonblank(
                provider_order_id, "provider_order_id"
            ).strip()
        at_utc = normalize_utc(at, "at")
        with self._transaction() as connection:
            row = connection.execute(
                f"{_INTENT_SELECT} WHERE intent_id = ? AND leg_id = ?",
                (intent_id, leg_id),
            ).fetchone()
            if row is None:
                raise SupervisedExecutionError("INTENT_NOT_FOUND")
            stored = _row_to_stored_intent(row)
            if stored.status != "RESERVED" or stored.ambiguous_hold:
                raise SupervisedExecutionError(
                    f"cannot mark_rejected from status {stored.status}"
                )
            connection.execute(
                "UPDATE broker_execution_intents "
                "SET status = 'REJECTED', provider_order_id = ?, "
                "ambiguous_hold = 0, reason = ?, updated_at = ? "
                "WHERE intent_id = ? AND leg_id = ?",
                (provider_id, reason, at_utc.isoformat(), intent_id, leg_id),
            )
            _append_event(
                connection,
                event_type="INTENT_REJECTED",
                intent_id=intent_id,
                leg_id=leg_id,
                actor="coordinator",
                detail={"reason": reason, "provider_order_id": provider_id},
                occurred_at=at_utc,
            )
            updated = connection.execute(
                f"{_INTENT_SELECT} WHERE intent_id = ? AND leg_id = ?",
                (intent_id, leg_id),
            ).fetchone()
            assert updated is not None
            return _row_to_stored_intent(updated)

    def mark_ambiguous_hold(
        self,
        intent_id: str,
        leg_id: str,
        *,
        reason: str,
        at: datetime,
    ) -> StoredExecutionIntent:
        _require_nonblank(intent_id, "intent_id")
        _require_nonblank(leg_id, "leg_id")
        _require_nonblank(reason, "reason")
        at_utc = normalize_utc(at, "at")
        with self._transaction() as connection:
            row = connection.execute(
                f"{_INTENT_SELECT} WHERE intent_id = ? AND leg_id = ?",
                (intent_id, leg_id),
            ).fetchone()
            if row is None:
                raise SupervisedExecutionError("INTENT_NOT_FOUND")
            connection.execute(
                "UPDATE broker_execution_intents "
                "SET status = 'AMBIGUOUS_HOLD', ambiguous_hold = 1, "
                "reason = ?, updated_at = ? "
                "WHERE intent_id = ? AND leg_id = ?",
                (reason, at_utc.isoformat(), intent_id, leg_id),
            )
            _append_event(
                connection,
                event_type="AMBIGUOUS_HOLD_LATCHED",
                intent_id=intent_id,
                leg_id=leg_id,
                actor="coordinator",
                detail={"reason": reason},
                occurred_at=at_utc,
            )
            updated = connection.execute(
                f"{_INTENT_SELECT} WHERE intent_id = ? AND leg_id = ?",
                (intent_id, leg_id),
            ).fetchone()
            assert updated is not None
            return _row_to_stored_intent(updated)

    def record_fill_progress(
        self,
        intent_id: str,
        leg_id: str,
        *,
        filled_quantity: int,
        status: str,
        at: datetime,
        filled_shares: Decimal | None = None,
    ) -> StoredExecutionIntent:
        _require_nonblank(intent_id, "intent_id")
        _require_nonblank(leg_id, "leg_id")
        _require_int(filled_quantity, "filled_quantity", minimum=0)
        if filled_shares is not None:
            if (
                not isinstance(filled_shares, Decimal)
                or not filled_shares.is_finite()
                or filled_shares < _ZERO
            ):
                raise SupervisedExecutionError(
                    "filled_shares must be a finite non-negative Decimal"
                )
        normalized_status = _require_nonblank(status, "status").strip().upper()
        if normalized_status not in _FILL_STATUSES:
            raise SupervisedExecutionError(
                f"unsupported fill progress status: {status!r}"
            )
        at_utc = normalize_utc(at, "at")
        with self._transaction() as connection:
            row = connection.execute(
                f"{_INTENT_SELECT} WHERE intent_id = ? AND leg_id = ?",
                (intent_id, leg_id),
            ).fetchone()
            if row is None:
                raise SupervisedExecutionError("INTENT_NOT_FOUND")
            stored = _row_to_stored_intent(row)
            if stored.status == "RESERVED":
                raise SupervisedExecutionError(
                    "cannot record fill progress for unsubmitted RESERVED intent"
                )
            if filled_quantity < stored.filled_quantity:
                raise SupervisedExecutionError("FILL_PROGRESS_NON_MONOTONIC")
            if stored.quantity is not None:
                if filled_quantity > stored.quantity:
                    raise SupervisedExecutionError("FILL_QUANTITY_EXCEEDS_REQUESTED")
                if normalized_status == "FILLED" and filled_quantity != stored.quantity:
                    raise SupervisedExecutionError(
                        "FILLED status requires filled_quantity == requested quantity"
                    )
                if normalized_status == "PARTIALLY_FILLED" and (
                    filled_quantity <= 0 or filled_quantity >= stored.quantity
                ):
                    raise SupervisedExecutionError(
                        "PARTIALLY_FILLED requires 0 < filled_quantity < "
                        "requested quantity"
                    )
            connection.execute(
                "UPDATE broker_execution_intents "
                "SET filled_quantity = ?, status = ?, updated_at = ? "
                "WHERE intent_id = ? AND leg_id = ?",
                (
                    filled_quantity,
                    normalized_status,
                    at_utc.isoformat(),
                    intent_id,
                    leg_id,
                ),
            )
            event_detail: dict[str, object] = {
                "previous_filled_quantity": stored.filled_quantity,
                "filled_quantity": filled_quantity,
                "status": normalized_status,
            }
            if filled_shares is not None:
                event_detail["filled_shares"] = canonical_decimal(filled_shares)
            _append_event(
                connection,
                event_type="FILL_PROGRESS",
                intent_id=intent_id,
                leg_id=leg_id,
                actor="reconciler",
                detail=event_detail,
                occurred_at=at_utc,
            )
            updated = connection.execute(
                f"{_INTENT_SELECT} WHERE intent_id = ? AND leg_id = ?",
                (intent_id, leg_id),
            ).fetchone()
            assert updated is not None
            return _row_to_stored_intent(updated)

    def clear_ambiguous_hold(
        self,
        intent_id: str,
        leg_id: str,
        *,
        actor: str,
        resolution_note: str,
        at: datetime,
    ) -> StoredExecutionIntent:
        _require_nonblank(intent_id, "intent_id")
        _require_nonblank(leg_id, "leg_id")
        _require_nonblank(actor, "actor")
        _require_nonblank(resolution_note, "resolution_note")
        at_utc = normalize_utc(at, "at")
        with self._transaction() as connection:
            row = connection.execute(
                f"{_INTENT_SELECT} WHERE intent_id = ? AND leg_id = ?",
                (intent_id, leg_id),
            ).fetchone()
            if row is None:
                raise SupervisedExecutionError("INTENT_NOT_FOUND")
            stored = _row_to_stored_intent(row)
            if not stored.ambiguous_hold and stored.status not in {
                "AMBIGUOUS_HOLD",
                "RESERVED",
            }:
                raise SupervisedExecutionError("NO_AMBIGUOUS_HOLD")
            next_status = (
                "RESOLVED"
                if stored.status in {"AMBIGUOUS_HOLD", "RESERVED"}
                else stored.status
            )
            connection.execute(
                "UPDATE broker_execution_intents "
                "SET ambiguous_hold = 0, status = ?, reason = ?, updated_at = ? "
                "WHERE intent_id = ? AND leg_id = ?",
                (next_status, resolution_note, at_utc.isoformat(), intent_id, leg_id),
            )
            _append_event(
                connection,
                event_type="AMBIGUOUS_HOLD_CLEARED",
                intent_id=intent_id,
                leg_id=leg_id,
                actor=actor,
                detail={"resolution_note": resolution_note},
                occurred_at=at_utc,
            )
            updated = connection.execute(
                f"{_INTENT_SELECT} WHERE intent_id = ? AND leg_id = ?",
                (intent_id, leg_id),
            ).fetchone()
            assert updated is not None
            return _row_to_stored_intent(updated)

    def known_order_identities(self) -> tuple[frozenset[str], frozenset[str]]:
        if not self._path.exists():
            return frozenset(), frozenset()
        with self._transaction(read_only=True) as connection:
            rows = connection.execute(
                "SELECT provider_order_id, ref_id FROM broker_execution_intents"
            ).fetchall()
        provider_ids = frozenset(
            str(row[0]) for row in rows if row[0] is not None and str(row[0]).strip()
        )
        ref_ids = frozenset(str(row[1]) for row in rows)
        return provider_ids, ref_ids

    def get_intent(self, intent_id: str, leg_id: str) -> StoredExecutionIntent | None:
        _require_nonblank(intent_id, "intent_id")
        _require_nonblank(leg_id, "leg_id")
        if not self._path.exists():
            return None
        with self._transaction(read_only=True) as connection:
            row = connection.execute(
                f"{_INTENT_SELECT} WHERE intent_id = ? AND leg_id = ?",
                (intent_id, leg_id),
            ).fetchone()
        return None if row is None else _row_to_stored_intent(row)

    def list_intents(self) -> tuple[StoredExecutionIntent, ...]:
        if not self._path.exists():
            return ()
        with self._transaction(read_only=True) as connection:
            rows = connection.execute(f"{_INTENT_SELECT} ORDER BY rowid ASC").fetchall()
        return tuple(_row_to_stored_intent(row) for row in rows)


def _review_response_has_blocking_rejection(response: Mapping[str, object]) -> bool:
    containers: list[Mapping[str, object]] = [response]
    nested_data = response.get("data")
    if isinstance(nested_data, Mapping):
        containers.append(nested_data)
    for container in containers:
        if container.get("ok") is False or container.get("approved") is False:
            return True
        raw_status = container.get("status")
        if isinstance(raw_status, str) and raw_status.strip().casefold() in {
            "rejected",
            "failed",
            "blocked",
            "error",
        }:
            return True
        for key in ("rejections", "errors", "blockers"):
            items = container.get(key)
            if isinstance(items, (list, tuple, set, frozenset)) and len(items) > 0:
                return True
        order_checks = container.get("order_checks")
        if isinstance(order_checks, (list, tuple)):
            for check in order_checks:
                if not isinstance(check, Mapping):
                    continue
                if check.get("blocking") is True:
                    return True
                check_status = check.get("status") or check.get("result")
                if isinstance(
                    check_status, str
                ) and check_status.strip().casefold() in {
                    "failed",
                    "rejected",
                    "blocked",
                    "error",
                }:
                    return True
    return False


class SupervisedExecutionCoordinator:
    """Fail-closed coordinator for order authorization, reconciliation, and dispatch."""

    def __init__(
        self,
        *,
        account_binding: AccountBinding,
        policy: SupervisedExecutionPolicy,
        store: SupervisedExecutionStore,
        transport: BrokerExecutionTransport,
        enforce_trading_window: bool = False,
        trading_window_evaluator: TradingWindowEvaluator | None = None,
    ) -> None:
        if not isinstance(account_binding, AccountBinding):
            raise TypeError("account_binding must be an AccountBinding")
        if not isinstance(policy, SupervisedExecutionPolicy):
            raise TypeError("policy must be a SupervisedExecutionPolicy")
        if not isinstance(store, SupervisedExecutionStore):
            raise TypeError("store must be a SupervisedExecutionStore")
        if store.account_fingerprint != account_binding.fingerprint:
            raise SupervisedExecutionError("ACCOUNT_FINGERPRINT_MISMATCH")
        for method_name in (
            "review_equity_order",
            "place_equity_order",
            "cancel_equity_order",
        ):
            if not callable(getattr(transport, method_name, None)):
                raise TypeError(f"transport must implement callable {method_name}")
        _require_bool(enforce_trading_window, "enforce_trading_window")
        if trading_window_evaluator is not None and not isinstance(
            trading_window_evaluator, TradingWindowEvaluator
        ):
            raise TypeError(
                "trading_window_evaluator must be a TradingWindowEvaluator or None"
            )
        self._account_binding = account_binding
        self._policy = policy
        self._store = store
        self._transport = transport
        self._enforce_trading_window = enforce_trading_window
        self._trading_window_evaluator = (
            TradingWindowEvaluator()
            if trading_window_evaluator is None
            else trading_window_evaluator
        )

    @property
    def account_binding(self) -> AccountBinding:
        return self._account_binding

    @property
    def policy(self) -> SupervisedExecutionPolicy:
        return self._policy

    @property
    def store(self) -> SupervisedExecutionStore:
        return self._store

    def evaluate_trading_window(self, now_utc: datetime) -> TradingWindowAssessment:
        return self._trading_window_evaluator.evaluate(now_utc)

    def engage_kill_switch(
        self, reason: str, *, actor: str, at: datetime
    ) -> KillSwitchState:
        return self._store.engage_kill_switch(reason, actor=actor, at=at)

    def reset_kill_switch(
        self,
        *,
        actor: str,
        at: datetime,
        reconciliation_report: ReconciliationGateReport,
    ) -> KillSwitchState:
        if not isinstance(reconciliation_report, ReconciliationGateReport):
            raise TypeError("reconciliation_report must be a ReconciliationGateReport")
        if not reconciliation_report.clean or self._store.has_ambiguous_hold():
            raise SupervisedExecutionError("RECONCILIATION_NOT_CLEAN")
        return self._store.reset_kill_switch(actor=actor, at=at)

    def reconcile_broker_state(
        self,
        observation: PortfolioObservation,
        *,
        as_of: datetime,
        peer_bot_order_ids: Collection[str] | None = None,
    ) -> ReconciliationGateReport:
        if not isinstance(observation, PortfolioObservation):
            raise TypeError("observation must be a PortfolioObservation")
        checked_at = normalize_utc(as_of, "as_of")
        blockers: list[str] = []

        if (
            not observation.coverage.account_bound
            or observation.account_fingerprint != self._account_binding.fingerprint
            or observation.observed_account_fingerprint
            != self._account_binding.fingerprint
        ):
            blockers.append("ACCOUNT_FINGERPRINT_MISMATCH")

        observation_age = checked_at - observation.observed_at
        if (
            observation_age < timedelta(0)
            or observation_age > self._policy.maximum_observation_age
        ):
            blockers.append("OBSERVATION_STALE")

        coverage = observation.coverage
        if not (
            coverage.portfolio_complete
            and coverage.positions_complete
            and coverage.quotes_complete
            and coverage.pagination_complete
        ):
            blockers.append("INCOMPLETE_OBSERVATION_COVERAGE")
        if coverage.order_scope in {
            OrderCoverage.UNKNOWN,
            OrderCoverage.NOT_AVAILABLE,
        }:
            blockers.append("ORDER_COVERAGE_UNAVAILABLE")

        if ObservationCondition.DUPLICATE_ORDER_ID in observation.conditions:
            blockers.append("DUPLICATE_ORDER_ID")

        known_provider_ids, known_ref_ids = self._store.known_order_identities()
        verified_peer_ids: frozenset[str] = (
            frozenset(
                _require_nonblank(item, "peer_bot_order_ids")
                for item in peer_bot_order_ids
            )
            if peer_bot_order_ids is not None
            else frozenset()
        )
        out_of_band_ids: list[str] = []
        working_partial_ids: list[str] = []
        recognized_peer_ids: list[str] = []

        for order in observation.orders:
            known_id = (
                order.order_id in known_provider_ids or order.order_id in known_ref_ids
            )
            is_verified_peer = (
                not known_id
                and order.order_id in verified_peer_ids
                and order.ownership is not OrderOwnership.EXTERNAL
                and not order.state_uncertain
            )
            if is_verified_peer:
                recognized_peer_ids.append(order.order_id)
                continue
            if (
                not known_id
                or order.ownership is OrderOwnership.EXTERNAL
                or order.state_uncertain
            ):
                out_of_band_ids.append(order.order_id)
            if order.state.casefold() == "partially_filled":
                working_partial_ids.append(order.order_id)

        unique_out_of_band = tuple(dict.fromkeys(out_of_band_ids))
        unique_partials = tuple(dict.fromkeys(working_partial_ids))
        unique_peers = tuple(dict.fromkeys(recognized_peer_ids))
        if unique_out_of_band:
            blockers.append("OUT_OF_BAND_OR_UNKNOWN_ORDERS")
        if unique_partials:
            blockers.append("WORKING_PARTIAL_FILLS")

        unsettled_sell_proceeds_blocked = (
            observation.unleveraged_buying_power is None
            or observation.cash is None
            or observation.unleveraged_buying_power < observation.cash
        )
        if unsettled_sell_proceeds_blocked:
            blockers.append("UNSETTLED_SELL_PROCEEDS_RISK")

        equity_diff = observation.broker_to_local_equity_difference
        if equity_diff is None:
            equity_drift_usd = _ZERO
            blockers.append("MISSING_EQUITY_VALUATION")
        else:
            equity_drift_usd = equity_diff.copy_abs()
            if equity_drift_usd > self._policy.max_equity_drift_usd:
                blockers.append("EQUITY_DRIFT_EXCEEDED")

        unique_blockers = tuple(dict.fromkeys(blockers))
        return ReconciliationGateReport(
            clean=(len(unique_blockers) == 0),
            blockers=unique_blockers,
            out_of_band_order_ids=unique_out_of_band,
            working_partial_order_ids=unique_partials,
            unsettled_sell_proceeds_blocked=unsettled_sell_proceeds_blocked,
            equity_drift_usd=equity_drift_usd,
            checked_at=checked_at,
            peer_bot_order_ids=unique_peers,
        )

    def authorize_order(
        self,
        intent: SupervisedOrderIntent,
        *,
        approved_by: str,
        approved_at: datetime,
        approved_monotonic_ns: int,
    ) -> SupervisedApproval:
        if not isinstance(intent, SupervisedOrderIntent):
            raise TypeError("intent must be a SupervisedOrderIntent")
        _require_nonblank(approved_by, "approved_by")
        approved_at_utc = normalize_utc(approved_at, "approved_at")
        _require_int(approved_monotonic_ns, "approved_monotonic_ns", minimum=0)

        if intent.account_fingerprint != self._account_binding.fingerprint:
            raise SupervisedExecutionError("ACCOUNT_FINGERPRINT_MISMATCH")
        if intent.symbol not in self._policy.approved_symbols:
            raise SupervisedExecutionError("SYMBOL_NOT_APPROVED")
        if intent.order_notional > self._policy.max_order_notional_usd:
            raise SupervisedExecutionError("ORDER_NOTIONAL_EXCEEDS_CAP")
        if self._store.kill_switch_state().engaged:
            raise SupervisedExecutionError("KILL_SWITCH_ENGAGED")
        if self._store.has_ambiguous_hold():
            raise SupervisedExecutionError("AMBIGUOUS_HOLD_ACTIVE")

        return SupervisedApproval(
            intent=intent,
            approved_by=approved_by,
            approved_at=approved_at_utc,
            approved_monotonic_ns=approved_monotonic_ns,
            ttl_ns=self._policy.approval_ttl_ns,
        )

    def dispatch_order(
        self,
        approval: SupervisedApproval,
        observation: PortfolioObservation,
        *,
        now_utc: datetime,
        now_monotonic_ns: int,
        peer_bot_order_ids: Collection[str] | None = None,
    ) -> SupervisedDispatchResult:
        if not isinstance(approval, SupervisedApproval):
            raise TypeError("approval must be a SupervisedApproval")
        if not isinstance(observation, PortfolioObservation):
            raise TypeError("observation must be a PortfolioObservation")
        now = normalize_utc(now_utc, "now_utc")
        _require_int(now_monotonic_ns, "now_monotonic_ns", minimum=0)

        intent = approval.intent

        def _rejected(reason: str) -> SupervisedDispatchResult:
            return SupervisedDispatchResult(
                intent_id=intent.intent_id,
                leg_id=intent.leg_id,
                ref_id=intent.ref_id,
                status="REJECTED",
                provider_order_id=None,
                reason=reason,
                ambiguous_hold_latched=False,
                dispatched=False,
            )

        if not self._policy.live_order_dispatch_enabled:
            return _rejected("LIVE_ORDER_DISPATCH_DISABLED")
        if intent.account_fingerprint != self._account_binding.fingerprint:
            return _rejected("ACCOUNT_FINGERPRINT_MISMATCH")
        if intent.symbol not in self._policy.approved_symbols:
            return _rejected("SYMBOL_NOT_APPROVED")
        if intent.order_notional > self._policy.max_order_notional_usd:
            return _rejected("ORDER_NOTIONAL_EXCEEDS_CAP")
        if self._store.kill_switch_state().engaged:
            return _rejected("KILL_SWITCH_ENGAGED")
        if self._store.has_ambiguous_hold():
            return _rejected("AMBIGUOUS_HOLD_ACTIVE")

        elapsed_ns = now_monotonic_ns - approval.approved_monotonic_ns
        effective_ttl_ns = min(approval.ttl_ns, self._policy.approval_ttl_ns)
        if elapsed_ns < 0 or elapsed_ns > effective_ttl_ns:
            return _rejected("APPROVAL_EXPIRED")

        if self._enforce_trading_window:
            try:
                window_assessment = self.evaluate_trading_window(now)
            except TradingWindowError:
                return _rejected("OUTSIDE_TRADING_WINDOW")
            if not window_assessment.is_within_trading_window:
                return _rejected("OUTSIDE_TRADING_WINDOW")

        report = self.reconcile_broker_state(
            observation, as_of=now, peer_bot_order_ids=peer_bot_order_ids
        )
        if not report.clean:
            return _rejected(f"RECONCILIATION_BLOCKED:{','.join(report.blockers)}")

        if intent.observation_snapshot_id != observation.snapshot_id:
            return _rejected("OBSERVATION_SNAPSHOT_MISMATCH")

        existing_intents = self._store.list_intents()
        for existing in existing_intents:
            if (
                existing.intent_id == intent.intent_id
                and existing.leg_id == intent.leg_id
            ) or existing.ref_id == intent.ref_id:
                return _rejected("DUPLICATE_ORDER_INTENT")

        open_statuses = {"RESERVED", "SUBMITTED", "PARTIALLY_FILLED"}
        if intent.side == "BUY":
            committed_buy = decimal_sum(
                [
                    (
                        existing.order_notional
                        if existing.quantity is None or existing.limit_price is None
                        else decimal_multiply(
                            Decimal(existing.quantity - existing.filled_quantity),
                            existing.limit_price,
                        )
                    )
                    for existing in existing_intents
                    if existing.side == "BUY"
                    and existing.status in open_statuses
                    and (
                        existing.quantity is None
                        or existing.quantity > existing.filled_quantity
                    )
                ]
            )
            available_bp = (
                None
                if observation.unleveraged_buying_power is None
                else decimal_subtract(
                    observation.unleveraged_buying_power, committed_buy
                )
            )
            if available_bp is None or available_bp < intent.order_notional:
                return _rejected("INSUFFICIENT_UNLEVERAGED_BUYING_POWER")
        else:
            available = _ZERO
            position_price: Decimal | None = None
            for position in observation.positions:
                if position.symbol == intent.symbol:
                    available = position.available_to_sell
                    position_price = position.current_price
                    break
            committed_sell = sum(
                (
                    existing.quantity - existing.filled_quantity
                    for existing in existing_intents
                    if existing.side == "SELL"
                    and existing.symbol == intent.symbol
                    and existing.status in open_statuses
                    and existing.quantity is not None
                    and existing.quantity > existing.filled_quantity
                ),
                start=0,
            )
            committed_sell_notional = decimal_sum(
                [
                    existing.order_notional
                    for existing in existing_intents
                    if existing.side == "SELL"
                    and existing.symbol == intent.symbol
                    and existing.status in open_statuses
                    and existing.quantity is None
                ]
            )
            effective_available = decimal_subtract(available, Decimal(committed_sell))
            if intent.order_type == "market":
                available_notional = (
                    _ZERO
                    if position_price is None
                    else decimal_subtract(
                        decimal_multiply(effective_available, position_price),
                        committed_sell_notional,
                    )
                )
                if available_notional < intent.order_notional:
                    return _rejected("INSUFFICIENT_AVAILABLE_TO_SELL")
            else:
                assert intent.quantity is not None
                if (
                    committed_sell_notional > _ZERO
                    and position_price is not None
                    and position_price > _ZERO
                ):
                    available_notional = decimal_subtract(
                        decimal_multiply(effective_available, position_price),
                        committed_sell_notional,
                    )
                    required_notional = decimal_multiply(
                        Decimal(intent.quantity), position_price
                    )
                    if available_notional < required_notional:
                        return _rejected("INSUFFICIENT_AVAILABLE_TO_SELL")
                elif effective_available < Decimal(intent.quantity):
                    return _rejected("INSUFFICIENT_AVAILABLE_TO_SELL")

        try:
            if intent.order_type == "market":
                review_response = self._transport.review_equity_order(
                    account_fingerprint=self._account_binding.fingerprint,
                    symbol=str(intent.symbol),
                    side=intent.side,
                    quantity=None,
                    limit_price=None,
                    time_in_force=intent.time_in_force,
                    market_hours=intent.market_hours,
                    order_type="market",
                    dollar_amount=intent.dollar_amount,
                )
            else:
                review_response = self._transport.review_equity_order(
                    account_fingerprint=self._account_binding.fingerprint,
                    symbol=str(intent.symbol),
                    side=intent.side,
                    quantity=intent.quantity,
                    limit_price=intent.limit_price,
                    time_in_force=intent.time_in_force,
                    market_hours=intent.market_hours,
                )
        except Exception as exc:
            return _rejected(f"ORDER_REVIEW_FAILED:{type(exc).__name__}")
        if not isinstance(review_response, Mapping):
            return _rejected("ORDER_REVIEW_FAILED:malformed_response")
        if _review_response_has_blocking_rejection(review_response):
            return _rejected("ORDER_REVIEW_REJECTED")

        try:
            self._store.reserve_intent(intent, at=now)
        except SupervisedExecutionError as exc:
            return _rejected(str(exc))

        try:
            if intent.order_type == "market":
                response = self._transport.place_equity_order(
                    account_fingerprint=self._account_binding.fingerprint,
                    symbol=str(intent.symbol),
                    side=intent.side,
                    quantity=None,
                    limit_price=None,
                    time_in_force=intent.time_in_force,
                    market_hours=intent.market_hours,
                    ref_id=intent.ref_id,
                    order_type="market",
                    dollar_amount=intent.dollar_amount,
                )
            else:
                response = self._transport.place_equity_order(
                    account_fingerprint=self._account_binding.fingerprint,
                    symbol=str(intent.symbol),
                    side=intent.side,
                    quantity=intent.quantity,
                    limit_price=intent.limit_price,
                    time_in_force=intent.time_in_force,
                    market_hours=intent.market_hours,
                    ref_id=intent.ref_id,
                )
        except Exception as exc:
            reason = f"TRANSPORT_ERROR:{type(exc).__name__}"
            self._store.mark_ambiguous_hold(
                intent.intent_id,
                intent.leg_id,
                reason=reason,
                at=now,
            )
            return SupervisedDispatchResult(
                intent_id=intent.intent_id,
                leg_id=intent.leg_id,
                ref_id=intent.ref_id,
                status="AMBIGUOUS_HOLD",
                provider_order_id=None,
                reason=reason,
                ambiguous_hold_latched=True,
                dispatched=True,
            )
        except BaseException as exc:
            reason = f"TRANSPORT_ERROR:{type(exc).__name__}"
            self._store.mark_ambiguous_hold(
                intent.intent_id,
                intent.leg_id,
                reason=reason,
                at=now,
            )
            raise

        raw_status = response.get("status") if isinstance(response, Mapping) else None
        raw_order_id = (
            response.get("order_id") if isinstance(response, Mapping) else None
        )
        provider_order_id = (
            raw_order_id.strip()
            if isinstance(raw_order_id, str) and raw_order_id.strip()
            else None
        )
        if isinstance(raw_status, str) and raw_status.strip().casefold() in {
            "rejected",
            "failed",
        }:
            reason = f"BROKER_ORDER_{raw_status.strip().upper()}"
            self._store.mark_rejected(
                intent.intent_id,
                intent.leg_id,
                reason=reason,
                provider_order_id=provider_order_id,
                at=now,
            )
            return SupervisedDispatchResult(
                intent_id=intent.intent_id,
                leg_id=intent.leg_id,
                ref_id=intent.ref_id,
                status="REJECTED",
                provider_order_id=provider_order_id,
                reason=reason,
                ambiguous_hold_latched=False,
                dispatched=True,
            )

        if provider_order_id is None:
            reason = "MALFORMED_TRANSPORT_RESPONSE:missing_order_id"
            self._store.mark_ambiguous_hold(
                intent.intent_id,
                intent.leg_id,
                reason=reason,
                at=now,
            )
            return SupervisedDispatchResult(
                intent_id=intent.intent_id,
                leg_id=intent.leg_id,
                ref_id=intent.ref_id,
                status="AMBIGUOUS_HOLD",
                provider_order_id=None,
                reason=reason,
                ambiguous_hold_latched=True,
                dispatched=True,
            )

        try:
            self._store.mark_submitted(
                intent.intent_id,
                intent.leg_id,
                provider_order_id=provider_order_id,
                at=now,
            )
        except Exception as exc:
            reason = f"STORE_UPDATE_FAILED:{type(exc).__name__}"
            try:
                self._store.mark_ambiguous_hold(
                    intent.intent_id,
                    intent.leg_id,
                    reason=reason,
                    at=now,
                )
            except Exception:
                pass
            return SupervisedDispatchResult(
                intent_id=intent.intent_id,
                leg_id=intent.leg_id,
                ref_id=intent.ref_id,
                status="AMBIGUOUS_HOLD",
                provider_order_id=provider_order_id,
                reason=reason,
                ambiguous_hold_latched=True,
                dispatched=True,
            )
        return SupervisedDispatchResult(
            intent_id=intent.intent_id,
            leg_id=intent.leg_id,
            ref_id=intent.ref_id,
            status="SUBMITTED",
            provider_order_id=provider_order_id,
            reason="SUBMITTED",
            ambiguous_hold_latched=False,
            dispatched=True,
        )

    def cancel_open_bot_orders(
        self, *, actor: str, at: datetime
    ) -> tuple[StoredExecutionIntent, ...]:
        _require_nonblank(actor, "actor")
        at_utc = normalize_utc(at, "at")
        open_intents = [
            intent
            for intent in self._store.list_intents()
            if intent.status in {"SUBMITTED", "PARTIALLY_FILLED"}
            and intent.provider_order_id is not None
        ]
        cancelled: list[StoredExecutionIntent] = []
        failed_ids: list[str] = []
        for intent in open_intents:
            assert intent.provider_order_id is not None
            try:
                self._transport.cancel_equity_order(
                    account_fingerprint=self._account_binding.fingerprint,
                    provider_order_id=intent.provider_order_id,
                )
            except Exception as exc:
                self._store.mark_ambiguous_hold(
                    intent.intent_id,
                    intent.leg_id,
                    reason=f"CANCEL_ERROR:{type(exc).__name__}",
                    at=at_utc,
                )
                failed_ids.append(intent.provider_order_id)
                continue
            updated = self._store.record_fill_progress(
                intent.intent_id,
                intent.leg_id,
                filled_quantity=intent.filled_quantity,
                status="CANCELLED",
                at=at_utc,
            )
            cancelled.append(updated)
        if failed_ids:
            raise SupervisedExecutionError(
                f"CANCEL_OPEN_BOT_ORDERS_FAILED:{','.join(failed_ids)}"
            )
        return tuple(cancelled)


__all__ = [
    "BrokerExecutionTransport",
    "KillSwitchState",
    "ReconciliationGateReport",
    "StoredExecutionIntent",
    "SupervisedApproval",
    "SupervisedDispatchResult",
    "SupervisedExecutionCoordinator",
    "SupervisedExecutionError",
    "SupervisedExecutionPolicy",
    "SupervisedExecutionStore",
    "SupervisedOrderIntent",
]
