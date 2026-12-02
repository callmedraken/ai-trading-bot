"""Account-namespaced durable history for synthetic decisions and reconciliation.

The optional reconciliation event log contains only bounded, injected facts; it
has no provider, broker, credential, or order-dispatch dependency.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import TypeVar
from uuid import UUID

_HEX64 = re.compile(r"[0-9a-f]{64}\Z")
_SCHEMA = "portfolio-manager-history/v1"
_SCHEMA_V2 = "portfolio-manager-history/v2"
_SCHEMA_V3 = "portfolio-manager-history/v3"
_SCHEMA_V4 = "portfolio-manager-history/v4"
_V1_TABLES = frozenset({"store_metadata", "outcomes"})
_V2_TABLES = frozenset({"store_metadata", "outcomes", "reconciliation_events"})
_V3_TABLES = frozenset({*_V2_TABLES, "simulation_intents"})
_V4_TABLES = frozenset({*_V3_TABLES, "simulation_recovery_events"})
_MAX_RECONCILIATION_EVENT_BYTES = 8192
_MAX_RECONCILIATION_EVENTS = 10_000
_MAX_SIMULATION_INTENTS = 10_000
_MAX_SIMULATION_RECOVERY_EVENTS = 10_000
_MAX_SIMULATION_RECORD_BYTES = 8192
_SIMULATION_STATUSES = frozenset(
    {"PENDING", "FILLED", "PARTIAL", "REJECTED", "CANCELLED", "UNKNOWN"}
)
_ResultT = TypeVar("_ResultT")
ReconciliationEvent = dict[str, object]
ReconciliationAppend = Callable[[ReconciliationEvent], None]
ReconciliationOperation = Callable[
    [tuple[tuple[str, ReconciliationEvent], ...], ReconciliationAppend], _ResultT
]
SimulationRecoveryOperation = Callable[
    [
        "StoredSimulationIntent",
        dict[str, object] | None,
        tuple[tuple[str, ReconciliationEvent], ...],
        ReconciliationAppend,
    ],
    dict[str, object],
]


class PortfolioManagerStoreError(RuntimeError):
    """Base class for sanitized durable-history failures."""


class PortfolioManagerStoreCorruption(PortfolioManagerStoreError):
    """The file is not a valid history store for the selected account."""


class PortfolioManagerStoreConflict(PortfolioManagerStoreError):
    """One semantic preview intent was reused for different outcome facts."""


@dataclass(frozen=True, slots=True)
class StoredOutcome:
    intent_key: str
    snapshot_id: UUID
    semantic_digest: str
    recorded_at: datetime
    payload_json: str

    def __post_init__(self) -> None:
        if _HEX64.fullmatch(self.intent_key) is None:
            raise ValueError("intent_key must be lowercase SHA-256 hex")
        if not isinstance(self.snapshot_id, UUID):
            raise TypeError("snapshot_id must be UUID")
        if _HEX64.fullmatch(self.semantic_digest) is None:
            raise ValueError("semantic_digest must be lowercase SHA-256 hex")
        if (
            not isinstance(self.recorded_at, datetime)
            or self.recorded_at.tzinfo is None
            or self.recorded_at.utcoffset() is None
        ):
            raise ValueError("recorded_at must be timezone-aware")
        try:
            payload = json.loads(self.payload_json)
        except (TypeError, json.JSONDecodeError):
            raise ValueError("payload_json must contain a JSON object") from None
        if not isinstance(payload, dict):
            raise ValueError("payload_json must contain a JSON object")


@dataclass(frozen=True, slots=True)
class StoredSimulationIntent:
    """Sanitized reservation and terminal response for one fake PM leg."""

    sequence: int
    intent_id: UUID
    leg_id: UUID
    account_fingerprint: str
    request_digest: str
    request_json: str
    status: str
    reserved_at: datetime
    response_digest: str | None
    response_json: str | None
    response_at: datetime | None
    recovery_required: bool
    account_changed: bool

    def __post_init__(self) -> None:
        if type(self.sequence) is not int or self.sequence < 1:
            raise ValueError("simulation sequence must be positive")
        if not isinstance(self.intent_id, UUID) or not isinstance(self.leg_id, UUID):
            raise TypeError("simulation intent and leg IDs must be UUID values")
        if _HEX64.fullmatch(self.account_fingerprint) is None:
            raise ValueError("account fingerprint must be lowercase SHA-256 hex")
        if _HEX64.fullmatch(self.request_digest) is None:
            raise ValueError("request digest must be lowercase SHA-256 hex")
        if self.status not in _SIMULATION_STATUSES:
            raise ValueError("unsupported simulation status")
        if not isinstance(self.recovery_required, bool):
            raise TypeError("recovery_required must be bool")
        if not isinstance(self.account_changed, bool):
            raise TypeError("account_changed must be bool")
        try:
            request = json.loads(self.request_json)
        except (TypeError, json.JSONDecodeError):
            raise ValueError("request_json must contain a JSON object") from None
        if not isinstance(request, dict):
            raise ValueError("request_json must contain a JSON object")
        if self.status == "PENDING":
            if (
                self.response_digest is not None
                or self.response_json is not None
                or self.response_at is not None
            ):
                raise ValueError("pending simulation cannot have a response")
        else:
            if (
                self.response_digest is None
                or _HEX64.fullmatch(self.response_digest) is None
                or self.response_json is None
                or self.response_at is None
            ):
                raise ValueError("completed simulation requires response evidence")
            try:
                response = json.loads(self.response_json)
            except (TypeError, json.JSONDecodeError):
                raise ValueError("response_json must contain a JSON object") from None
            if not isinstance(response, dict):
                raise ValueError("response_json must contain a JSON object")
        for name in ("reserved_at", "response_at"):
            value = getattr(self, name)
            if value is not None and (
                not isinstance(value, datetime)
                or value.tzinfo is None
                or value.utcoffset() is None
            ):
                raise ValueError(f"{name} must be timezone-aware when present")


@dataclass(frozen=True, slots=True)
class StoredSimulationRecovery:
    """One immutable, exact-intent late-fact recovery transition."""

    sequence: int
    event_digest: str
    payload_json: str

    def __post_init__(self) -> None:
        if type(self.sequence) is not int or self.sequence < 1:
            raise ValueError("simulation recovery sequence must be positive")
        if _HEX64.fullmatch(self.event_digest) is None:
            raise ValueError("simulation recovery digest must be lowercase SHA-256 hex")
        try:
            payload = json.loads(self.payload_json)
            encoded = self.payload_json.encode("ascii")
        except (TypeError, UnicodeEncodeError, json.JSONDecodeError):
            raise ValueError("simulation recovery payload is malformed") from None
        if (
            not isinstance(payload, dict)
            or _canonical_json(payload) != self.payload_json
            or len(encoded) > _MAX_SIMULATION_RECORD_BYTES
            or hashlib.sha256(
                _canonical_json(_simulation_recovery_core(payload)).encode("ascii")
            ).hexdigest()
            != self.event_digest
        ):
            raise ValueError("simulation recovery payload is inconsistent")
        _validate_simulation_recovery_payload(payload)


ReconciliationRestore = Callable[
    [StoredOutcome, tuple[tuple[str, ReconciliationEvent], ...]], None
]


class PortfolioManagerStore:
    """Persist one account's restart-safe, idempotent decision history.

    Each instance is bound to one opaque account fingerprint.  SQLite's
    ``BEGIN IMMEDIATE`` transaction and the primary key on ``intent_key`` make
    duplicate reservations safe across simultaneous service instances.
    Construction is effect-free; files are opened only by a worker call to
    ``load_recent`` or ``record_outcome``.
    """

    def __init__(self, state_root: str | Path, account_fingerprint: str) -> None:
        if not isinstance(state_root, (str, Path)) or not str(state_root).strip():
            raise ValueError("state_root must be a nonblank path")
        if (
            not isinstance(account_fingerprint, str)
            or _HEX64.fullmatch(account_fingerprint) is None
        ):
            raise ValueError("account fingerprint must be lowercase SHA-256 hex")
        self._account_fingerprint = account_fingerprint
        self._path = (
            Path(state_root).expanduser()
            / "portfolio-manager"
            / account_fingerprint
            / "decision-history.sqlite3"
        )

    @property
    def path(self) -> Path:
        """Return the account-specific state path without opening it."""
        return self._path

    @property
    def account_fingerprint(self) -> str:
        """Return the opaque account binding used for this store."""
        return self._account_fingerprint

    def load_recent(self, *, limit: int = 100) -> tuple[StoredOutcome, ...]:
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError("limit must be an integer from 1 through 1000")
        with self._transaction() as connection:
            rows = connection.execute(
                "SELECT intent_key, snapshot_id, semantic_digest, recorded_at, "
                "payload_json FROM outcomes ORDER BY sequence DESC LIMIT ?",
                (limit,),
            ).fetchall()
        try:
            return tuple(_stored(row) for row in reversed(rows))
        except (TypeError, ValueError):
            raise PortfolioManagerStoreCorruption(
                "stored decision history is malformed"
            ) from None

    def record_outcome(
        self,
        *,
        intent_key: str,
        snapshot_id: UUID,
        semantic_digest: str,
        recorded_at: datetime,
        payload: dict[str, object],
        restore_retained: ReconciliationRestore | None = None,
    ) -> tuple[StoredOutcome, bool]:
        """Insert one immutable outcome or validate and return its prior record.

        ``semantic_digest`` deliberately excludes wall-clock audit time and
        recommendation identifiers.  Callers bind it to the stable semantic
        inputs and the resulting action, risk, and preview facts. A prior
        durable reconciliation marker is checked against its retained event log
        without changing the outcome or migrating its schema.
        """
        if _HEX64.fullmatch(intent_key) is None:
            raise ValueError("intent_key must be lowercase SHA-256 hex")
        if not isinstance(snapshot_id, UUID):
            raise TypeError("snapshot_id must be UUID")
        if _HEX64.fullmatch(semantic_digest) is None:
            raise ValueError("semantic_digest must be lowercase SHA-256 hex")
        if (
            not isinstance(recorded_at, datetime)
            or recorded_at.tzinfo is None
            or recorded_at.utcoffset() is None
        ):
            raise ValueError("recorded_at must be timezone-aware")
        if not isinstance(payload, dict):
            raise TypeError("payload must be a JSON object")
        try:
            payload_json = json.dumps(
                payload,
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=True,
                allow_nan=False,
            )
        except (TypeError, ValueError):
            raise ValueError("payload must contain canonical JSON values") from None
        timestamp = recorded_at.astimezone(UTC).isoformat()

        with self._transaction() as connection:
            existing = connection.execute(
                "SELECT intent_key, snapshot_id, semantic_digest, recorded_at, "
                "payload_json FROM outcomes WHERE intent_key = ?",
                (intent_key,),
            ).fetchone()
            if existing is not None:
                outcome = _stored(existing)
                if outcome.semantic_digest != semantic_digest:
                    raise PortfolioManagerStoreConflict(
                        "stable preview intent produced different semantic facts"
                    )
                _restore_existing_reconciliation(connection, outcome, restore_retained)
                return outcome, False
            connection.execute(
                "INSERT INTO outcomes "
                "(intent_key, snapshot_id, semantic_digest, recorded_at, payload_json) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    intent_key,
                    str(snapshot_id),
                    semantic_digest,
                    timestamp,
                    payload_json,
                ),
            )
            return (
                StoredOutcome(
                    intent_key,
                    snapshot_id,
                    semantic_digest,
                    datetime.fromisoformat(timestamp),
                    payload_json,
                ),
                True,
            )

    def _transaction(self, *, simulation: bool = False) -> _StoreTransaction:
        return _StoreTransaction(
            self._path,
            self._account_fingerprint,
            simulation=simulation,
        )

    def with_reconciliation_transaction(
        self, operation: ReconciliationOperation[_ResultT]
    ) -> _ResultT:
        """Atomically evaluate and append bounded fake reconciliation events."""
        if not callable(operation):
            raise TypeError("operation must be callable")
        with _StoreTransaction(
            self._path, self._account_fingerprint, reconciliation=True
        ) as connection:
            events = _load_reconciliation_events(connection)
            return operation(events, _reconciliation_appender(connection, len(events)))

    def record_outcome_with_reconciliation(
        self,
        *,
        intent_key: str,
        snapshot_id: UUID,
        semantic_digest: str,
        recorded_at: datetime,
        build_payload: ReconciliationOperation[dict[str, object]],
        restore_retained: ReconciliationRestore | None = None,
    ) -> tuple[StoredOutcome, bool]:
        """Admit one semantic outcome and its fake facts in a single transaction.

        A retained outcome is never rewritten. A durable reconciliation marker
        is validated against the current event log without running the request
        builder, appending events, or migrating the schema.
        """
        if _HEX64.fullmatch(intent_key) is None:
            raise ValueError("intent_key must be lowercase SHA-256 hex")
        if not isinstance(snapshot_id, UUID):
            raise TypeError("snapshot_id must be UUID")
        if _HEX64.fullmatch(semantic_digest) is None:
            raise ValueError("semantic_digest must be lowercase SHA-256 hex")
        if (
            not isinstance(recorded_at, datetime)
            or recorded_at.tzinfo is None
            or recorded_at.utcoffset() is None
        ):
            raise ValueError("recorded_at must be timezone-aware")
        if not callable(build_payload):
            raise TypeError("build_payload must be callable")
        timestamp = recorded_at.astimezone(UTC).isoformat()

        with self._transaction() as connection:
            existing = connection.execute(
                "SELECT intent_key, snapshot_id, semantic_digest, recorded_at, "
                "payload_json FROM outcomes WHERE intent_key = ?",
                (intent_key,),
            ).fetchone()
            if existing is not None:
                outcome = _stored(existing)
                if outcome.semantic_digest != semantic_digest:
                    raise PortfolioManagerStoreConflict(
                        "stable preview intent produced different semantic facts"
                    )
                _restore_existing_reconciliation(connection, outcome, restore_retained)
                return outcome, False

            # The v1 identity and exact columns were validated by transaction
            # entry. Upgrade only for a new outcome that actually needs recon.
            _initialize_schema(
                connection,
                self._account_fingerprint,
                require_reconciliation=True,
            )
            events = _load_reconciliation_events(connection)
            payload = build_payload(
                events, _reconciliation_appender(connection, len(events))
            )
            if not isinstance(payload, dict):
                raise TypeError("outcome payload must be a JSON object")
            try:
                payload_json = json.dumps(
                    payload,
                    sort_keys=True,
                    separators=(",", ":"),
                    ensure_ascii=True,
                    allow_nan=False,
                )
            except (TypeError, ValueError):
                raise ValueError("payload must contain canonical JSON values") from None
            connection.execute(
                "INSERT INTO outcomes "
                "(intent_key, snapshot_id, semantic_digest, recorded_at, payload_json) "
                "VALUES (?, ?, ?, ?, ?)",
                (
                    intent_key,
                    str(snapshot_id),
                    semantic_digest,
                    timestamp,
                    payload_json,
                ),
            )
            return (
                StoredOutcome(
                    intent_key,
                    snapshot_id,
                    semantic_digest,
                    datetime.fromisoformat(timestamp),
                    payload_json,
                ),
                True,
            )

    def reserve_simulated_intent(
        self,
        *,
        intent_id: UUID,
        leg_id: UUID,
        account_fingerprint: str,
        request_digest: str,
        request: dict[str, object],
        side: str,
        plan_id: UUID,
        observation_snapshot_id: UUID,
        observation_observed_at: datetime,
        reserved_at: datetime,
    ) -> tuple[StoredSimulationIntent, bool]:
        """Commit one fake-only PENDING intent before its synthetic response call."""
        if not isinstance(intent_id, UUID) or not isinstance(leg_id, UUID):
            raise TypeError("simulation intent and leg IDs must be UUID values")
        if account_fingerprint != self._account_fingerprint:
            raise PortfolioManagerStoreConflict(
                "simulation account does not match store"
            )
        if _HEX64.fullmatch(request_digest) is None:
            raise ValueError("request_digest must be lowercase SHA-256 hex")
        if not isinstance(request, dict):
            raise TypeError("request must be a JSON object")
        if side not in {"BUY", "SELL"}:
            raise ValueError("side must be BUY or SELL")
        if not isinstance(plan_id, UUID) or not isinstance(
            observation_snapshot_id, UUID
        ):
            raise TypeError("plan and observation IDs must be UUID values")
        for name, value in (
            ("observation_observed_at", observation_observed_at),
            ("reserved_at", reserved_at),
        ):
            if (
                not isinstance(value, datetime)
                or value.tzinfo is None
                or value.utcoffset() is None
            ):
                raise ValueError(f"{name} must be timezone-aware")
        request_json = _canonical_json(request)
        request_bytes = request_json.encode("ascii")
        if len(request_bytes) > _MAX_SIMULATION_RECORD_BYTES:
            raise ValueError("simulation request exceeds the bounded size")
        if hashlib.sha256(request_bytes).hexdigest() != request_digest:
            raise ValueError("request_digest does not match canonical request")
        if (
            request.get("account_fingerprint") != account_fingerprint
            or request.get("intent_id") != str(intent_id)
            or request.get("leg_id") != str(leg_id)
            or request.get("plan_id") != str(plan_id)
            or request.get("observation_snapshot_id") != str(observation_snapshot_id)
            or request.get("observation_observed_at")
            != observation_observed_at.astimezone(UTC).isoformat()
            or request.get("side") != side
        ):
            raise ValueError("request fields do not match reservation identity")

        reserved_timestamp = reserved_at.astimezone(UTC).isoformat()
        observed_timestamp = observation_observed_at.astimezone(UTC).isoformat()
        with self._transaction(simulation=True) as connection:
            existing = connection.execute(
                "SELECT sequence, intent_id, leg_id, account_fingerprint, "
                "request_digest, request_json, status, reserved_at, response_digest, "
                "response_json, response_at, recovery_required, account_changed "
                "FROM simulation_intents WHERE intent_id = ? AND leg_id = ?",
                (str(intent_id), str(leg_id)),
            ).fetchone()
            if existing is not None:
                stored = _simulation_intent(existing)
                if (
                    stored.account_fingerprint != account_fingerprint
                    or stored.request_digest != request_digest
                    or stored.request_json != request_json
                ):
                    raise PortfolioManagerStoreConflict(
                        "simulated intent was reused with different bindings"
                    )
                return stored, False

            recovery_by_intent = _current_simulation_recovery_events(
                connection, self._account_fingerprint
            )
            existing_rows = connection.execute(
                "SELECT sequence, intent_id, leg_id, account_fingerprint, "
                "request_digest, request_json, status, reserved_at, response_digest, "
                "response_json, response_at, recovery_required, account_changed "
                "FROM simulation_intents ORDER BY sequence"
            ).fetchall()
            existing_intents = tuple(_simulation_intent(item) for item in existing_rows)
            if any(
                _effective_simulation_outcome(stored, recovery_by_intent)[
                    "recovery_required"
                ]
                for stored in existing_intents
            ):
                raise PortfolioManagerStoreConflict(
                    "unresolved simulated intent blocks account activity"
                )

            account_changes = [
                (
                    stored.sequence,
                    json.loads(stored.request_json)["plan_id"],
                    json.loads(stored.request_json)["observation_snapshot_id"],
                    _effective_simulation_outcome(stored, recovery_by_intent)[
                        "account_changed_at"
                    ],
                )
                for stored in existing_intents
                if _effective_simulation_outcome(stored, recovery_by_intent)[
                    "account_changed"
                ]
            ]
            if account_changes:
                _sequence, prior_plan, prior_snapshot, prior_response_at = max(
                    account_changes, key=lambda item: item[0]
                )
                if prior_response_at is None:
                    raise PortfolioManagerStoreCorruption(
                        "account-changing simulation has no retained timestamp"
                    )
                if (
                    str(plan_id) == str(prior_plan)
                    or str(observation_snapshot_id) == str(prior_snapshot)
                    or observation_observed_at.astimezone(UTC)
                    <= datetime.fromisoformat(str(prior_response_at)).astimezone(UTC)
                ):
                    raise PortfolioManagerStoreConflict(
                        "account-changing fill requires a newer observation and replan"
                    )

            count = connection.execute(
                "SELECT count(*) FROM simulation_intents"
            ).fetchone()[0]
            if type(count) is not int or count >= _MAX_SIMULATION_INTENTS:
                raise PortfolioManagerStoreError(
                    "simulated intent history capacity reached"
                )
            connection.execute(
                "INSERT INTO simulation_intents "
                "(intent_id, leg_id, account_fingerprint, request_digest, "
                "request_json, side, plan_id, observation_snapshot_id, "
                "observation_observed_at, status, reserved_at, response_digest, "
                "response_json, response_at, recovery_required, account_changed) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING', ?, "
                "NULL, NULL, NULL, 1, 0)",
                (
                    str(intent_id),
                    str(leg_id),
                    account_fingerprint,
                    request_digest,
                    request_json,
                    side,
                    str(plan_id),
                    str(observation_snapshot_id),
                    observed_timestamp,
                    reserved_timestamp,
                ),
            )
            row = connection.execute(
                "SELECT sequence, intent_id, leg_id, account_fingerprint, "
                "request_digest, request_json, status, reserved_at, response_digest, "
                "response_json, response_at, recovery_required, account_changed "
                "FROM simulation_intents WHERE intent_id = ? AND leg_id = ?",
                (str(intent_id), str(leg_id)),
            ).fetchone()
            return _simulation_intent(row), True

    def finalize_simulated_intent_with_reconciliation(
        self,
        *,
        intent_id: UUID,
        leg_id: UUID,
        request_digest: str,
        status: str,
        response_digest: str,
        response: dict[str, object],
        response_at: datetime,
        recovery_required: bool,
        account_changed: bool,
        apply_reconciliation: Callable[
            [tuple[tuple[str, ReconciliationEvent], ...], ReconciliationAppend],
            dict[str, object],
        ]
        | None = None,
        recovery_event: dict[str, object] | None = None,
    ) -> tuple[StoredSimulationIntent, bool]:
        """Persist a fake response with any durable PM reconciliation facts."""
        if not isinstance(intent_id, UUID) or not isinstance(leg_id, UUID):
            raise TypeError("simulation intent and leg IDs must be UUID values")
        if (
            _HEX64.fullmatch(request_digest) is None
            or _HEX64.fullmatch(response_digest) is None
        ):
            raise ValueError("simulation digests must be lowercase SHA-256 hex")
        if status not in _SIMULATION_STATUSES or status == "PENDING":
            raise ValueError(
                "response status must be a terminal simulation disposition"
            )
        if not isinstance(response, dict):
            raise TypeError("response must be a JSON object")
        if not isinstance(recovery_required, bool):
            raise TypeError("recovery_required must be bool")
        if not isinstance(account_changed, bool):
            raise TypeError("account_changed must be bool")
        if apply_reconciliation is not None and not callable(apply_reconciliation):
            raise TypeError("apply_reconciliation must be callable or None")
        if recovery_event is not None and not isinstance(recovery_event, dict):
            raise TypeError("recovery_event must be an object or None")
        if (
            not isinstance(response_at, datetime)
            or response_at.tzinfo is None
            or response_at.utcoffset() is None
        ):
            raise ValueError("response_at must be timezone-aware")
        response_bytes = _canonical_json(response).encode("ascii")
        if hashlib.sha256(response_bytes).hexdigest() != response_digest:
            raise ValueError("response_digest does not match canonical response")
        if len(response_bytes) > _MAX_SIMULATION_RECORD_BYTES:
            raise ValueError("simulation response exceeds the bounded size")
        response_timestamp = response_at.astimezone(UTC).isoformat()
        with self._transaction(simulation=True) as connection:
            row = connection.execute(
                "SELECT sequence, intent_id, leg_id, account_fingerprint, "
                "request_digest, request_json, status, reserved_at, response_digest, "
                "response_json, response_at, recovery_required, account_changed "
                "FROM simulation_intents WHERE intent_id = ? AND leg_id = ?",
                (str(intent_id), str(leg_id)),
            ).fetchone()
            if row is None:
                raise PortfolioManagerStoreConflict(
                    "simulated intent reservation is missing"
                )
            stored = _simulation_intent(row)
            if stored.request_digest != request_digest:
                raise PortfolioManagerStoreConflict(
                    "simulated response does not match its reservation"
                )
            if stored.status != "PENDING":
                if (
                    stored.status == status
                    and stored.response_digest == response_digest
                ):
                    return stored, False
                raise PortfolioManagerStoreConflict(
                    "simulated intent already has a different response"
                )
            prior_recoveries = _load_simulation_recovery_events(connection)
            latest_recovery = next(
                (
                    json.loads(item.payload_json)
                    for item in reversed(prior_recoveries)
                    if json.loads(item.payload_json).get("intent_id") == str(intent_id)
                    and json.loads(item.payload_json).get("leg_id") == str(leg_id)
                ),
                None,
            )
            if latest_recovery is not None and (
                recovery_event is None
                or _simulation_recovery_core(latest_recovery) != recovery_event
            ):
                raise PortfolioManagerStoreConflict(
                    "late recovery superseded a different in-flight response"
                )
            if response_at.astimezone(UTC) < stored.reserved_at.astimezone(UTC):
                raise ValueError("simulation response precedes its reservation")

            reconciliation: dict[str, object] | None = None
            if apply_reconciliation is not None:
                events = _load_reconciliation_events(connection)
                reconciliation = apply_reconciliation(
                    events, _reconciliation_appender(connection, len(events))
                )
                if not isinstance(reconciliation, dict):
                    raise TypeError("reconciliation projection must be an object")

            response_record: dict[str, object] = {"response": response}
            if reconciliation is not None:
                response_record["reconciliation"] = reconciliation
            response_json = _canonical_json(response_record)
            if len(response_json.encode("ascii")) > _MAX_SIMULATION_RECORD_BYTES:
                raise ValueError("simulation response record exceeds the bounded size")
            connection.execute(
                "UPDATE simulation_intents SET status = ?, response_digest = ?, "
                "response_json = ?, response_at = ?, recovery_required = ?, "
                "account_changed = ? "
                "WHERE intent_id = ? AND leg_id = ? AND status = 'PENDING'",
                (
                    status,
                    response_digest,
                    response_json,
                    response_timestamp,
                    int(recovery_required),
                    int(account_changed),
                    str(intent_id),
                    str(leg_id),
                ),
            )
            stored_row = connection.execute(
                "SELECT sequence, intent_id, leg_id, account_fingerprint, "
                "request_digest, request_json, status, reserved_at, response_digest, "
                "response_json, response_at, recovery_required, account_changed "
                "FROM simulation_intents WHERE intent_id = ? AND leg_id = ?",
                (str(intent_id), str(leg_id)),
            ).fetchone()
            return _simulation_intent(stored_row), True

    def load_simulated_intents(self) -> tuple[StoredSimulationIntent, ...]:
        """Read fake-only status without upgrading a v1/v2 history database."""
        if not self._path.exists():
            return ()
        with self._transaction() as connection:
            schema = connection.execute(
                "SELECT value FROM store_metadata WHERE name = 'schema'"
            ).fetchone()
            if schema is None or schema[0] not in {_SCHEMA_V3, _SCHEMA_V4}:
                return ()
            rows = connection.execute(
                "SELECT sequence, intent_id, leg_id, account_fingerprint, "
                "request_digest, request_json, status, reserved_at, response_digest, "
                "response_json, response_at, recovery_required, account_changed "
                "FROM simulation_intents ORDER BY sequence"
            ).fetchall()
        return tuple(_simulation_intent(row) for row in rows)

    def load_simulated_recovery_events(
        self,
    ) -> tuple[StoredSimulationRecovery, ...]:
        """Read the append-only recovery journal without upgrading old stores."""
        if not self._path.exists():
            return ()
        with self._transaction() as connection:
            schema = connection.execute(
                "SELECT value FROM store_metadata WHERE name = 'schema'"
            ).fetchone()
            if schema is None or schema[0] != _SCHEMA_V4:
                return ()
            return _load_simulation_recovery_events(connection)

    def recover_simulated_intent_with_reconciliation(
        self,
        *,
        intent_id: UUID,
        leg_id: UUID,
        account_fingerprint: str,
        request_digest: str,
        event: dict[str, object],
        apply_reconciliation: SimulationRecoveryOperation,
    ) -> tuple[StoredSimulationIntent, dict[str, object], bool]:
        """Atomically retain a typed late fact and its reconciliation outcome.

        The original reservation and response columns are immutable. Recovery
        state is derived from this append-only event journal; a crash rolls back
        both the recovery event and any reconciliation event written by the
        callback.
        """
        if not isinstance(intent_id, UUID) or not isinstance(leg_id, UUID):
            raise TypeError("simulation intent and leg IDs must be UUID values")
        if account_fingerprint != self._account_fingerprint:
            raise PortfolioManagerStoreConflict("simulation recovery account mismatch")
        if _HEX64.fullmatch(request_digest) is None:
            raise ValueError("request_digest must be lowercase SHA-256 hex")
        if not isinstance(event, dict) or not callable(apply_reconciliation):
            raise TypeError("event and reconciliation operation are required")
        if set(event) != {
            "schema",
            "account_fingerprint",
            "intent_id",
            "leg_id",
            "request_digest",
            "fact",
        }:
            raise ValueError("simulation recovery event is malformed")
        fact = event.get("fact")
        if not isinstance(fact, dict) or set(fact) != {
            "response_id",
            "response_digest",
            "response_at",
            "disposition",
            "response_filled_quantity",
            "filled_quantity",
            "certainty",
            "terminal",
            "fact_id",
        }:
            raise ValueError("simulation recovery fact is malformed")
        if (
            event.get("schema") != "pm-simulated-recovery/v1"
            or event.get("account_fingerprint") != account_fingerprint
            or event.get("intent_id") != str(intent_id)
            or event.get("leg_id") != str(leg_id)
            or event.get("request_digest") != request_digest
        ):
            raise PortfolioManagerStoreConflict(
                "simulation recovery event identity does not match its call"
            )
        try:
            UUID(str(fact["response_id"]))
            UUID(str(fact["fact_id"]))
            response_at = datetime.fromisoformat(str(fact["response_at"]))
            response_digest = str(fact["response_digest"])
        except (TypeError, ValueError):
            raise ValueError("simulation recovery fact identity is malformed") from None
        if (
            _HEX64.fullmatch(response_digest) is None
            or not isinstance(response_at, datetime)
            or response_at.tzinfo is None
            or response_at.utcoffset() is None
            or type(fact["terminal"]) is not bool
        ):
            raise ValueError("simulation recovery fact is malformed")
        event_json = _canonical_json(event)
        event_bytes = event_json.encode("ascii")
        if len(event_bytes) > _MAX_SIMULATION_RECORD_BYTES:
            raise ValueError("simulation recovery event exceeds the bounded size")
        event_digest = hashlib.sha256(event_bytes).hexdigest()

        with self._transaction(simulation=True) as connection:
            row = connection.execute(
                "SELECT sequence, intent_id, leg_id, account_fingerprint, "
                "request_digest, request_json, status, reserved_at, response_digest, "
                "response_json, response_at, recovery_required, account_changed "
                "FROM simulation_intents WHERE intent_id = ? AND leg_id = ?",
                (str(intent_id), str(leg_id)),
            ).fetchone()
            if row is None:
                raise PortfolioManagerStoreConflict(
                    "simulation recovery reservation is missing"
                )
            stored = _simulation_intent(row)
            if (
                stored.account_fingerprint != account_fingerprint
                or stored.request_digest != request_digest
            ):
                raise PortfolioManagerStoreConflict(
                    "simulation recovery does not match its exact reservation"
                )

            prior_events = _load_simulation_recovery_events(connection)
            prior = next(
                (item for item in prior_events if item.event_digest == event_digest),
                None,
            )
            if prior is not None:
                prior_payload = json.loads(prior.payload_json)
                if _simulation_recovery_core(prior_payload) != event:
                    raise PortfolioManagerStoreCorruption(
                        "simulation recovery identity is inconsistent"
                    )
                return stored, prior_payload, False

            previous_recovery = None
            for item in reversed(prior_events):
                candidate = json.loads(item.payload_json)
                if candidate.get("intent_id") == str(intent_id) and candidate.get(
                    "leg_id"
                ) == str(leg_id):
                    previous_recovery = candidate
                    break
            if previous_recovery is None and not stored.recovery_required:
                raise PortfolioManagerStoreConflict(
                    "simulation intent has no unresolved recovery hold"
                )

            # Fact replay, chronology, cumulative quantity and hold semantics
            # stay with DurableFakeReconciliationBook's existing event fold.
            if response_at.astimezone(UTC) <= stored.reserved_at.astimezone(UTC):
                raise PortfolioManagerStoreConflict(
                    "simulation recovery fact predates its reservation"
                )
            events = _load_reconciliation_events(connection)
            outcome = apply_reconciliation(
                stored,
                previous_recovery,
                events,
                _reconciliation_appender(connection, len(events)),
            )
            if not isinstance(outcome, dict):
                raise TypeError("simulation recovery outcome must be an object")
            payload = dict(event)
            payload["outcome"] = outcome
            _validate_simulation_recovery_payload(payload)
            payload_json = _canonical_json(payload)
            payload_bytes = payload_json.encode("ascii")
            if len(payload_bytes) > _MAX_SIMULATION_RECORD_BYTES:
                raise ValueError("simulation recovery event exceeds the bounded size")
            append_recovery = _simulation_recovery_appender(
                connection, len(prior_events)
            )
            append_recovery(payload)
            return stored, payload, True


class _StoreTransaction:
    def __init__(
        self,
        path: Path,
        account_fingerprint: str,
        *,
        reconciliation: bool = False,
        simulation: bool = False,
    ) -> None:
        self._path = path
        self._account_fingerprint = account_fingerprint
        self._reconciliation = reconciliation
        self._simulation = simulation
        self._connection: sqlite3.Connection | None = None

    def __enter__(self) -> sqlite3.Connection:
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            connection = sqlite3.connect(self._path, timeout=2.0)
            connection.execute("PRAGMA busy_timeout = 2000")
            connection.execute("PRAGMA synchronous = FULL")
            connection.execute("BEGIN IMMEDIATE")
            _initialize_schema(
                connection,
                self._account_fingerprint,
                require_reconciliation=(self._reconciliation or self._simulation),
                require_simulation=self._simulation,
            )
        except PortfolioManagerStoreError:
            if "connection" in locals():
                connection.rollback()
                connection.close()
            raise
        except (OSError, sqlite3.Error):
            if "connection" in locals():
                connection.rollback()
                connection.close()
            raise PortfolioManagerStoreError(
                "decision history is unavailable"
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
                if exc_type is None:
                    connection.commit()
                else:
                    connection.rollback()
            except sqlite3.Error:
                connection.rollback()
                raise PortfolioManagerStoreError(
                    "decision history transaction failed"
                ) from None
            finally:
                connection.close()
        return False


def _initialize_schema(
    connection: sqlite3.Connection,
    account_fingerprint: str,
    *,
    require_reconciliation: bool,
    require_simulation: bool = False,
) -> None:
    existing_tables = {
        row[0]
        for row in connection.execute(
            "SELECT name FROM sqlite_master "
            "WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
    }
    if not existing_tables:
        _create_history_tables(connection)
        schema = _SCHEMA
        if require_reconciliation or require_simulation:
            _create_reconciliation_table(connection)
            schema = _SCHEMA_V2
        if require_simulation:
            _create_simulation_table(connection)
            _create_simulation_recovery_table(connection)
            schema = _SCHEMA_V4
        connection.executemany(
            "INSERT INTO store_metadata (name, value) VALUES (?, ?)",
            (("schema", schema), ("account_fingerprint", account_fingerprint)),
        )
        return

    metadata = (
        dict(connection.execute("SELECT name, value FROM store_metadata").fetchall())
        if "store_metadata" in existing_tables
        else {}
    )
    if existing_tables == _V1_TABLES:
        if (
            metadata.get("schema") != _SCHEMA
            or metadata.get("account_fingerprint") != account_fingerprint
        ):
            raise PortfolioManagerStoreCorruption(
                "history database identity or schema mismatch"
            )
        _require_columns(connection, "store_metadata", {"name", "value"})
        _require_columns(
            connection,
            "outcomes",
            {
                "sequence",
                "intent_key",
                "snapshot_id",
                "semantic_digest",
                "recorded_at",
                "payload_json",
            },
        )
        if require_reconciliation or require_simulation:
            _create_reconciliation_table(connection)
            schema = _SCHEMA_V2
            if require_simulation:
                _create_simulation_table(connection)
                _create_simulation_recovery_table(connection)
                schema = _SCHEMA_V4
            connection.execute(
                "UPDATE store_metadata SET value = ? WHERE name = 'schema'",
                (schema,),
            )
        return

    if existing_tables == _V2_TABLES:
        if (
            metadata.get("schema") != _SCHEMA_V2
            or metadata.get("account_fingerprint") != account_fingerprint
        ):
            raise PortfolioManagerStoreCorruption(
                "history database identity or schema mismatch"
            )
        _require_columns(connection, "store_metadata", {"name", "value"})
        _require_columns(
            connection,
            "outcomes",
            {
                "sequence",
                "intent_key",
                "snapshot_id",
                "semantic_digest",
                "recorded_at",
                "payload_json",
            },
        )
        _require_columns(
            connection,
            "reconciliation_events",
            {"sequence", "event_digest", "payload_json"},
        )
        if require_simulation:
            _create_simulation_table(connection)
            _create_simulation_recovery_table(connection)
            connection.execute(
                "UPDATE store_metadata SET value = ? WHERE name = 'schema'",
                (_SCHEMA_V4,),
            )
        return

    if frozenset(existing_tables) not in {_V3_TABLES, _V4_TABLES}:
        raise PortfolioManagerStoreCorruption("history database schema is incomplete")
    schema_version = _SCHEMA_V3 if existing_tables == _V3_TABLES else _SCHEMA_V4
    if (
        metadata.get("schema") != schema_version
        or metadata.get("account_fingerprint") != account_fingerprint
    ):
        raise PortfolioManagerStoreCorruption(
            "history database identity or schema mismatch"
        )
    _require_columns(connection, "store_metadata", {"name", "value"})
    _require_columns(
        connection,
        "outcomes",
        {
            "sequence",
            "intent_key",
            "snapshot_id",
            "semantic_digest",
            "recorded_at",
            "payload_json",
        },
    )
    _require_columns(
        connection,
        "reconciliation_events",
        {"sequence", "event_digest", "payload_json"},
    )
    _require_columns(
        connection,
        "simulation_intents",
        {
            "sequence",
            "intent_id",
            "leg_id",
            "account_fingerprint",
            "request_digest",
            "request_json",
            "side",
            "plan_id",
            "observation_snapshot_id",
            "observation_observed_at",
            "status",
            "reserved_at",
            "response_digest",
            "response_json",
            "response_at",
            "recovery_required",
            "account_changed",
        },
    )
    if existing_tables == _V3_TABLES:
        if require_simulation:
            _create_simulation_recovery_table(connection)
            connection.execute(
                "UPDATE store_metadata SET value = ? WHERE name = 'schema'",
                (_SCHEMA_V4,),
            )
        return
    _require_columns(
        connection,
        "simulation_recovery_events",
        {"sequence", "event_digest", "payload_json"},
    )


def _create_history_tables(connection: sqlite3.Connection) -> None:
    connection.execute(
        "CREATE TABLE store_metadata (name TEXT PRIMARY KEY, value TEXT NOT NULL)"
    )
    connection.execute(
        "CREATE TABLE outcomes ("
        "sequence INTEGER PRIMARY KEY AUTOINCREMENT, intent_key TEXT NOT NULL UNIQUE, "
        "snapshot_id TEXT NOT NULL, semantic_digest TEXT NOT NULL, "
        "recorded_at TEXT NOT NULL, payload_json TEXT NOT NULL)"
    )


def _create_reconciliation_table(connection: sqlite3.Connection) -> None:
    connection.execute(
        "CREATE TABLE reconciliation_events ("
        "sequence INTEGER PRIMARY KEY AUTOINCREMENT, "
        "event_digest TEXT NOT NULL UNIQUE, payload_json TEXT NOT NULL)"
    )


def _create_simulation_table(connection: sqlite3.Connection) -> None:
    connection.execute(
        "CREATE TABLE simulation_intents ("
        "sequence INTEGER PRIMARY KEY AUTOINCREMENT, "
        "intent_id TEXT NOT NULL, leg_id TEXT NOT NULL, "
        "account_fingerprint TEXT NOT NULL, request_digest TEXT NOT NULL, "
        "request_json TEXT NOT NULL, side TEXT NOT NULL, plan_id TEXT NOT NULL, "
        "observation_snapshot_id TEXT NOT NULL, "
        "observation_observed_at TEXT NOT NULL, status TEXT NOT NULL, "
        "reserved_at TEXT NOT NULL, response_digest TEXT, response_json TEXT, "
        "response_at TEXT, recovery_required INTEGER NOT NULL, "
        "account_changed INTEGER NOT NULL, "
        "UNIQUE(intent_id, leg_id), "
        "CHECK(side IN ('BUY', 'SELL')), "
        "CHECK(status IN ('PENDING', 'FILLED', 'PARTIAL', 'REJECTED', "
        "'CANCELLED', 'UNKNOWN')), "
        "CHECK(recovery_required IN (0, 1)))"
    )
    connection.execute(
        "CREATE INDEX simulation_intents_by_status "
        "ON simulation_intents(status, recovery_required)"
    )


def _create_simulation_recovery_table(connection: sqlite3.Connection) -> None:
    connection.execute(
        "CREATE TABLE simulation_recovery_events ("
        "sequence INTEGER PRIMARY KEY AUTOINCREMENT, "
        "event_digest TEXT NOT NULL UNIQUE, payload_json TEXT NOT NULL)"
    )


def _reconciliation_appender(
    connection: sqlite3.Connection, existing_count: int
) -> ReconciliationAppend:
    appended = 0

    def append(event: dict[str, object]) -> None:
        nonlocal appended
        payload_json = _canonical_json(event)
        payload_bytes = payload_json.encode("ascii")
        if len(payload_bytes) > _MAX_RECONCILIATION_EVENT_BYTES:
            raise ValueError("reconciliation event exceeds the bounded size")
        event_digest = hashlib.sha256(payload_bytes).hexdigest()
        prior = connection.execute(
            "SELECT payload_json FROM reconciliation_events WHERE event_digest = ?",
            (event_digest,),
        ).fetchone()
        if prior is not None:
            if prior[0] != payload_json:
                raise PortfolioManagerStoreCorruption(
                    "reconciliation event identity is inconsistent"
                )
            return
        if existing_count + appended >= _MAX_RECONCILIATION_EVENTS:
            raise PortfolioManagerStoreError("reconciliation history capacity reached")
        connection.execute(
            "INSERT INTO reconciliation_events "
            "(event_digest, payload_json) VALUES (?, ?)",
            (event_digest, payload_json),
        )
        appended += 1

    return append


def _load_simulation_recovery_events(
    connection: sqlite3.Connection,
) -> tuple[StoredSimulationRecovery, ...]:
    rows = connection.execute(
        "SELECT sequence, event_digest, payload_json "
        "FROM simulation_recovery_events ORDER BY sequence"
    ).fetchall()
    if len(rows) > _MAX_SIMULATION_RECOVERY_EVENTS:
        raise PortfolioManagerStoreCorruption(
            "simulation recovery history exceeds its bound"
        )
    try:
        return tuple(
            StoredSimulationRecovery(row[0], str(row[1]), str(row[2])) for row in rows
        )
    except (TypeError, ValueError):
        raise PortfolioManagerStoreCorruption(
            "stored simulation recovery history is malformed"
        ) from None


def _current_simulation_recovery_events(
    connection: sqlite3.Connection, account_fingerprint: str
) -> dict[tuple[str, str], dict[str, object]]:
    latest: dict[tuple[str, str], dict[str, object]] = {}
    for stored in _load_simulation_recovery_events(connection):
        payload = json.loads(stored.payload_json)
        if payload["account_fingerprint"] != account_fingerprint:
            raise PortfolioManagerStoreCorruption(
                "stored simulation recovery account binding is inconsistent"
            )
        key = (str(payload["intent_id"]), str(payload["leg_id"]))
        latest[key] = payload
    return latest


def _effective_simulation_outcome(
    stored: StoredSimulationIntent,
    recovery_by_intent: dict[tuple[str, str], dict[str, object]],
) -> dict[str, object]:
    event = recovery_by_intent.get((str(stored.intent_id), str(stored.leg_id)))
    if event is not None:
        return event["outcome"]
    response = {} if stored.response_json is None else json.loads(stored.response_json)
    response_data = response.get("response")
    reconciliation = response.get("reconciliation")
    cumulative = _stored_simulation_cumulative(stored)
    fact_ids: list[str] = []
    reconciliation_status = None
    if isinstance(reconciliation, dict):
        raw_quantity = reconciliation.get("cumulative_filled_quantity")
        if raw_quantity is not None:
            cumulative = Decimal(str(raw_quantity))
        raw_ids = reconciliation.get("fact_ids")
        if isinstance(raw_ids, list):
            fact_ids = [str(item) for item in raw_ids]
        raw_status = reconciliation.get("status")
        if raw_status is not None:
            reconciliation_status = str(raw_status)
    terminal = isinstance(response_data, dict) and response_data.get("disposition") in {
        "FILLED",
        "REJECTED",
        "CANCELLED",
    }
    return {
        "status": stored.status,
        "recovery_required": stored.recovery_required,
        "account_changed": stored.account_changed,
        "account_changed_at": (
            None
            if not stored.account_changed or stored.response_at is None
            else stored.response_at.astimezone(UTC).isoformat()
        ),
        "cumulative_filled_quantity": (None if cumulative is None else str(cumulative)),
        "terminal": terminal,
        "recovery_state": "REQUIRED" if stored.recovery_required else "NOT_REQUIRED",
        "reconciliation_status": reconciliation_status,
        "reason": None,
        "fact_ids": fact_ids,
    }


def _validate_simulation_recovery_payload(payload: dict[str, object]) -> None:
    if set(payload) != {
        "schema",
        "account_fingerprint",
        "intent_id",
        "leg_id",
        "request_digest",
        "fact",
        "outcome",
    }:
        raise ValueError("simulation recovery payload keys are malformed")
    if (
        payload["schema"] != "pm-simulated-recovery/v1"
        or not isinstance(payload["account_fingerprint"], str)
        or _HEX64.fullmatch(payload["account_fingerprint"]) is None
        or not isinstance(payload["request_digest"], str)
        or _HEX64.fullmatch(payload["request_digest"]) is None
    ):
        raise ValueError("simulation recovery identity is malformed")
    try:
        UUID(str(payload["intent_id"]))
        UUID(str(payload["leg_id"]))
    except (TypeError, ValueError):
        raise ValueError("simulation recovery identity is malformed") from None
    fact = payload["fact"]
    if not isinstance(fact, dict) or set(fact) != {
        "response_id",
        "response_digest",
        "response_at",
        "disposition",
        "response_filled_quantity",
        "filled_quantity",
        "certainty",
        "terminal",
        "fact_id",
    }:
        raise ValueError("simulation recovery fact is malformed")
    try:
        UUID(str(fact["response_id"]))
        UUID(str(fact["fact_id"]))
        observed_at = datetime.fromisoformat(str(fact["response_at"]))
        quantity = Decimal(str(fact["filled_quantity"]))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError("simulation recovery fact is malformed") from None
    if (
        not isinstance(fact["response_digest"], str)
        or _HEX64.fullmatch(fact["response_digest"]) is None
        or fact["disposition"]
        not in {"FILLED", "PARTIAL", "REJECTED", "CANCELLED", "UNKNOWN"}
        or fact["certainty"] not in {"CONFIRMED", "PARTIAL", "UNKNOWN"}
        or type(fact["terminal"]) is not bool
        or not isinstance(observed_at, datetime)
        or observed_at.tzinfo is None
        or observed_at.utcoffset() is None
        or not quantity.is_finite()
        or quantity < 0
        or (fact["certainty"] == "UNKNOWN" and fact["terminal"])
    ):
        raise ValueError("simulation recovery fact is malformed")
    response_quantity = fact["response_filled_quantity"]
    if response_quantity is not None:
        try:
            parsed_response_quantity = Decimal(str(response_quantity))
        except (InvalidOperation, TypeError, ValueError):
            raise ValueError(
                "simulation recovery response quantity is malformed"
            ) from None
        if not parsed_response_quantity.is_finite() or parsed_response_quantity < 0:
            raise ValueError("simulation recovery response quantity is malformed")
    if response_quantity is not None and parsed_response_quantity != quantity:
        raise ValueError("simulation recovery quantities are inconsistent")
    disposition = fact["disposition"]
    certainty = fact["certainty"]
    if (
        (disposition == "UNKNOWN" and (certainty != "UNKNOWN" or fact["terminal"]))
        or (
            disposition == "FILLED"
            and (certainty != "CONFIRMED" or not fact["terminal"])
        )
        or (
            disposition == "REJECTED"
            and (certainty != "CONFIRMED" or not fact["terminal"] or quantity != 0)
        )
        or (disposition == "PARTIAL" and (certainty != "PARTIAL" or fact["terminal"]))
        or (
            disposition == "CANCELLED"
            and (
                not fact["terminal"]
                or certainty != ("PARTIAL" if quantity > 0 else "CONFIRMED")
            )
        )
    ):
        raise ValueError("simulation recovery certainty is inconsistent")
    response_record = {
        "schema": "pm-simulated-response/v1",
        "disposition": fact["disposition"],
        "response_id": fact["response_id"],
        "response_at": fact["response_at"],
        "filled_quantity": response_quantity,
    }
    if (
        hashlib.sha256(_canonical_json(response_record).encode("ascii")).hexdigest()
        != fact["response_digest"]
    ):
        raise ValueError("simulation recovery response digest is inconsistent")
    outcome = payload["outcome"]
    if not isinstance(outcome, dict) or set(outcome) != {
        "status",
        "recovery_required",
        "account_changed",
        "account_changed_at",
        "cumulative_filled_quantity",
        "terminal",
        "recovery_state",
        "reconciliation_status",
        "reason",
        "fact_ids",
    }:
        raise ValueError("simulation recovery outcome is malformed")
    try:
        cumulative = Decimal(str(outcome["cumulative_filled_quantity"]))
        account_changed_at = (
            None
            if outcome["account_changed_at"] is None
            else datetime.fromisoformat(str(outcome["account_changed_at"]))
        )
        fact_ids = outcome["fact_ids"]
        if not isinstance(fact_ids, list) or any(
            not isinstance(item, str) for item in fact_ids
        ):
            raise ValueError("recovery fact IDs are malformed")
        for item in fact_ids:
            UUID(item)
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError("simulation recovery outcome is malformed") from None
    if (
        outcome["status"] not in _SIMULATION_STATUSES
        or type(outcome["recovery_required"]) is not bool
        or type(outcome["account_changed"]) is not bool
        or type(outcome["terminal"]) is not bool
        or outcome["recovery_state"] not in {"REQUIRED", "RECOVERED", "BLOCKED"}
        or outcome["recovery_required"] != (outcome["recovery_state"] != "RECOVERED")
        or not cumulative.is_finite()
        or cumulative < 0
        or (
            account_changed_at is not None
            and (
                account_changed_at.tzinfo is None
                or account_changed_at.utcoffset() is None
            )
        )
        or (outcome["account_changed"] and account_changed_at is None)
        or (
            outcome["reconciliation_status"] is not None
            and outcome["reconciliation_status"]
            not in {"CONFIRMED", "PARTIAL", "UNKNOWN", "REPLAY", "REPLAY_REJECTED"}
        )
        or (outcome["reason"] is not None and not isinstance(outcome["reason"], str))
    ):
        raise ValueError("simulation recovery outcome is malformed")


def _simulation_recovery_appender(
    connection: sqlite3.Connection, existing_count: int
) -> Callable[[dict[str, object]], None]:
    appended = 0

    def append(event: dict[str, object]) -> None:
        nonlocal appended
        payload_json = _canonical_json(event)
        payload_bytes = payload_json.encode("ascii")
        if len(payload_bytes) > _MAX_SIMULATION_RECORD_BYTES:
            raise ValueError("simulation recovery event exceeds the bounded size")
        event_digest = hashlib.sha256(
            _canonical_json(_simulation_recovery_core(event)).encode("ascii")
        ).hexdigest()
        prior = connection.execute(
            "SELECT payload_json FROM simulation_recovery_events "
            "WHERE event_digest = ?",
            (event_digest,),
        ).fetchone()
        if prior is not None:
            if prior[0] != payload_json:
                raise PortfolioManagerStoreCorruption(
                    "simulation recovery event identity is inconsistent"
                )
            return
        if existing_count + appended >= _MAX_SIMULATION_RECOVERY_EVENTS:
            raise PortfolioManagerStoreError(
                "simulation recovery history capacity reached"
            )
        connection.execute(
            "INSERT INTO simulation_recovery_events "
            "(event_digest, payload_json) VALUES (?, ?)",
            (event_digest, payload_json),
        )
        appended += 1

    return append


def _simulation_recovery_core(
    payload: dict[str, object],
) -> dict[str, object]:
    return {key: value for key, value in payload.items() if key != "outcome"}


def _stored_simulation_cumulative(
    stored: StoredSimulationIntent,
) -> Decimal | None:
    if stored.response_json is None:
        return Decimal(0)
    response = json.loads(stored.response_json)
    reconciliation = response.get("reconciliation")
    if not isinstance(reconciliation, dict):
        return Decimal(0)
    raw_quantity = reconciliation.get("cumulative_filled_quantity")
    if raw_quantity is None:
        # Legacy projections with reconciliation facts need the canonical book.
        return None
    try:
        quantity = Decimal(str(raw_quantity))
    except (InvalidOperation, TypeError, ValueError):
        raise PortfolioManagerStoreCorruption(
            "stored simulation cumulative fill is malformed"
        ) from None
    if not quantity.is_finite() or quantity < 0:
        raise PortfolioManagerStoreCorruption(
            "stored simulation cumulative fill is malformed"
        )
    return quantity


def _require_columns(
    connection: sqlite3.Connection, table: str, expected: set[str]
) -> None:
    columns = {
        row[1] for row in connection.execute(f"PRAGMA table_info({table})").fetchall()
    }
    if columns != expected:
        raise PortfolioManagerStoreCorruption("history database schema is incomplete")


def _canonical_json(payload: dict[str, object]) -> str:
    if not isinstance(payload, dict):
        raise TypeError("reconciliation event must be an object")
    try:
        return json.dumps(
            payload,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        )
    except (TypeError, ValueError):
        raise ValueError("reconciliation event must contain canonical JSON") from None


def _load_reconciliation_events(
    connection: sqlite3.Connection,
) -> tuple[tuple[str, dict[str, object]], ...]:
    rows = connection.execute(
        "SELECT sequence, event_digest, payload_json "
        "FROM reconciliation_events ORDER BY sequence"
    ).fetchall()
    high_water_row = connection.execute(
        "SELECT seq FROM sqlite_sequence WHERE name = 'reconciliation_events'"
    ).fetchone()
    high_water = 0 if high_water_row is None else high_water_row[0]
    if (
        type(high_water) is not int
        or high_water != len(rows)
        or any(row[0] != index for index, row in enumerate(rows, start=1))
    ):
        raise PortfolioManagerStoreCorruption(
            "stored reconciliation history is incomplete"
        )
    events = []
    for _, event_digest, payload_json in rows:
        payload_text = str(payload_json)
        try:
            payload_bytes = payload_text.encode("ascii")
        except UnicodeEncodeError:
            raise PortfolioManagerStoreCorruption(
                "stored reconciliation event is malformed"
            ) from None
        if (
            len(payload_bytes) > _MAX_RECONCILIATION_EVENT_BYTES
            or hashlib.sha256(payload_bytes).hexdigest() != event_digest
        ):
            raise PortfolioManagerStoreCorruption(
                "stored reconciliation event is malformed"
            )
        try:
            payload = json.loads(payload_text)
        except json.JSONDecodeError:
            raise PortfolioManagerStoreCorruption(
                "stored reconciliation event is malformed"
            ) from None
        if not isinstance(payload, dict) or _canonical_json(payload) != payload_text:
            raise PortfolioManagerStoreCorruption(
                "stored reconciliation event is malformed"
            )
        events.append((str(event_digest), payload))
    return tuple(events)


def _restore_existing_reconciliation(
    connection: sqlite3.Connection,
    outcome: StoredOutcome,
    restore: ReconciliationRestore | None,
) -> None:
    try:
        payload = json.loads(outcome.payload_json)
    except json.JSONDecodeError:
        raise PortfolioManagerStoreCorruption(
            "stored decision history is malformed"
        ) from None
    audit = payload.get("audit")
    brokerage = audit.get("brokerage") if isinstance(audit, dict) else None
    reconciliation = (
        brokerage.get("reconciliation") if isinstance(brokerage, dict) else None
    )
    if (
        not isinstance(reconciliation, dict)
        or reconciliation.get("durability") != "DURABLE_SYNTHETIC"
    ):
        return
    schema = connection.execute(
        "SELECT value FROM store_metadata WHERE name = 'schema'"
    ).fetchone()
    if schema is None or schema[0] != _SCHEMA_V2:
        raise PortfolioManagerStoreCorruption(
            "durable reconciliation history is unavailable"
        )
    if restore is None:
        raise PortfolioManagerStoreCorruption(
            "durable reconciliation restore is required"
        )
    restore(outcome, _load_reconciliation_events(connection))


def _stored(row: tuple[object, ...]) -> StoredOutcome:
    intent_key, snapshot_id, digest, timestamp, payload = row
    try:
        outcome = StoredOutcome(
            str(intent_key),
            UUID(str(snapshot_id)),
            str(digest),
            datetime.fromisoformat(str(timestamp)),
            str(payload),
        )
    except (TypeError, ValueError):
        raise PortfolioManagerStoreCorruption(
            "stored decision history is malformed"
        ) from None
    return outcome


def _simulation_intent(row: tuple[object, ...] | None) -> StoredSimulationIntent:
    if row is None:
        raise PortfolioManagerStoreCorruption("stored simulated intent is missing")
    (
        sequence,
        intent_id,
        leg_id,
        account_fingerprint,
        request_digest,
        request_json,
        status,
        reserved_at,
        response_digest,
        response_json,
        response_at,
        recovery_required,
        account_changed,
    ) = row
    try:
        if type(recovery_required) is not int or recovery_required not in (0, 1):
            raise ValueError("stored recovery flag is malformed")
        if type(account_changed) is not int or account_changed not in (0, 1):
            raise ValueError("stored account-change flag is malformed")
        request_text = str(request_json)
        request_bytes = request_text.encode("ascii")
        request = json.loads(request_text)
        if (
            len(request_bytes) > _MAX_SIMULATION_RECORD_BYTES
            or not isinstance(request, dict)
            or _canonical_json(request) != request_text
            or hashlib.sha256(request_bytes).hexdigest() != request_digest
            or request.get("mode") != "SIMULATION / DISARMED"
            or request.get("intent_id") != str(intent_id)
            or request.get("leg_id") != str(leg_id)
            or request.get("account_fingerprint") != account_fingerprint
        ):
            raise ValueError("stored simulation request is inconsistent")

        response_value = None if response_json is None else str(response_json)
        response_time = (
            None if response_at is None else datetime.fromisoformat(str(response_at))
        )
        if response_value is not None:
            if response_time is None:
                raise ValueError("stored response timestamp is missing")
            response_bytes = response_value.encode("ascii")
            decoded = json.loads(response_value)
            if (
                len(response_bytes) > _MAX_SIMULATION_RECORD_BYTES
                or not isinstance(decoded, dict)
                or set(decoded) - {"response", "reconciliation"}
                or "response" not in decoded
                or _canonical_json(decoded) != response_value
                or not isinstance(decoded["response"], dict)
                or hashlib.sha256(
                    _canonical_json(decoded["response"]).encode("ascii")
                ).hexdigest()
                != response_digest
                or decoded["response"].get("disposition") != status
                or decoded["response"].get("response_at")
                != response_time.astimezone(UTC).isoformat()
                or (
                    "reconciliation" in decoded
                    and not isinstance(decoded["reconciliation"], dict)
                )
            ):
                raise ValueError("stored simulation response is inconsistent")

        return StoredSimulationIntent(
            sequence=int(sequence),
            intent_id=UUID(str(intent_id)),
            leg_id=UUID(str(leg_id)),
            account_fingerprint=str(account_fingerprint),
            request_digest=str(request_digest),
            request_json=request_text,
            status=str(status),
            reserved_at=datetime.fromisoformat(str(reserved_at)),
            response_digest=None if response_digest is None else str(response_digest),
            response_json=response_value,
            response_at=response_time,
            recovery_required=recovery_required == 1,
            account_changed=account_changed == 1,
        )
    except (TypeError, ValueError, UnicodeEncodeError, json.JSONDecodeError):
        raise PortfolioManagerStoreCorruption(
            "stored simulated intent is malformed"
        ) from None
