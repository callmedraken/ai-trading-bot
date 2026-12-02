"""Durable, account-bound replay for the fake PM reconciliation surface."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from uuid import UUID

from trading_bot.domain import Symbol
from trading_bot.domain._validation import normalize_utc
from trading_bot.portfolio_manager.brokerage import (
    BrokerageBindingError,
    BrokerageProposal,
    BrokerOrderFact,
    FactCertainty,
    FakeReconciliationBook,
    ReconciliationResult,
    ReconciliationStatus,
    _id,
)
from trading_bot.portfolio_manager.models import canonical_decimal, decimal_sum
from trading_bot.portfolio_manager.planning import PreviewSide
from trading_bot.portfolio_manager.store import (
    PortfolioManagerStore,
    PortfolioManagerStoreCorruption,
    ReconciliationAppend,
    ReconciliationEvent,
)

_EVENT_SCHEMA = "portfolio-manager-reconciliation-event/v1"
_HEX64 = re.compile(r"[0-9a-f]{64}\Z")
_MAX_PROVIDER_ORDER_ID = 256
_RECONCILIATION_REASONS = frozenset(
    {
        "STALE_RECONCILIATION_FACT",
        "FACT_ID_REUSED_WITH_DIFFERENT_CONTENT",
        "PROVIDER_ORDER_ID_REUSED",
        "PROVIDER_ORDER_ID_REPLACED",
        "OBSERVATION_TIME_REGRESSED",
        "TERMINAL_STATE_REGRESSED",
        "TERMINAL_ECONOMICS_CONFLICT",
        "FILLED_QUANTITY_REGRESSED",
        "PRIOR_FACT_IS_UNCERTAIN",
        "UNCERTAIN_BROKER_UPDATE",
        "PARTIAL_BROKER_UPDATE",
        "INTENT_ID_BOUND_TO_DIFFERENT_PREVIEW",
        "PERSISTENT_RECOVERY_REQUIRED",
        "RECOVERY_FACT_NOT_NEWER_THAN_HOLD",
        "EQUAL_TIME_OBSERVATION_CONFLICT",
        "RECONCILIATION_CONFLICT",
        "RECONCILIATION_UNCERTAIN",
        "UNCERTAIN_LEG_REMAINS",
        "PARTIAL_LEG_SET",
    }
)
_FACT_KEYS = frozenset(
    {
        "fact_id",
        "provider_order_id",
        "intent_id",
        "account_fingerprint",
        "symbol",
        "side",
        "requested_quantity",
        "filled_quantity",
        "certainty",
        "observed_at",
        "terminal",
    }
)
_EVENT_KEYS = frozenset(
    {
        "schema",
        "account_fingerprint",
        "intent_id",
        "proposal_digest",
        "fact",
        "recovery",
        "outcome",
        "holds",
        "clears",
    }
)
_OUTCOME_KEYS = frozenset(
    {
        "accepted",
        "status",
        "reason",
        "recovery_required",
        "cumulative_filled_quantity",
        "fact_ids",
    }
)
_PreparedFacts = tuple[
    tuple[BrokerOrderFact, ...],
    datetime,
    timedelta,
    bool,
    bool,
    str,
    tuple[dict[str, object], ...],
]


@dataclass(frozen=True, slots=True)
class SyntheticReconciliationRequest:
    """Pure fake facts awaiting the service's preview-admission boundary."""

    proposal: BrokerageProposal
    facts: tuple[BrokerOrderFact, ...]
    as_of: datetime
    maximum_age: timedelta = timedelta(minutes=5)

    def __post_init__(self) -> None:
        if not isinstance(self.proposal, BrokerageProposal):
            raise TypeError("proposal must be BrokerageProposal")
        if not self.proposal.ready_for_manual_approval:
            raise BrokerageBindingError("synthetic request requires a ready preview")
        facts = tuple(self.facts)
        if not facts or any(not isinstance(item, BrokerOrderFact) for item in facts):
            raise ValueError("facts must contain BrokerOrderFact values")
        if any(
            item.intent_id != self.proposal.intent_id
            or item.account_fingerprint != self.proposal.account_fingerprint
            or len(item.provider_order_id) > _MAX_PROVIDER_ORDER_ID
            or not any(
                trade.symbol == item.symbol
                and trade.side is item.side
                and trade.quantity == item.requested_quantity
                for trade in self.proposal.trades
            )
            for item in facts
        ):
            raise BrokerageBindingError("synthetic facts do not match their proposal")
        if not isinstance(self.maximum_age, timedelta) or self.maximum_age <= timedelta(
            0
        ):
            raise ValueError("maximum_age must be a positive timedelta")
        object.__setattr__(self, "facts", facts)
        object.__setattr__(self, "as_of", normalize_utc(self.as_of, "as_of"))


class DurableFakeReconciliationBook:
    """Persist injected facts and recovery holds in the PM account store.

    All state changes use the decision store's SQLite transaction, so separate
    service instances serialize validation and append. Only typed fact fields
    and sanitized outcomes are retained; there is no provider or dispatch API.
    """

    def __init__(self, store: PortfolioManagerStore) -> None:
        if not isinstance(store, PortfolioManagerStore):
            raise TypeError("PortfolioManagerStore required")
        self._store = store

    def apply(
        self,
        proposal: BrokerageProposal,
        fact: BrokerOrderFact,
        *,
        as_of: datetime,
        maximum_age: timedelta = timedelta(minutes=5),
        recovery: bool = False,
        terminal_recovery_only: bool = False,
    ) -> ReconciliationResult:
        results, _ = self.apply_many(
            proposal,
            (fact,),
            as_of=as_of,
            maximum_age=maximum_age,
            recovery=recovery,
            terminal_recovery_only=terminal_recovery_only,
        )
        return results[0]

    def apply_many(
        self,
        proposal: BrokerageProposal,
        facts: tuple[BrokerOrderFact, ...],
        *,
        as_of: datetime,
        maximum_age: timedelta = timedelta(minutes=5),
        recovery: bool = False,
        terminal_recovery_only: bool = False,
    ) -> tuple[tuple[ReconciliationResult, ...], tuple[ReconciliationResult, ...]]:
        """Atomically append a sequence and return its immediate replay results."""
        prepared = self._prepare_many(
            proposal,
            facts,
            as_of,
            maximum_age=maximum_age,
            recovery=recovery,
            terminal_recovery_only=terminal_recovery_only,
        )
        return self._store.with_reconciliation_transaction(
            lambda events, append: self._apply_many_prepared(
                proposal, prepared, append, events
            )
        )

    def current_result(self, proposal: BrokerageProposal) -> ReconciliationResult:
        """Read the canonical cumulative reconciliation state for a proposal."""
        if not isinstance(proposal, BrokerageProposal):
            raise TypeError("proposal must be BrokerageProposal")

        def project(events, _append):
            book, intent_digests, holds = _restore(
                events, self._store.account_fingerprint
            )
            proposal_digest = hashlib.sha256(
                proposal.preview_digest.encode("ascii")
            ).hexdigest()
            prior_digest = intent_digests.get(proposal.intent_id)
            if prior_digest is not None and prior_digest != proposal_digest:
                raise BrokerageBindingError(
                    "intent ID is bound to a different reconciliation preview"
                )
            result = book._result(proposal, ReconciliationStatus.REPLAY)
            return _apply_active_holds(result, holds, proposal)

        return self._store.with_reconciliation_transaction(project)

    def apply_many_in_transaction(
        self,
        proposal: BrokerageProposal,
        facts: tuple[BrokerOrderFact, ...],
        *,
        as_of: datetime,
        maximum_age: timedelta,
        recovery: bool,
        terminal_recovery_only: bool = False,
        events: tuple[tuple[str, ReconciliationEvent], ...],
        append: ReconciliationAppend,
    ) -> tuple[tuple[ReconciliationResult, ...], tuple[ReconciliationResult, ...]]:
        """Apply facts inside the caller's admitted outcome transaction."""
        prepared = self._prepare_many(
            proposal,
            facts,
            as_of,
            maximum_age=maximum_age,
            recovery=recovery,
            terminal_recovery_only=terminal_recovery_only,
        )
        return self._apply_many_prepared(proposal, prepared, append, events)

    def _prepare_many(
        self,
        proposal: BrokerageProposal,
        facts: tuple[BrokerOrderFact, ...],
        as_of: datetime,
        *,
        maximum_age: timedelta,
        recovery: bool,
        terminal_recovery_only: bool,
    ) -> _PreparedFacts:
        if not isinstance(proposal, BrokerageProposal):
            raise TypeError("proposal must be BrokerageProposal")
        facts = tuple(facts)
        if not facts or any(not isinstance(item, BrokerOrderFact) for item in facts):
            raise ValueError("facts must contain BrokerOrderFact values")
        if not isinstance(maximum_age, timedelta) or maximum_age <= timedelta(0):
            raise ValueError("maximum_age must be a positive timedelta")
        if not isinstance(recovery, bool):
            raise TypeError("recovery must be bool")
        if not isinstance(terminal_recovery_only, bool):
            raise TypeError("terminal_recovery_only must be bool")
        if terminal_recovery_only and not recovery:
            raise ValueError("terminal_recovery_only requires recovery=True")
        stamp = normalize_utc(as_of, "as_of")
        for fact in facts:
            _validate_binding(self._store, proposal, fact)
            if len(fact.provider_order_id) > _MAX_PROVIDER_ORDER_ID:
                raise BrokerageBindingError("provider order identity exceeds its bound")
        proposal_digest = hashlib.sha256(
            proposal.preview_digest.encode("ascii")
        ).hexdigest()
        fact_records = tuple(_fact_record(item) for item in facts)
        return (
            facts,
            stamp,
            maximum_age,
            recovery,
            terminal_recovery_only,
            proposal_digest,
            fact_records,
        )

    def _apply_many_prepared(
        self,
        proposal: BrokerageProposal,
        prepared: _PreparedFacts,
        append: ReconciliationAppend,
        events: tuple[tuple[str, ReconciliationEvent], ...],
    ) -> tuple[tuple[ReconciliationResult, ...], tuple[ReconciliationResult, ...]]:
        (
            facts,
            stamp,
            maximum_age,
            recovery,
            terminal_recovery_only,
            proposal_digest,
            fact_records,
        ) = prepared
        book, intent_digests, holds = _restore(events, self._store.account_fingerprint)
        results = tuple(
            self._apply_locked(
                book,
                intent_digests,
                holds,
                proposal,
                fact,
                record,
                proposal_digest,
                stamp,
                maximum_age,
                recovery,
                terminal_recovery_only,
                append,
            )
            for fact, record in zip(facts, fact_records, strict=True)
        )
        replays = tuple(
            _apply_active_holds(
                book._result(proposal, ReconciliationStatus.REPLAY),
                holds,
                proposal,
            )
            if book._by_fact.get(fact.fact_id) == fact
            else result
            for fact, result in zip(facts, results, strict=True)
        )
        return results, replays

    def _apply_locked(
        self,
        book: FakeReconciliationBook,
        intent_digests: dict[UUID, str],
        holds: dict[tuple[UUID, str], tuple[str, datetime]],
        proposal: BrokerageProposal,
        fact: BrokerOrderFact,
        fact_record: dict[str, object],
        proposal_digest: str,
        as_of: datetime,
        maximum_age: timedelta,
        recovery: bool,
        terminal_recovery_only: bool,
        append,
    ) -> ReconciliationResult:
        intent_id = proposal.intent_id
        leg_scope = _leg_scope(fact)
        previous_digest = intent_digests.get(intent_id)
        intent_hold = holds.get((intent_id, "intent"))
        leg_hold = holds.get((intent_id, leg_scope))
        relevant_hold = max(
            (item for item in (intent_hold, leg_hold) if item is not None),
            key=lambda item: item[1],
            default=None,
        )
        hold_changes: dict[tuple[UUID, str], tuple[str, datetime]] = {}
        clear_scopes: set[tuple[UUID, str]] = set()
        prior_fact = book._by_fact.get(fact.fact_id)
        was_known = prior_fact is not None
        conflict_owner = book._by_provider_id.get(fact.provider_order_id)

        if previous_digest is not None and previous_digest != proposal_digest:
            result = book._result(
                proposal,
                ReconciliationStatus.REPLAY_REJECTED,
                reason="INTENT_ID_BOUND_TO_DIFFERENT_PREVIEW",
                recovery_required=True,
            )
            _hold(
                hold_changes,
                holds,
                intent_id,
                "intent",
                result.reason,
                fact.observed_at,
            )
        elif prior_fact == fact:
            # An exact admitted fact is idempotent even after its observation
            # window expires. It cannot refresh state or clear a hold.
            result = book._result(proposal, ReconciliationStatus.REPLAY)
            return _apply_active_holds(result, holds, proposal)
        elif prior_fact is not None:
            result = book._result(
                proposal,
                ReconciliationStatus.REPLAY_REJECTED,
                reason="FACT_ID_REUSED_WITH_DIFFERENT_CONTENT",
                recovery_required=True,
            )
        elif relevant_hold is not None and not recovery:
            result = book._result(
                proposal,
                ReconciliationStatus.UNKNOWN,
                reason="PERSISTENT_RECOVERY_REQUIRED",
                recovery_required=True,
            )
        elif (
            relevant_hold is not None
            and recovery
            and fact.observed_at <= relevant_hold[1]
        ):
            result = book._result(
                proposal,
                ReconciliationStatus.UNKNOWN,
                reason="RECOVERY_FACT_NOT_NEWER_THAN_HOLD",
                recovery_required=True,
            )
        elif _equal_time_conflict(book, fact):
            result = book._result(
                proposal,
                ReconciliationStatus.REPLAY_REJECTED,
                reason="EQUAL_TIME_OBSERVATION_CONFLICT",
                recovery_required=True,
            )
            _hold(
                hold_changes,
                holds,
                intent_id,
                leg_scope,
                result.reason,
                fact.observed_at,
            )
        else:
            result = book.apply(
                proposal,
                fact,
                as_of=as_of,
                maximum_age=maximum_age,
                recovery=recovery,
            )

        accepted = (
            not was_known
            and book._by_fact.get(fact.fact_id) == fact
            and result.status is not ReconciliationStatus.REPLAY_REJECTED
        )
        if result.reason == "STALE_RECONCILIATION_FACT":
            _hold(
                hold_changes,
                holds,
                intent_id,
                leg_scope,
                result.reason,
                fact.observed_at,
            )
        elif result.status is ReconciliationStatus.REPLAY_REJECTED:
            _hold(
                hold_changes,
                holds,
                intent_id,
                leg_scope,
                result.reason or "RECONCILIATION_CONFLICT",
                fact.observed_at,
            )
            if prior_fact is not None:
                _hold(
                    hold_changes,
                    holds,
                    prior_fact.intent_id,
                    _leg_scope(prior_fact),
                    result.reason or "RECONCILIATION_CONFLICT",
                    fact.observed_at,
                )
            if conflict_owner is not None:
                owner = book._facts.get(conflict_owner, ())
                if owner:
                    _hold(
                        hold_changes,
                        holds,
                        conflict_owner[0],
                        _leg_scope(owner[-1]),
                        result.reason or "RECONCILIATION_CONFLICT",
                        fact.observed_at,
                    )
        elif accepted and fact.certainty is FactCertainty.UNKNOWN:
            _hold(
                hold_changes,
                holds,
                intent_id,
                leg_scope,
                result.reason or "UNCERTAIN_BROKER_UPDATE",
                fact.observed_at,
            )

        if (
            accepted
            and recovery
            and fact.certainty is not FactCertainty.UNKNOWN
            and (fact.terminal or not terminal_recovery_only)
            and relevant_hold is not None
        ):
            if leg_hold is not None and fact.observed_at > leg_hold[1]:
                clear_scopes.add((intent_id, leg_scope))
                holds.pop((intent_id, leg_scope), None)
            if (
                intent_hold is not None
                and result.status is ReconciliationStatus.CONFIRMED
                and not result.recovery_required
                and fact.observed_at > intent_hold[1]
            ):
                clear_scopes.add((intent_id, "intent"))
                holds.pop((intent_id, "intent"), None)

        result = _apply_active_holds(result, holds, proposal)

        event = {
            "schema": _EVENT_SCHEMA,
            "account_fingerprint": self._store.account_fingerprint,
            "intent_id": str(intent_id),
            "proposal_digest": proposal_digest,
            "fact": fact_record,
            "recovery": recovery,
            "outcome": {
                "accepted": accepted,
                "status": result.status.value,
                "reason": result.reason,
                "recovery_required": result.recovery_required,
                "cumulative_filled_quantity": canonical_decimal(
                    result.cumulative_filled_quantity
                ),
                "fact_ids": [str(item) for item in result.fact_ids],
            },
            "holds": [
                {
                    "intent_id": str(held_intent),
                    "scope": scope,
                    "reason": reason,
                    "held_at": held_at.isoformat(),
                }
                for (held_intent, scope), (reason, held_at) in sorted(
                    hold_changes.items(), key=lambda item: (str(item[0][0]), item[0][1])
                )
            ],
            "clears": [
                {"intent_id": str(held_intent), "scope": scope}
                for held_intent, scope in sorted(
                    clear_scopes, key=lambda item: (str(item[0]), item[1])
                )
            ],
        }
        append(event)
        intent_digests.setdefault(intent_id, proposal_digest)
        return result


def _apply_active_holds(
    result: ReconciliationResult,
    holds: dict[tuple[UUID, str], tuple[str, datetime]],
    proposal: BrokerageProposal,
) -> ReconciliationResult:
    active = holds.get((proposal.intent_id, "intent")) is not None or any(
        holds.get((proposal.intent_id, f"leg:{trade.symbol}:{trade.side.value}"))
        is not None
        for trade in proposal.trades
    )
    if not active or result.status is ReconciliationStatus.REPLAY_REJECTED:
        return result
    return ReconciliationResult(
        intent_id=result.intent_id,
        account_fingerprint=result.account_fingerprint,
        status=ReconciliationStatus.UNKNOWN,
        cumulative_filled_quantity=result.cumulative_filled_quantity,
        fact_ids=result.fact_ids,
        reason=result.reason or "PERSISTENT_RECOVERY_REQUIRED",
        recovery_required=True,
    )


def _validate_binding(
    store: PortfolioManagerStore,
    proposal: BrokerageProposal,
    fact: BrokerOrderFact,
) -> None:
    if proposal.account_fingerprint != store.account_fingerprint:
        raise BrokerageBindingError("proposal account does not match durable namespace")
    if fact.account_fingerprint != proposal.account_fingerprint:
        raise BrokerageBindingError("broker fact account does not match proposal")
    if fact.intent_id != proposal.intent_id:
        raise BrokerageBindingError("broker fact intent does not match proposal")
    if not any(
        trade.symbol == fact.symbol
        and trade.side is fact.side
        and trade.quantity == fact.requested_quantity
        for trade in proposal.trades
    ):
        raise BrokerageBindingError("broker fact does not match a preview trade")


def _fact_record(fact: BrokerOrderFact) -> dict[str, object]:
    return {
        "fact_id": str(fact.fact_id),
        "provider_order_id": fact.provider_order_id,
        "intent_id": str(fact.intent_id),
        "account_fingerprint": fact.account_fingerprint,
        "symbol": str(fact.symbol),
        "side": fact.side.value,
        "requested_quantity": canonical_decimal(fact.requested_quantity),
        "filled_quantity": canonical_decimal(fact.filled_quantity),
        "certainty": fact.certainty.value,
        "observed_at": fact.observed_at.isoformat(),
        "terminal": fact.terminal,
    }


def _fact_from_record(record: object) -> BrokerOrderFact:
    if not isinstance(record, dict) or set(record) != _FACT_KEYS:
        raise PortfolioManagerStoreCorruption("stored reconciliation fact is malformed")
    try:
        provider_order_id = record["provider_order_id"]
        if (
            not isinstance(provider_order_id, str)
            or not provider_order_id.strip()
            or len(provider_order_id) > _MAX_PROVIDER_ORDER_ID
        ):
            raise ValueError("provider order identity is malformed")
        return BrokerOrderFact(
            fact_id=UUID(str(record["fact_id"])),
            provider_order_id=provider_order_id,
            intent_id=UUID(str(record["intent_id"])),
            account_fingerprint=str(record["account_fingerprint"]),
            symbol=Symbol(str(record["symbol"])),
            side=PreviewSide(str(record["side"])),
            requested_quantity=Decimal(str(record["requested_quantity"])),
            filled_quantity=Decimal(str(record["filled_quantity"])),
            certainty=FactCertainty(str(record["certainty"])),
            observed_at=datetime.fromisoformat(str(record["observed_at"])),
            terminal=record["terminal"],
        )
    except (InvalidOperation, TypeError, ValueError):
        raise PortfolioManagerStoreCorruption(
            "stored reconciliation fact is malformed"
        ) from None


def _restore(events, account_fingerprint):
    book = FakeReconciliationBook()
    intent_digests: dict[UUID, str] = {}
    holds: dict[tuple[UUID, str], tuple[str, datetime]] = {}
    for _, event in events:
        if not isinstance(event, dict) or set(event) != _EVENT_KEYS:
            raise PortfolioManagerStoreCorruption(
                "stored reconciliation event is malformed"
            )
        if (
            event["schema"] != _EVENT_SCHEMA
            or event["account_fingerprint"] != account_fingerprint
            or not isinstance(event["proposal_digest"], str)
            or _HEX64.fullmatch(event["proposal_digest"]) is None
            or not isinstance(event["recovery"], bool)
        ):
            raise PortfolioManagerStoreCorruption(
                "stored reconciliation event is malformed"
            )
        try:
            intent_id = UUID(str(event["intent_id"]))
        except (TypeError, ValueError):
            raise PortfolioManagerStoreCorruption(
                "stored reconciliation event is malformed"
            ) from None
        fact = _fact_from_record(event["fact"])
        if (
            fact.intent_id != intent_id
            or fact.account_fingerprint != account_fingerprint
        ):
            raise PortfolioManagerStoreCorruption(
                "stored reconciliation binding is malformed"
            )
        proposal_digest = event["proposal_digest"]
        bound_digest = intent_digests.setdefault(intent_id, proposal_digest)
        outcome = event["outcome"]
        if not isinstance(outcome, dict) or set(outcome) != _OUTCOME_KEYS:
            raise PortfolioManagerStoreCorruption(
                "stored reconciliation outcome is malformed"
            )
        if (
            not isinstance(outcome["accepted"], bool)
            or not isinstance(outcome["recovery_required"], bool)
            or not isinstance(outcome["status"], str)
            or outcome["status"] not in {item.value for item in ReconciliationStatus}
            or (
                outcome["reason"] is not None
                and (
                    not isinstance(outcome["reason"], str)
                    or outcome["reason"] not in _RECONCILIATION_REASONS
                )
            )
            or not isinstance(outcome["cumulative_filled_quantity"], str)
            or not isinstance(outcome["fact_ids"], list)
        ):
            raise PortfolioManagerStoreCorruption(
                "stored reconciliation outcome is malformed"
            )
        if outcome["accepted"]:
            if proposal_digest != bound_digest:
                raise PortfolioManagerStoreCorruption(
                    "stored intent binding is inconsistent"
                )
            _remember_restored(book, fact, recovery=event["recovery"])
        elif book._by_fact.get(fact.fact_id) == fact:
            raise PortfolioManagerStoreCorruption(
                "stored reconciliation acceptance is inconsistent"
            )
        status = _validate_outcome_projection(
            outcome,
            intent_id,
            proposal_digest,
            bound_digest,
            book,
        )
        clears = event["clears"]
        holds_to_apply = event["holds"]
        if not isinstance(clears, list):
            raise PortfolioManagerStoreCorruption(
                "stored recovery transition is malformed"
            )
        if not isinstance(holds_to_apply, list):
            raise PortfolioManagerStoreCorruption(
                "stored recovery transition is malformed"
            )
        for cleared in clears:
            if not isinstance(cleared, dict) or set(cleared) != {"intent_id", "scope"}:
                raise PortfolioManagerStoreCorruption(
                    "stored recovery transition is malformed"
                )
            try:
                cleared_intent = UUID(str(cleared["intent_id"]))
                scope = cleared["scope"]
                if not isinstance(scope, str) or not scope:
                    raise ValueError("recovery scope is malformed")
            except (TypeError, ValueError):
                raise PortfolioManagerStoreCorruption(
                    "stored recovery transition is malformed"
                ) from None
            existing_hold = holds.get((cleared_intent, scope))
            if (
                cleared_intent != intent_id
                or scope not in {"intent", _leg_scope(fact)}
                or existing_hold is None
                or not event["recovery"]
                or not outcome["accepted"]
                or fact.certainty is FactCertainty.UNKNOWN
                or fact.observed_at <= existing_hold[1]
                or (scope == "intent" and status is not ReconciliationStatus.CONFIRMED)
            ):
                raise PortfolioManagerStoreCorruption(
                    "stored recovery clear is inconsistent"
                )
            holds.pop((cleared_intent, scope))
        for held in holds_to_apply:
            if not isinstance(held, dict) or set(held) != {
                "intent_id",
                "scope",
                "reason",
                "held_at",
            }:
                raise PortfolioManagerStoreCorruption(
                    "stored recovery transition is malformed"
                )
            try:
                held_intent = UUID(str(held["intent_id"]))
                scope = held["scope"]
                reason = held["reason"]
                held_at = datetime.fromisoformat(str(held["held_at"]))
                if (
                    not isinstance(scope, str)
                    or not scope
                    or not isinstance(reason, str)
                    or reason not in _RECONCILIATION_REASONS
                    or held_at.tzinfo is None
                    or held_at.utcoffset() is None
                ):
                    raise ValueError("recovery hold is malformed")
            except (TypeError, ValueError):
                raise PortfolioManagerStoreCorruption(
                    "stored recovery transition is malformed"
                ) from None
            previous_hold = holds.get((held_intent, scope))
            if previous_hold is not None and held_at <= previous_hold[1]:
                raise PortfolioManagerStoreCorruption(
                    "stored recovery hold order is inconsistent"
                )
            holds[(held_intent, scope)] = (reason, held_at)
        active_intent_hold = any(key[0] == intent_id for key in holds)
        if status is ReconciliationStatus.UNKNOWN and not active_intent_hold:
            raise PortfolioManagerStoreCorruption(
                "stored uncertainty has no recovery hold"
            )
        if status is ReconciliationStatus.REPLAY_REJECTED and not active_intent_hold:
            raise PortfolioManagerStoreCorruption(
                "stored rejection has no recovery hold"
            )
        if (
            status
            in {
                ReconciliationStatus.CONFIRMED,
                ReconciliationStatus.PARTIAL,
            }
            and active_intent_hold
        ):
            raise PortfolioManagerStoreCorruption(
                "stored ready reconciliation retains a recovery hold"
            )
    return book, intent_digests, holds


def restore_retained_reconciliation(
    events: tuple[tuple[str, ReconciliationEvent], ...],
    account_fingerprint: str,
    *,
    proposal_id: UUID,
    reconciliation: dict[str, object],
) -> ReconciliationResult:
    """Validate retained history and project its latest status for the old intent."""
    if not isinstance(proposal_id, UUID):
        raise PortfolioManagerStoreCorruption(
            "stored reconciliation identity is malformed"
        )
    if not isinstance(reconciliation, dict) or set(reconciliation) != {
        "durability",
        "status",
        "fact_ids",
        "recovery_required",
        "reason",
        "cumulative_filled_quantity",
    }:
        raise PortfolioManagerStoreCorruption(
            "stored reconciliation outcome is malformed"
        )
    if reconciliation["durability"] != "DURABLE_SYNTHETIC":
        raise PortfolioManagerStoreCorruption(
            "stored reconciliation durability is malformed"
        )
    raw_ids = reconciliation["fact_ids"]
    raw_status = reconciliation["status"]
    raw_quantity = reconciliation["cumulative_filled_quantity"]
    recovery_required = reconciliation["recovery_required"]
    reason = reconciliation["reason"]
    if (
        not isinstance(raw_ids, list)
        or any(not isinstance(item, str) for item in raw_ids)
        or not isinstance(raw_status, str)
        or not isinstance(raw_quantity, str)
        or not isinstance(recovery_required, bool)
        or (reason is not None and not isinstance(reason, str))
    ):
        raise PortfolioManagerStoreCorruption(
            "stored reconciliation outcome is malformed"
        )
    try:
        required_ids = tuple(UUID(item) for item in raw_ids)
        original_status = ReconciliationStatus(raw_status)
        original_quantity = Decimal(raw_quantity)
    except (InvalidOperation, TypeError, ValueError):
        raise PortfolioManagerStoreCorruption(
            "stored reconciliation outcome is malformed"
        ) from None
    if (
        len(set(required_ids)) != len(required_ids)
        or not original_quantity.is_finite()
        or original_quantity < 0
        or canonical_decimal(original_quantity) != raw_quantity
        or (reason is not None and reason not in _RECONCILIATION_REASONS)
        or (
            original_status
            in {ReconciliationStatus.UNKNOWN, ReconciliationStatus.REPLAY_REJECTED}
            and not recovery_required
        )
        or (
            original_status
            in {ReconciliationStatus.CONFIRMED, ReconciliationStatus.PARTIAL}
            and recovery_required
        )
    ):
        raise PortfolioManagerStoreCorruption(
            "stored reconciliation outcome is malformed"
        )

    intent_id = _id("intent", proposal_id)
    book, intent_digests, holds = _restore(events, account_fingerprint)
    if intent_id not in intent_digests:
        raise PortfolioManagerStoreCorruption("stored reconciliation intent is missing")
    bound_digest = intent_digests[intent_id]
    for fact_id in required_ids:
        fact = book._by_fact.get(fact_id)
        if (
            fact is None
            or fact.intent_id != intent_id
            or fact.account_fingerprint != account_fingerprint
        ):
            raise PortfolioManagerStoreCorruption(
                "stored reconciliation facts do not match their outcome"
            )

    expected_projection = {
        "fact_ids": list(raw_ids),
        "recovery_required": recovery_required,
        "cumulative_filled_quantity": raw_quantity,
    }
    if original_status is not ReconciliationStatus.REPLAY:
        expected_projection.update(
            status=original_status.value,
            reason=reason,
        )
    intent_events = [
        event
        for _, event in events
        if event.get("intent_id") == str(intent_id)
        and event.get("proposal_digest") == bound_digest
    ]
    if not any(
        all(
            event["outcome"].get(key) == value
            for key, value in expected_projection.items()
        )
        for event in intent_events
    ):
        raise PortfolioManagerStoreCorruption(
            "stored reconciliation outcome is not retained in event history"
        )

    current = intent_events[-1]["outcome"]
    try:
        current_status = ReconciliationStatus(str(current["status"]))
        current_fact_ids = tuple(UUID(item) for item in current["fact_ids"])
        current_quantity = Decimal(str(current["cumulative_filled_quantity"]))
    except (InvalidOperation, TypeError, ValueError):
        raise PortfolioManagerStoreCorruption(
            "stored current reconciliation is malformed"
        ) from None
    if (
        len(set(current_fact_ids)) != len(current_fact_ids)
        or not current_quantity.is_finite()
        or current_quantity < 0
        or canonical_decimal(current_quantity) != current["cumulative_filled_quantity"]
        or any(
            fact_id not in book._by_fact
            or book._by_fact[fact_id].intent_id != intent_id
            or book._by_fact[fact_id].account_fingerprint != account_fingerprint
            for fact_id in current_fact_ids
        )
    ):
        raise PortfolioManagerStoreCorruption(
            "stored current reconciliation is inconsistent"
        )
    if current_status is ReconciliationStatus.CONFIRMED:
        latest_facts = [
            facts[-1]
            for (fact_intent, _symbol, _side), facts in book._facts.items()
            if fact_intent == intent_id and facts
        ]
        if not latest_facts or any(
            fact.certainty is FactCertainty.UNKNOWN or not fact.terminal
            for fact in latest_facts
        ):
            raise PortfolioManagerStoreCorruption(
                "stored confirmation contradicts retained order facts"
            )
    current_recovery_required = current["recovery_required"]
    if not isinstance(current_recovery_required, bool):
        raise PortfolioManagerStoreCorruption(
            "stored current reconciliation is malformed"
        )
    active_hold = any(held_intent == intent_id for held_intent, _ in holds)
    current_reason = current["reason"]
    if current_reason is not None and current_reason not in _RECONCILIATION_REASONS:
        raise PortfolioManagerStoreCorruption(
            "stored current reconciliation is malformed"
        )
    if active_hold:
        current_status = ReconciliationStatus.UNKNOWN
        current_recovery_required = True
        current_reason = "PERSISTENT_RECOVERY_REQUIRED"
    return ReconciliationResult(
        intent_id=intent_id,
        account_fingerprint=account_fingerprint,
        status=current_status,
        cumulative_filled_quantity=current_quantity,
        fact_ids=current_fact_ids,
        reason=current_reason,
        recovery_required=current_recovery_required,
    )


def _validate_outcome_projection(
    outcome: dict[str, object],
    intent_id: UUID,
    proposal_digest: str,
    bound_digest: str,
    book: FakeReconciliationBook,
) -> ReconciliationStatus:
    fact_ids = outcome["fact_ids"]
    if any(not isinstance(item, str) for item in fact_ids):
        raise PortfolioManagerStoreCorruption(
            "stored reconciliation outcome is malformed"
        )
    try:
        parsed_ids = tuple(UUID(item) for item in fact_ids)
        quantity = Decimal(str(outcome["cumulative_filled_quantity"]))
        status = ReconciliationStatus(str(outcome["status"]))
    except (InvalidOperation, TypeError, ValueError):
        raise PortfolioManagerStoreCorruption(
            "stored reconciliation outcome is malformed"
        ) from None
    if (
        len(set(parsed_ids)) != len(parsed_ids)
        or not quantity.is_finite()
        or quantity < 0
        or canonical_decimal(quantity) != outcome["cumulative_filled_quantity"]
    ):
        raise PortfolioManagerStoreCorruption(
            "stored reconciliation outcome is malformed"
        )
    facts = tuple(
        fact for fact in book._by_fact.values() if fact.intent_id == intent_id
    )
    expected_ids = {item.fact_id for item in facts}
    if not set(parsed_ids) <= expected_ids:
        raise PortfolioManagerStoreCorruption(
            "stored reconciliation facts do not match their outcome"
        )
    leg_fills: dict[tuple[Symbol, PreviewSide], Decimal] = {}
    for fact in facts:
        if fact.certainty is FactCertainty.UNKNOWN:
            continue
        key = (fact.symbol, fact.side)
        leg_fills[key] = max(leg_fills.get(key, Decimal("0")), fact.filled_quantity)
    expected_quantity = decimal_sum(list(leg_fills.values()))
    if proposal_digest == bound_digest:
        if set(parsed_ids) != expected_ids or quantity != expected_quantity:
            raise PortfolioManagerStoreCorruption(
                "stored reconciliation outcome is inconsistent"
            )
    elif quantity > expected_quantity:
        raise PortfolioManagerStoreCorruption(
            "stored reconciliation outcome is inconsistent"
        )
    recovery_required = outcome["recovery_required"]
    if (
        status in {ReconciliationStatus.UNKNOWN, ReconciliationStatus.REPLAY_REJECTED}
    ) != recovery_required:
        raise PortfolioManagerStoreCorruption(
            "stored reconciliation recovery state is inconsistent"
        )
    return status


def _remember_restored(
    book: FakeReconciliationBook, fact: BrokerOrderFact, *, recovery: bool
) -> None:
    key = (fact.intent_id, fact.symbol, fact.side)
    prior_id = book._by_fact.get(fact.fact_id)
    provider_owner = book._by_provider_id.get(fact.provider_order_id)
    provider_for_leg = book._provider_by_leg.get(key)
    existing = book._facts.get(key, ())
    latest = existing[-1] if existing else None
    if (
        prior_id is not None
        or (provider_owner is not None and provider_owner != key)
        or (provider_for_leg is not None and provider_for_leg != fact.provider_order_id)
    ):
        raise PortfolioManagerStoreCorruption(
            "stored provider identity is inconsistent"
        )
    if latest is not None:
        if fact.observed_at < latest.observed_at or _equal_time_conflict(book, fact):
            raise PortfolioManagerStoreCorruption(
                "stored observation order is inconsistent"
            )
        if latest.terminal:
            raise PortfolioManagerStoreCorruption("stored terminal state regressed")
        if latest.certainty is FactCertainty.UNKNOWN and not recovery:
            raise PortfolioManagerStoreCorruption(
                "stored recovery transition is missing"
            )
        known_floor = max(
            (
                item.filled_quantity
                for item in existing
                if item.certainty is not FactCertainty.UNKNOWN
            ),
            default=Decimal("0"),
        )
        if (
            fact.certainty is not FactCertainty.UNKNOWN
            and fact.filled_quantity < known_floor
        ):
            raise PortfolioManagerStoreCorruption("stored cumulative fill regressed")
    book._remember(fact)


def _equal_time_conflict(book: FakeReconciliationBook, fact: BrokerOrderFact) -> bool:
    key = (fact.intent_id, fact.symbol, fact.side)
    existing = book._facts.get(key, ())
    if not existing or fact.observed_at != existing[-1].observed_at:
        return False
    return not _same_observation(existing[-1], fact)


def _same_observation(first: BrokerOrderFact, second: BrokerOrderFact) -> bool:
    return (
        first.provider_order_id == second.provider_order_id
        and first.intent_id == second.intent_id
        and first.account_fingerprint == second.account_fingerprint
        and first.symbol == second.symbol
        and first.side is second.side
        and first.requested_quantity == second.requested_quantity
        and first.filled_quantity == second.filled_quantity
        and first.certainty is second.certainty
        and first.observed_at == second.observed_at
        and first.terminal == second.terminal
    )


def _leg_scope(fact: BrokerOrderFact) -> str:
    return f"leg:{fact.symbol}:{fact.side.value}"


def _hold(
    changes: dict[tuple[UUID, str], tuple[str, datetime]],
    active: dict[tuple[UUID, str], tuple[str, datetime]],
    intent_id: UUID,
    scope: str,
    reason: str | None,
    held_at: datetime,
) -> None:
    safe_reason = reason or "RECONCILIATION_UNCERTAIN"
    current = active.get((intent_id, scope))
    if current is not None and current[1] >= held_at:
        return
    active[(intent_id, scope)] = (safe_reason, held_at)
    changes[(intent_id, scope)] = (safe_reason, held_at)


__all__ = ["DurableFakeReconciliationBook", "SyntheticReconciliationRequest"]
