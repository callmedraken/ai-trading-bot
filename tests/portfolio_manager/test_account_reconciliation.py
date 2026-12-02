from __future__ import annotations

import hashlib
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from threading import Barrier
from uuid import UUID

import pytest

from trading_bot.domain import Symbol
from trading_bot.portfolio import AllocationSource, TargetAllocation, TargetPortfolio
from trading_bot.portfolio_manager import store as store_module
from trading_bot.portfolio_manager.account_reconciliation import (
    DurableFakeReconciliationBook,
)
from trading_bot.portfolio_manager.application import build_synthetic_service
from trading_bot.portfolio_manager.brokerage import (
    BrokerageBindingError,
    BrokerOrderFact,
    FactCertainty,
    ReconciliationStatus,
    adopt_observation,
    propose_target,
)
from trading_bot.portfolio_manager.campaign_simulation import (
    CampaignObservationSource,
    CampaignPipeline,
)
from trading_bot.portfolio_manager.models import AccountBinding
from trading_bot.portfolio_manager.store import (
    PortfolioManagerStore,
    PortfolioManagerStoreCorruption,
    PortfolioManagerStoreError,
)

from .conftest import ACCOUNT_FP, NOW, make_observation, make_position


def _proposal(*, multi_leg: bool = False, account: str = ACCOUNT_FP):
    positions = (
        (
            make_position("SPY", "10", price="100"),
            make_position("IWM", "10", price="20"),
        )
        if multi_leg
        else (make_position("SPY", "10", price="100"),)
    )
    observation = make_observation(
        positions,
        cash="500",
        account_fingerprint=account,
        observed_account_fingerprint=account,
    )
    adoption = adopt_observation(
        observation,
        AccountBinding(account),
        as_of=NOW,
    )
    if multi_leg:
        target = TargetPortfolio(
            target_id=UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"),
            as_of=NOW,
            allocations=(
                TargetAllocation(Symbol("SPY"), Decimal("0.4")),
                TargetAllocation(Symbol("IWM"), Decimal("0.3")),
            ),
            cash_weight=Decimal("0.3"),
            source=AllocationSource.MANUAL,
        )
    else:
        target = TargetPortfolio(
            target_id=UUID("11111111-1111-4111-8111-111111111111"),
            as_of=NOW,
            allocations=(TargetAllocation(Symbol("SPY"), Decimal("0.5")),),
            cash_weight=Decimal("0.5"),
            source=AllocationSource.MANUAL,
        )
    return propose_target(adoption, target)


def _fact(
    proposal,
    trade,
    number: int,
    *,
    provider_order_id: str = "fake-order-1",
    observed_at=NOW,
    filled_quantity: Decimal | str = "1",
    certainty: FactCertainty = FactCertainty.PARTIAL,
    terminal: bool = False,
) -> BrokerOrderFact:
    return BrokerOrderFact(
        fact_id=UUID(f"{number:08x}-1111-4111-8111-{number:012x}"),
        provider_order_id=provider_order_id,
        intent_id=proposal.intent_id,
        account_fingerprint=proposal.account_fingerprint,
        symbol=trade.symbol,
        side=trade.side,
        requested_quantity=trade.quantity,
        filled_quantity=Decimal(filled_quantity),
        certainty=certainty,
        observed_at=observed_at,
        terminal=terminal,
    )


def _event_count(store: PortfolioManagerStore) -> int:
    with sqlite3.connect(store.path) as connection:
        return connection.execute(
            "SELECT count(*) FROM reconciliation_events"
        ).fetchone()[0]


def test_durable_fact_replay_survives_restart_without_stale_duplicate_mutation(
    tmp_path,
):
    proposal = _proposal()
    trade = proposal.trades[0]
    fact = _fact(proposal, trade, 1)
    store = PortfolioManagerStore(tmp_path, ACCOUNT_FP)

    first = DurableFakeReconciliationBook(store).apply(proposal, fact, as_of=NOW)
    assert first.status is ReconciliationStatus.PARTIAL
    events_before = _event_count(store)

    replay = DurableFakeReconciliationBook(store).apply(
        proposal,
        fact,
        as_of=NOW + timedelta(minutes=10),
    )
    assert replay.status is ReconciliationStatus.REPLAY
    assert not replay.recovery_required
    assert replay.cumulative_filled_quantity == Decimal("1")
    assert _event_count(store) == events_before


def test_stale_fact_hold_persists_until_explicit_newer_recovery(tmp_path):
    proposal = _proposal()
    trade = proposal.trades[0]
    store = PortfolioManagerStore(tmp_path, ACCOUNT_FP)
    stale = _fact(
        proposal,
        trade,
        2,
        observed_at=NOW - timedelta(minutes=6),
        filled_quantity="1",
    )
    stale_result = DurableFakeReconciliationBook(store).apply(
        proposal, stale, as_of=NOW
    )
    assert stale_result.status is ReconciliationStatus.UNKNOWN
    assert stale_result.recovery_required
    assert stale_result.reason == "STALE_RECONCILIATION_FACT"

    unqualified = _fact(
        proposal,
        trade,
        3,
        observed_at=NOW + timedelta(seconds=1),
        filled_quantity="1.5",
    )
    blocked = DurableFakeReconciliationBook(store).apply(
        proposal,
        unqualified,
        as_of=NOW + timedelta(seconds=1),
    )
    assert blocked.status is ReconciliationStatus.UNKNOWN
    assert blocked.recovery_required
    assert blocked.reason == "PERSISTENT_RECOVERY_REQUIRED"

    confirmed = _fact(
        proposal,
        trade,
        4,
        observed_at=NOW + timedelta(seconds=2),
        filled_quantity=trade.quantity,
        certainty=FactCertainty.CONFIRMED,
        terminal=True,
    )
    recovered = DurableFakeReconciliationBook(store).apply(
        proposal,
        confirmed,
        as_of=NOW + timedelta(seconds=2),
        recovery=True,
    )
    assert recovered.status is ReconciliationStatus.CONFIRMED
    assert not recovered.recovery_required

    after_restart = DurableFakeReconciliationBook(store).apply(
        proposal,
        confirmed,
        as_of=NOW + timedelta(seconds=3),
    )
    assert after_restart.status is ReconciliationStatus.REPLAY
    assert not after_restart.recovery_required


def test_unknown_recovery_observation_does_not_clear_the_persistent_hold(tmp_path):
    proposal = _proposal()
    trade = proposal.trades[0]
    store = PortfolioManagerStore(tmp_path, ACCOUNT_FP)
    unknown = _fact(
        proposal,
        trade,
        5,
        certainty=FactCertainty.UNKNOWN,
        filled_quantity="1",
    )
    first = DurableFakeReconciliationBook(store).apply(proposal, unknown, as_of=NOW)
    assert first.status is ReconciliationStatus.UNKNOWN
    assert first.recovery_required

    unknown_recovery = _fact(
        proposal,
        trade,
        6,
        observed_at=NOW + timedelta(seconds=1),
        certainty=FactCertainty.UNKNOWN,
        filled_quantity="1",
    )
    second = DurableFakeReconciliationBook(store).apply(
        proposal,
        unknown_recovery,
        as_of=NOW + timedelta(seconds=1),
        recovery=True,
    )
    assert second.status is ReconciliationStatus.UNKNOWN
    assert second.recovery_required

    after_restart = DurableFakeReconciliationBook(store).apply(
        proposal,
        _fact(
            proposal,
            trade,
            7,
            observed_at=NOW + timedelta(seconds=2),
            certainty=FactCertainty.CONFIRMED,
            filled_quantity=trade.quantity,
            terminal=True,
        ),
        as_of=NOW + timedelta(seconds=2),
    )
    assert after_restart.status is ReconciliationStatus.UNKNOWN
    assert after_restart.recovery_required


def test_nonterminal_known_recovery_clears_generic_unknown_hold(tmp_path):
    proposal = _proposal()
    trade = proposal.trades[0]
    store = PortfolioManagerStore(tmp_path, ACCOUNT_FP)
    book = DurableFakeReconciliationBook(store)
    first = _fact(
        proposal,
        trade,
        41,
        certainty=FactCertainty.UNKNOWN,
        filled_quantity="0",
    )
    assert book.apply(proposal, first, as_of=NOW).recovery_required

    partial = _fact(
        proposal,
        trade,
        42,
        observed_at=NOW + timedelta(seconds=1),
        filled_quantity=trade.quantity / Decimal("2"),
        certainty=FactCertainty.PARTIAL,
        terminal=False,
    )
    recovered_partial = book.apply(
        proposal,
        partial,
        as_of=NOW + timedelta(seconds=1),
        recovery=True,
    )
    assert recovered_partial.status is ReconciliationStatus.PARTIAL
    assert not recovered_partial.recovery_required

    terminal = _fact(
        proposal,
        trade,
        43,
        observed_at=NOW + timedelta(seconds=2),
        filled_quantity=trade.quantity,
        certainty=FactCertainty.CONFIRMED,
        terminal=True,
    )
    recovered = book.apply(
        proposal,
        terminal,
        as_of=NOW + timedelta(seconds=2),
        recovery=True,
    )
    assert recovered.status is ReconciliationStatus.CONFIRMED
    assert not recovered.recovery_required


def test_equal_time_conflict_remains_unknown_while_another_leg_updates(tmp_path):
    proposal = _proposal(multi_leg=True)
    assert len(proposal.trades) == 2
    first_trade, second_trade = proposal.trades
    store = PortfolioManagerStore(tmp_path, ACCOUNT_FP)
    book = DurableFakeReconciliationBook(store)

    partial = _fact(proposal, first_trade, 8, filled_quantity="1")
    assert (
        book.apply(proposal, partial, as_of=NOW).status is ReconciliationStatus.PARTIAL
    )

    conflicting = _fact(
        proposal,
        first_trade,
        9,
        observed_at=NOW,
        filled_quantity="2",
    )
    conflict = book.apply(proposal, conflicting, as_of=NOW)
    assert conflict.status is ReconciliationStatus.REPLAY_REJECTED
    assert conflict.recovery_required
    assert conflict.reason == "EQUAL_TIME_OBSERVATION_CONFLICT"

    other_leg = _fact(
        proposal,
        second_trade,
        10,
        provider_order_id="fake-order-2",
        observed_at=NOW + timedelta(seconds=1),
        filled_quantity=second_trade.quantity,
        certainty=FactCertainty.CONFIRMED,
        terminal=True,
    )
    while_held = book.apply(
        proposal,
        other_leg,
        as_of=NOW + timedelta(seconds=1),
    )
    assert while_held.status is ReconciliationStatus.UNKNOWN
    assert while_held.recovery_required

    recovered_first = _fact(
        proposal,
        first_trade,
        11,
        observed_at=NOW + timedelta(seconds=2),
        filled_quantity=first_trade.quantity,
        certainty=FactCertainty.CONFIRMED,
        terminal=True,
    )
    recovered = DurableFakeReconciliationBook(store).apply(
        proposal,
        recovered_first,
        as_of=NOW + timedelta(seconds=2),
        recovery=True,
    )
    assert recovered.status is ReconciliationStatus.CONFIRMED
    assert not recovered.recovery_required


def test_terminal_economics_conflict_keeps_leg_quarantined_after_recovery(tmp_path):
    proposal = _proposal()
    trade = proposal.trades[0]
    store = PortfolioManagerStore(tmp_path, ACCOUNT_FP)
    book = DurableFakeReconciliationBook(store)
    terminal = _fact(
        proposal,
        trade,
        31,
        filled_quantity=trade.quantity,
        certainty=FactCertainty.CONFIRMED,
        terminal=True,
    )
    assert book.apply(proposal, terminal, as_of=NOW).status is (
        ReconciliationStatus.CONFIRMED
    )

    conflict = _fact(
        proposal,
        trade,
        32,
        observed_at=NOW + timedelta(seconds=1),
        filled_quantity=trade.quantity / Decimal("2"),
        certainty=FactCertainty.CONFIRMED,
        terminal=True,
    )
    rejected = DurableFakeReconciliationBook(store).apply(
        proposal,
        conflict,
        as_of=NOW + timedelta(seconds=1),
    )
    assert rejected.status is ReconciliationStatus.REPLAY_REJECTED
    assert rejected.reason == "TERMINAL_ECONOMICS_CONFLICT"
    assert rejected.recovery_required

    newer_known = _fact(
        proposal,
        trade,
        33,
        observed_at=NOW + timedelta(seconds=2),
        filled_quantity=trade.quantity,
        certainty=FactCertainty.CONFIRMED,
        terminal=True,
    )
    still_held = DurableFakeReconciliationBook(store).apply(
        proposal,
        newer_known,
        as_of=NOW + timedelta(seconds=2),
        recovery=True,
    )
    assert still_held.status is ReconciliationStatus.UNKNOWN
    assert still_held.recovery_required
    assert still_held.reason == "PERSISTENT_RECOVERY_REQUIRED"
    event_count = _event_count(store)

    after_restart = DurableFakeReconciliationBook(store).apply(
        proposal,
        newer_known,
        as_of=NOW + timedelta(seconds=3),
        recovery=True,
    )
    assert after_restart.status is ReconciliationStatus.UNKNOWN
    assert after_restart.recovery_required
    assert _event_count(store) == event_count


def test_fact_identity_is_global_across_intents_and_survives_restart(tmp_path):
    first_proposal = _proposal()
    second_proposal = _proposal(multi_leg=True)
    first_fact = _fact(first_proposal, first_proposal.trades[0], 12)
    store = PortfolioManagerStore(tmp_path, ACCOUNT_FP)
    assert (
        DurableFakeReconciliationBook(store)
        .apply(first_proposal, first_fact, as_of=NOW)
        .status
        is ReconciliationStatus.PARTIAL
    )

    conflicting = _fact(
        second_proposal,
        second_proposal.trades[0],
        12,
        provider_order_id="other-order",
        observed_at=NOW + timedelta(seconds=1),
        filled_quantity="2",
    )
    rejected = DurableFakeReconciliationBook(store).apply(
        second_proposal,
        conflicting,
        as_of=NOW + timedelta(seconds=1),
    )
    assert rejected.status is ReconciliationStatus.REPLAY_REJECTED
    assert rejected.reason == "FACT_ID_REUSED_WITH_DIFFERENT_CONTENT"
    assert rejected.recovery_required

    after_restart = DurableFakeReconciliationBook(store).apply(
        first_proposal,
        _fact(
            first_proposal,
            first_proposal.trades[0],
            13,
            observed_at=NOW + timedelta(seconds=2),
            filled_quantity=first_proposal.trades[0].quantity,
            certainty=FactCertainty.CONFIRMED,
            terminal=True,
        ),
        as_of=NOW + timedelta(seconds=2),
    )
    assert after_restart.status is ReconciliationStatus.UNKNOWN
    assert after_restart.recovery_required


def test_concurrent_process_instances_accept_one_identical_fact(tmp_path):
    proposal = _proposal()
    fact = _fact(proposal, proposal.trades[0], 14)
    stores = (
        PortfolioManagerStore(tmp_path, ACCOUNT_FP),
        PortfolioManagerStore(tmp_path, ACCOUNT_FP),
    )
    barrier = Barrier(2)

    def apply(store):
        barrier.wait(timeout=5)
        return DurableFakeReconciliationBook(store).apply(proposal, fact, as_of=NOW)

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = tuple(executor.map(apply, stores))

    assert {result.status for result in results} == {
        ReconciliationStatus.PARTIAL,
        ReconciliationStatus.REPLAY,
    }
    assert _event_count(stores[0]) == 1


def test_reconciliation_event_limit_fails_without_overflow_or_rewrite(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(store_module, "_MAX_RECONCILIATION_EVENTS", 1)
    proposal = _proposal()
    trade = proposal.trades[0]
    store = PortfolioManagerStore(tmp_path, ACCOUNT_FP)
    book = DurableFakeReconciliationBook(store)
    first = _fact(proposal, trade, 16, filled_quantity="1")
    assert book.apply(proposal, first, as_of=NOW).status is ReconciliationStatus.PARTIAL
    assert (
        book.apply(proposal, first, as_of=NOW + timedelta(minutes=10)).status
        is ReconciliationStatus.REPLAY
    )

    next_fact = _fact(
        proposal,
        trade,
        17,
        observed_at=NOW + timedelta(seconds=1),
        filled_quantity="1.5",
    )
    with pytest.raises(PortfolioManagerStoreError):
        book.apply(proposal, next_fact, as_of=NOW + timedelta(seconds=1))
    assert _event_count(store) == 1
    restored = DurableFakeReconciliationBook(store).apply(
        proposal, first, as_of=NOW + timedelta(minutes=10)
    )
    assert restored.status is ReconciliationStatus.REPLAY


@pytest.mark.parametrize(
    ("target", "key", "value"),
    [
        ("outcome", "fact_ids", []),
        ("fact", "filled_quantity", "invalid-decimal"),
        ("outcome", "cumulative_filled_quantity", "invalid-decimal"),
    ],
)
def test_restore_rejects_checksum_valid_event_corruption(tmp_path, target, key, value):
    proposal = _proposal()
    fact = _fact(proposal, proposal.trades[0], 18)
    store = PortfolioManagerStore(tmp_path, ACCOUNT_FP)
    DurableFakeReconciliationBook(store).apply(proposal, fact, as_of=NOW)

    with sqlite3.connect(store.path) as connection:
        sequence, payload_text = connection.execute(
            "SELECT sequence, payload_json FROM reconciliation_events"
        ).fetchone()
        payload = json.loads(payload_text)
        payload[target][key] = value
        inconsistent = json.dumps(
            payload,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        )
        digest = hashlib.sha256(inconsistent.encode("ascii")).hexdigest()
        connection.execute(
            "UPDATE reconciliation_events SET event_digest = ?, payload_json = ? "
            "WHERE sequence = ?",
            (digest, inconsistent, sequence),
        )

    with pytest.raises(PortfolioManagerStoreCorruption):
        DurableFakeReconciliationBook(store).apply(
            proposal, fact, as_of=NOW + timedelta(seconds=1)
        )


def test_wrong_account_fails_before_creating_durable_state(tmp_path):
    proposal = _proposal(account="b" * 64)
    store = PortfolioManagerStore(tmp_path, ACCOUNT_FP)
    fact = _fact(proposal, proposal.trades[0], 15)

    with pytest.raises(BrokerageBindingError):
        DurableFakeReconciliationBook(store).apply(proposal, fact, as_of=NOW)
    assert not store.path.exists()


def test_campaign_and_desktop_share_the_existing_account_store(tmp_path):
    observation = CampaignObservationSource(clock=lambda: NOW).observe()
    binding = AccountBinding(observation.account_fingerprint)
    store = PortfolioManagerStore(tmp_path, binding.fingerprint)
    pipeline = CampaignPipeline(
        account_binding=binding,
        reconciliation_store=store,
    )

    first_evaluation = pipeline(observation, decision_at=NOW)
    first_run = pipeline.last_run
    assert first_run is not None
    assert first_run.reconciliation is not None
    assert first_run.reconciliation.status is ReconciliationStatus.CONFIRMED
    assert first_run.replay_reconciliation is not None
    assert first_run.replay_reconciliation.status is ReconciliationStatus.REPLAY
    assert "brokerage" in first_evaluation.audit_payload
    first_request = first_evaluation.reconciliation_request
    assert first_request is not None
    assert all(
        fact.observed_at == observation.observed_at for fact in first_request.facts
    )
    assert not store.path.exists()

    later_evaluation = pipeline(observation, decision_at=NOW + timedelta(minutes=1))
    later_request = later_evaluation.reconciliation_request
    assert later_request is not None
    assert all(
        fact.observed_at == observation.observed_at for fact in later_request.facts
    )
    assert not store.path.exists()

    same_bound_request_later = replace(first_request, as_of=later_request.as_of)
    results, replays = DurableFakeReconciliationBook(store).apply_many(
        same_bound_request_later.proposal,
        same_bound_request_later.facts,
        as_of=same_bound_request_later.as_of,
        maximum_age=same_bound_request_later.maximum_age,
    )
    assert results[-1].status is ReconciliationStatus.CONFIRMED
    assert replays[-1].status is ReconciliationStatus.REPLAY
    events_before_replay = _event_count(store)
    stored_events = store.with_reconciliation_transaction(
        lambda events, _append: [event for _, event in events]
    )
    assert all(
        event["fact"]["observed_at"] == observation.observed_at.isoformat()
        for event in stored_events
    )
    repeated = DurableFakeReconciliationBook(store).apply_many(
        first_request.proposal,
        first_request.facts,
        as_of=NOW + timedelta(minutes=10),
        maximum_age=first_request.maximum_age,
    )
    assert repeated[1][-1].status is ReconciliationStatus.REPLAY
    assert _event_count(store) == events_before_replay

    service = build_synthetic_service(state_root=tmp_path)
    assert service._store is service._pipeline.reconciliation_store
    assert service.state_path == store.path
