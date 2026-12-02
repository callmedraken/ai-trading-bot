"""Explicit, synthetic-only PM composition and fake execution lifecycle."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from threading import Lock
from uuid import NAMESPACE_URL, UUID, uuid5
from zoneinfo import ZoneInfo

from trading_bot.domain import Bar, Symbol
from trading_bot.experiments.filtered_trend_data import UNIVERSE
from trading_bot.portfolio_manager.application_service import (
    PipelineEvaluation,
    PortfolioManagerApplicationService,
)
from trading_bot.portfolio_manager.arch149_market_inputs import (
    MarketInputBinding,
    MarketInputPanel,
    MarketInputSeries,
    bind_synthetic_session_shape,
)
from trading_bot.portfolio_manager.brokerage import (
    BrokeragePolicy,
    adopt_observation,
    approve_preview,
    bind_order_plan,
)
from trading_bot.portfolio_manager.decision_composition import (
    DecisionCompositionPipeline,
    InjectedDirective,
    InjectedDirectiveAction,
)
from trading_bot.portfolio_manager.execution_simulation import (
    SimulatedDisposition,
    SimulatedExecutionRequest,
    SimulatedOrderInstruction,
    SimulatedOrderResponse,
    SimulationMode,
    SimulationRecoveryFact,
    SimulationRecoveryState,
    SimulationStatusProjection,
    SimulationStopGate,
    load_simulation_status,
    recover_simulated_intent,
    simulate_leg,
)
from trading_bot.portfolio_manager.historical_research import HistoricalPriceBasis
from trading_bot.portfolio_manager.models import (
    AccountBinding,
    ObservationCoverage,
    ObservationProvenance,
    OrderCoverage,
    PortfolioObservation,
    PositionObservation,
    canonical_decimal,
)
from trading_bot.portfolio_manager.risk import RiskPolicy
from trading_bot.portfolio_manager.state_maintenance import (
    PM1_BACKUP_ROOT,
    PM1_STATE_ROOT,
    SIMULATION_BACKUP_ROOT,
    SIMULATION_STATE_ROOT,
)
from trading_bot.portfolio_manager.store import PortfolioManagerStore
from trading_bot.portfolio_manager.synthetic_demo import synthetic_account_binding

_NEW_YORK = ZoneInfo("America/New_York")
_SESSION = date(2025, 1, 2)
_SESSION_OPEN = datetime.combine(_SESSION, time.min, tzinfo=_NEW_YORK).astimezone(UTC)
_SESSION_CLOSE = datetime.combine(_SESSION, time(16, 0), tzinfo=_NEW_YORK).astimezone(
    UTC
)
_FAKE_RESPONSE_AT = _SESSION_CLOSE + timedelta(seconds=1)
_LATE_FACT_AT = _SESSION_CLOSE + timedelta(seconds=2)
_DIRECTIVE_SYMBOL = Symbol("GLD")
_HELD_SYMBOL = Symbol("SPY")


def synthetic_market_binding() -> MarketInputBinding:
    """Build one fixed A149-shaped market input using only in-memory fake bars."""
    signal_series: list[MarketInputSeries] = []
    execution_series: list[MarketInputSeries] = []
    for index, value in enumerate(UNIVERSE):
        symbol = Symbol(value)
        price = Decimal(100 + index)
        bar = Bar(
            symbol,
            _SESSION_OPEN,
            price,
            price + Decimal(1),
            price - Decimal(1),
            price,
            1000 + index,
        )
        signal_series.append(MarketInputSeries(symbol, (bar,)))
        execution_series.append(MarketInputSeries(symbol, (bar,)))
    return bind_synthetic_session_shape(
        MarketInputPanel(
            HistoricalPriceBasis.SIGNAL_ADJUSTED_ALL, tuple(signal_series)
        ),
        MarketInputPanel(HistoricalPriceBasis.EXECUTION_RAW, tuple(execution_series)),
    )


class SyntheticCompositionObservationSource:
    """One complete fixed-session synthetic account observation."""

    def __init__(
        self,
        account_binding: AccountBinding,
        market_binding: MarketInputBinding,
    ) -> None:
        if account_binding != synthetic_account_binding():
            raise ValueError("synthetic composition requires the fixed fake account")
        if not isinstance(market_binding, MarketInputBinding):
            raise TypeError("market_binding must be MarketInputBinding")
        self._account = account_binding
        self._prices = {
            str(series.symbol): series.bars[0].close
            for series in market_binding.execution_panel.series
        }

    def observe(self) -> PortfolioObservation:
        held_price = self._prices[str(_HELD_SYMBOL)]
        held_value = held_price
        cash = Decimal("10000")
        position = PositionObservation(
            symbol=_HELD_SYMBOL,
            quantity=Decimal("1"),
            available_to_sell=Decimal("1"),
            average_cost=held_price,
            current_price=held_price,
            price_observed_at=_SESSION_CLOSE,
            supported=True,
        )
        return PortfolioObservation(
            observed_at=_SESSION_CLOSE,
            account_fingerprint=self._account.fingerprint,
            observed_account_fingerprint=self._account.fingerprint,
            broker_reported_equity=cash + held_value,
            broker_reported_position_value=held_value,
            cash=cash,
            buying_power=cash,
            unleveraged_buying_power=cash,
            positions=(position,),
            orders=(),
            coverage=ObservationCoverage(
                account_bound=True,
                portfolio_complete=True,
                positions_complete=True,
                quotes_complete=True,
                pagination_complete=True,
                order_scope=OrderCoverage.SYNTHETIC_COMPLETE,
            ),
            provenance=ObservationProvenance.SYNTHETIC,
        )


class SyntheticPilotPipeline:
    """Compose a fixed synthetic decision, risk preview, fake, and late fact."""

    def __init__(
        self,
        store: PortfolioManagerStore,
        *,
        market_binding: MarketInputBinding | None = None,
    ) -> None:
        if not isinstance(store, PortfolioManagerStore):
            raise TypeError("store must be PortfolioManagerStore")
        self._account = synthetic_account_binding()
        if store.account_fingerprint != self._account.fingerprint:
            raise ValueError("synthetic composition store account mismatch")
        self._store = store
        self._market_binding = market_binding or synthetic_market_binding()
        self._composition = DecisionCompositionPipeline(
            self._market_binding,
            (
                InjectedDirective(
                    _DIRECTIVE_SYMBOL,
                    InjectedDirectiveAction.BUY,
                    "Explicit synthetic composition fixture; not a strategy result.",
                    Decimal("4"),
                ),
            ),
        )
        self._risk_policy = RiskPolicy()
        self._gate_lock = Lock()
        self._stop_gate = SimulationStopGate()
        self._fake_call_count = 0

    @property
    def fake_call_count(self) -> int:
        """Local fake callback count, exposed for focused lifecycle acceptance."""
        with self._gate_lock:
            return self._fake_call_count

    def on_start(self) -> None:
        """Reset the no-new-fake gate for this one service run."""
        with self._gate_lock:
            self._stop_gate = SimulationStopGate()

    def on_stop(self) -> None:
        """Close fake admission before the service publishes its Stop event."""
        with self._gate_lock:
            self._stop_gate.stop()

    def __call__(
        self, observation: PortfolioObservation, *, decision_at: datetime
    ) -> PipelineEvaluation:
        composed = self._composition.compose(observation, decision_at=decision_at)
        if not composed.order_plan.legs:
            return composed.pipeline_evaluation
        adoption = adopt_observation(
            observation,
            self._account,
            as_of=decision_at,
            policy=BrokeragePolicy(
                maximum_observation_age=self._risk_policy.maximum_observation_age
            ),
        )
        proposal = bind_order_plan(
            adoption,
            composed.decision_batch,
            composed.order_plan,
            as_of=decision_at,
            maximum_observation_age=self._risk_policy.maximum_observation_age,
        )
        approval = approve_preview(
            proposal,
            intent_id=proposal.intent_id,
            approved_at=decision_at,
        )
        leg = composed.order_plan.legs[0]
        request = SimulatedExecutionRequest(
            mode=SimulationMode.SIMULATION_DISARMED,
            account_binding=self._account,
            observation=observation,
            research=composed.research,
            decision_batch=composed.decision_batch,
            risk_policy=self._risk_policy,
            plan=composed.order_plan,
            proposal=proposal,
            approval=approval,
            leg_id=leg.leg_id,
            as_of=decision_at,
        )
        existing_schema = _existing_store_schema(self._store)
        if existing_schema == "portfolio-manager-history/v3":
            # A v3 response predates this fixture's attributable response ID.
            # Keep it readable and do not migrate or synthesize a late fact.
            return composed.pipeline_evaluation
        if existing_schema is not None and existing_schema not in {
            "portfolio-manager-history/v1",
            "portfolio-manager-history/v2",
            "portfolio-manager-history/v4",
        }:
            raise RuntimeError("synthetic simulation state schema is unsupported")
        if existing_schema is None and self._store.path.exists():
            raise RuntimeError("synthetic simulation state schema is unavailable")
        with self._gate_lock:
            stop_gate = self._stop_gate
        result = simulate_leg(
            request,
            self._store,
            self._fake_response,
            stop_gate=stop_gate,
        )
        if result.recovery_required:
            self._recover_with_synthetic_late_fact(result.intent_id, result.leg_id)
        return composed.pipeline_evaluation

    def simulation_status(self) -> tuple[SimulationStatusProjection, ...]:
        """Return durable status without creating or migrating a missing store."""
        if not self._store.path.is_file():
            return ()
        return load_simulation_status(self._store)

    def export_simulation_status(self, destination: str | Path) -> Path:
        """Write a sanitized, durable simulation status document."""
        target = Path(destination).expanduser()
        if not target.is_absolute():
            raise ValueError("simulation status export path must be absolute")
        target = target.resolve(strict=False)
        database = self._store.path.resolve(strict=False)
        if database.is_file() and target.exists() and target.samefile(database):
            raise ValueError(
                "simulation status export must not alias the state database"
            )
        restricted_roots = {
            database.parent.parent.parent,
            PM1_STATE_ROOT.parent,
            PM1_BACKUP_ROOT.parent,
            SIMULATION_STATE_ROOT.parent,
            SIMULATION_BACKUP_ROOT.parent,
        }
        if any(
            root.resolve(strict=False) == target
            or root.resolve(strict=False) in target.parents
            for root in restricted_roots
        ):
            raise ValueError(
                "simulation status export must be outside restorable state "
                "and backup areas"
            )
        if not target.parent.is_dir():
            raise ValueError("simulation status export directory must already exist")
        payload = {
            "schema": "pm-simulated-recovery-status/v1",
            "mode": SimulationMode.SIMULATION_DISARMED.value,
            "qualification": "SYNTHETIC_ONLY",
            "records": [_status_record(item) for item in self.simulation_status()],
        }
        with target.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(json.dumps(payload, indent=2, sort_keys=True) + "\n")
        return target

    def _fake_response(
        self, instruction: SimulatedOrderInstruction
    ) -> SimulatedOrderResponse:
        with self._gate_lock:
            self._fake_call_count += 1
        return SimulatedOrderResponse(
            response_id=_identity("initial-unknown", instruction),
            disposition=SimulatedDisposition.UNKNOWN,
            observed_at=_FAKE_RESPONSE_AT,
        )

    def _recover_with_synthetic_late_fact(self, intent_id: UUID, leg_id: UUID) -> None:
        stored = next(
            (
                item
                for item in self._store.load_simulated_intents()
                if item.intent_id == intent_id and item.leg_id == leg_id
            ),
            None,
        )
        projection = next(
            (
                item
                for item in load_simulation_status(self._store)
                if item.intent_id == intent_id and item.leg_id == leg_id
            ),
            None,
        )
        if (
            stored is None
            or projection is None
            or stored.account_fingerprint != self._account.fingerprint
            or stored.status != SimulatedDisposition.UNKNOWN.value
            or not stored.recovery_required
            or stored.account_changed
            or stored.response_at != _FAKE_RESPONSE_AT
            or not projection.recovery_required
            or projection.status.value != SimulatedDisposition.UNKNOWN.value
            or projection.recovery_state is not SimulationRecoveryState.REQUIRED
            or projection.response_at != _FAKE_RESPONSE_AT
            or projection.account_changed_at is not None
            or projection.terminal
            or stored.response_json is None
        ):
            return
        try:
            request_record = json.loads(stored.request_json)
            response_envelope = json.loads(stored.response_json)
            original_response = response_envelope.get("response")
            reconciliation = response_envelope.get("reconciliation")
            if not isinstance(request_record, dict):
                return
            if (
                request_record.get("schema") != "pm-simulated-execution/v1"
                or request_record.get("mode")
                != SimulationMode.SIMULATION_DISARMED.value
                or request_record.get("account_fingerprint")
                != self._account.fingerprint
                or request_record.get("intent_id") != str(intent_id)
                or request_record.get("leg_id") != str(leg_id)
                or request_record.get("strategy_id")
                != "INJECTED_SYNTHETIC_FIXTURE_DIRECTIVES"
                or request_record.get("symbol") != str(_DIRECTIVE_SYMBOL)
                or request_record.get("side") != "BUY"
                or request_record.get("quantity") != canonical_decimal(Decimal("4"))
            ):
                return
            if not isinstance(original_response, dict):
                return
            if set(original_response) != {
                "schema",
                "disposition",
                "response_id",
                "response_at",
                "fact_id",
            }:
                return
            fact_id = UUID(str(original_response["fact_id"]))
            original_response_id = UUID(str(original_response["response_id"]))
            response_at = datetime.fromisoformat(str(original_response["response_at"]))
            if not isinstance(reconciliation, dict):
                return
        except (AttributeError, KeyError, TypeError, ValueError, json.JSONDecodeError):
            return
        expected_response_id = _identity_for_ids("initial-unknown", intent_id, leg_id)
        expected_response_record = {
            "schema": "pm-simulated-response/v1",
            "disposition": SimulatedDisposition.UNKNOWN.value,
            "response_id": str(expected_response_id),
            "response_at": _FAKE_RESPONSE_AT.isoformat(),
            "fact_id": str(fact_id),
        }
        encoded_response = json.dumps(
            original_response,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
            allow_nan=False,
        ).encode("ascii")
        if (
            original_response != expected_response_record
            or original_response_id != expected_response_id
            or response_at != _FAKE_RESPONSE_AT
            or hashlib.sha256(encoded_response).hexdigest() != stored.response_digest
            or set(reconciliation)
            != {
                "status",
                "fact_ids",
                "recovery_required",
                "cumulative_filled_quantity",
            }
            or reconciliation.get("status") != "UNKNOWN"
            or reconciliation.get("recovery_required") is not True
            or reconciliation.get("fact_ids") != [str(fact_id)]
            or reconciliation.get("cumulative_filled_quantity") != "0"
        ):
            return
        original = SimulatedOrderResponse(
            response_id=original_response_id,
            disposition=SimulatedDisposition.UNKNOWN,
            observed_at=response_at,
        )
        if original != SimulatedOrderResponse(
            response_id=expected_response_id,
            disposition=SimulatedDisposition.UNKNOWN,
            observed_at=_FAKE_RESPONSE_AT,
        ):
            return
        response = SimulatedOrderResponse(
            response_id=uuid5(
                NAMESPACE_URL,
                f"pm-synthetic-pilot-late-fill/v1:{intent_id}:{leg_id}",
            ),
            disposition=SimulatedDisposition.FILLED,
            observed_at=_LATE_FACT_AT,
            filled_quantity=projection.requested_quantity,
        )
        recover_simulated_intent(
            self._store,
            SimulationRecoveryFact(
                account_fingerprint=self._account.fingerprint,
                intent_id=intent_id,
                leg_id=leg_id,
                request_digest=projection.request_digest,
                response=response,
                as_of=_LATE_FACT_AT,
            ),
        )


def _existing_store_schema(store: PortfolioManagerStore) -> str | None:
    """Read the current schema label without creating or migrating state."""
    if not store.path.exists():
        return None
    database = store.path.resolve(strict=True)
    connection = sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)
    try:
        row = connection.execute(
            "SELECT value FROM store_metadata WHERE name = 'schema'"
        ).fetchone()
    finally:
        connection.close()
    return None if row is None else str(row[0])


def build_simulated_pilot_service(
    *,
    state_root: str | Path = SIMULATION_STATE_ROOT,
    research_interval: float = 0.0,
) -> PortfolioManagerApplicationService:
    """Build the optional fixed-session synthetic composition app service."""
    binding = synthetic_account_binding()
    store = PortfolioManagerStore(state_root, binding.fingerprint)
    pipeline = SyntheticPilotPipeline(store)
    return PortfolioManagerApplicationService(
        account_binding=binding,
        state_root=state_root,
        observation_source=SyntheticCompositionObservationSource(
            binding, pipeline._market_binding
        ),
        pipeline=pipeline,
        research_interval=research_interval,
        clock=lambda: _SESSION_CLOSE,
        state_store=store,
        simulation_status_reader=pipeline.simulation_status,
        simulation_status_exporter=pipeline.export_simulation_status,
    )


def _identity(kind: str, instruction: SimulatedOrderInstruction) -> UUID:
    return _identity_for_ids(kind, instruction.intent_id, instruction.leg_id)


def _identity_for_ids(kind: str, intent_id: UUID, leg_id: UUID) -> UUID:
    return uuid5(
        NAMESPACE_URL,
        f"pm-synthetic-pilot/v1:{kind}:{intent_id}:{leg_id}",
    )


def _status_record(item: SimulationStatusProjection) -> dict[str, object]:
    return {
        "intent_id": str(item.intent_id),
        "leg_id": str(item.leg_id),
        "request_digest": item.request_digest,
        "plan_id": str(item.plan_id),
        "status": item.status.value,
        "recovery_state": item.recovery_state.value,
        "symbol": str(item.symbol),
        "side": item.side.value,
        "requested_quantity": canonical_decimal(item.requested_quantity),
        "cumulative_filled_quantity": canonical_decimal(
            item.cumulative_filled_quantity
        ),
        "response_at": None
        if item.response_at is None
        else item.response_at.isoformat(),
        "account_changed_at": (
            None
            if item.account_changed_at is None
            else item.account_changed_at.isoformat()
        ),
        "reconciliation_status": (
            None
            if item.reconciliation_status is None
            else item.reconciliation_status.value
        ),
        "recovery_required": item.recovery_required,
        "terminal": item.terminal,
    }


__all__ = [
    "SIMULATION_STATE_ROOT",
    "SyntheticCompositionObservationSource",
    "SyntheticPilotPipeline",
    "build_simulated_pilot_service",
    "synthetic_market_binding",
]
