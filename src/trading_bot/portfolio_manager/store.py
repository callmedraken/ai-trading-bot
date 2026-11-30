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
from pathlib import Path
from typing import TypeVar
from uuid import UUID

_HEX64 = re.compile(r"[0-9a-f]{64}\Z")
_SCHEMA = "portfolio-manager-history/v1"
_SCHEMA_V2 = "portfolio-manager-history/v2"
_V1_TABLES = frozenset({"store_metadata", "outcomes"})
_V2_TABLES = frozenset({"store_metadata", "outcomes", "reconciliation_events"})
_MAX_RECONCILIATION_EVENT_BYTES = 8192
_MAX_RECONCILIATION_EVENTS = 10_000
_ResultT = TypeVar("_ResultT")
ReconciliationEvent = dict[str, object]
ReconciliationAppend = Callable[[ReconciliationEvent], None]
ReconciliationOperation = Callable[
    [tuple[tuple[str, ReconciliationEvent], ...], ReconciliationAppend], _ResultT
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

    def _transaction(self) -> _StoreTransaction:
        return _StoreTransaction(self._path, self._account_fingerprint)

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


class _StoreTransaction:
    def __init__(
        self,
        path: Path,
        account_fingerprint: str,
        *,
        reconciliation: bool = False,
    ) -> None:
        self._path = path
        self._account_fingerprint = account_fingerprint
        self._reconciliation = reconciliation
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
                require_reconciliation=self._reconciliation,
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
        if require_reconciliation:
            _create_reconciliation_table(connection)
            schema = _SCHEMA_V2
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
        if require_reconciliation:
            _create_reconciliation_table(connection)
            connection.execute(
                "UPDATE store_metadata SET value = ? WHERE name = 'schema'",
                (_SCHEMA_V2,),
            )
        return

    if existing_tables != _V2_TABLES:
        raise PortfolioManagerStoreCorruption("history database schema is incomplete")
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
