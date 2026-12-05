"""Explicit, synthetic-only PM composition and fake execution lifecycle."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time as monotonic_time
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from threading import Lock
from uuid import NAMESPACE_URL, UUID, uuid5
from zoneinfo import ZoneInfo

from trading_bot.domain import Bar, Symbol
from trading_bot.domain._validation import normalize_utc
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
    BrokerageBindingError,
    BrokerageDisarmedError,
    BrokeragePolicy,
    BrokerageProposal,
    ManualApproval,
    PortfolioAdoption,
    adopt_observation,
    approve_preview,
    bind_order_plan,
)
from trading_bot.portfolio_manager.decision_composition import (
    DecisionCompositionPipeline,
    DecisionCompositionResult,
    InjectedDirective,
    InjectedDirectiveAction,
)
from trading_bot.portfolio_manager.execution_simulation import (
    SimulatedDisposition,
    SimulatedExecutionRequest,
    SimulatedExecutionResult,
    SimulatedOrderInstruction,
    SimulatedOrderResponse,
    SimulationMode,
    SimulationRecoveryFact,
    SimulationRecoveryState,
    SimulationStatus,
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
    decimal_subtract,
    decimal_sum,
)
from trading_bot.portfolio_manager.operational_composition import OperatingMode
from trading_bot.portfolio_manager.planning import PreviewSide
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
_OPERATIONAL_PREVIEW_TTL_NS = 30_000_000_000


class SyntheticPilotPreviewStatus(StrEnum):
    READY = "READY"
    NO_ORDER = "NO_ORDER"
    BLOCKED = "BLOCKED"
    HELD = "HELD"


@dataclass(frozen=True, slots=True)
class SyntheticPilotPreview:
    """Immutable synthetic proposal; it cannot dispatch without a fresh approval."""

    preview_id: UUID
    request_id: UUID
    status: SyntheticPilotPreviewStatus
    reason_codes: tuple[str, ...]
    snapshot_id: UUID
    preview_digest: str
    decision_at: datetime
    composition: DecisionCompositionResult
    observation: PortfolioObservation
    adoption: PortfolioAdoption
    proposal: BrokerageProposal
    leg_id: UUID | None
    _issued_monotonic_ns: int

    def __post_init__(self) -> None:
        for name in ("preview_id", "request_id", "snapshot_id"):
            if not isinstance(getattr(self, name), UUID):
                raise TypeError(f"{name} must be a UUID")
        if not isinstance(self.status, SyntheticPilotPreviewStatus):
            raise TypeError("status must be SyntheticPilotPreviewStatus")
        if (
            not isinstance(self.preview_digest, str)
            or len(self.preview_digest) != 32
            or any(char not in "0123456789abcdef" for char in self.preview_digest)
        ):
            raise ValueError("preview_digest must be the proposal digest")
        if not isinstance(self.decision_at, datetime):
            raise TypeError("decision_at must be a datetime")
        if not isinstance(self.observation, PortfolioObservation):
            raise TypeError("observation must be PortfolioObservation")
        if not isinstance(self.composition, DecisionCompositionResult):
            raise TypeError("composition must be DecisionCompositionResult")
        if not isinstance(self.adoption, PortfolioAdoption):
            raise TypeError("adoption must be PortfolioAdoption")
        if not isinstance(self.proposal, BrokerageProposal):
            raise TypeError("proposal must be BrokerageProposal")
        if self.leg_id is not None and not isinstance(self.leg_id, UUID):
            raise TypeError("leg_id must be a UUID or None")
        if type(self._issued_monotonic_ns) is not int or self._issued_monotonic_ns < 0:
            raise ValueError("preview monotonic issue time rejected")
        reasons = tuple(self.reason_codes)
        if any(not isinstance(item, str) or not item.strip() for item in reasons):
            raise ValueError("reason_codes must contain nonblank strings")
        object.__setattr__(self, "reason_codes", reasons)


@dataclass(frozen=True, slots=True)
class SyntheticPilotAuthorization:
    """Process-fresh approval bound to one exact synthetic preview digest."""

    authorization_id: UUID
    preview_id: UUID
    request_id: UUID
    preview_digest: str
    approved_at: datetime
    approval: ManualApproval
    _issued_monotonic_ns: int

    def __post_init__(self) -> None:
        for name in ("authorization_id", "preview_id", "request_id"):
            if not isinstance(getattr(self, name), UUID):
                raise TypeError(f"{name} must be a UUID")
        if not isinstance(self.approval, ManualApproval):
            raise TypeError("approval must be ManualApproval")
        if (
            self.authorization_id != self.approval.approval_id
            or self.request_id != self.approval.intent_id
            or self.preview_id != self.approval.proposal_id
            or self.preview_digest != self.approval.preview_digest
            or self.approved_at != self.approval.approved_at
        ):
            raise ValueError("authorization is not bound to its exact approval")
        if type(self._issued_monotonic_ns) is not int or self._issued_monotonic_ns < 0:
            raise ValueError("authorization monotonic issue time rejected")


@dataclass(frozen=True, slots=True)
class SyntheticPilotDispatchResult:
    """One disarmed fake dispatch result or a typed held outcome."""

    preview_id: UUID
    request_id: UUID
    status: SimulationStatus | None
    reason: str | None
    result: SimulatedExecutionResult | None

    def __post_init__(self) -> None:
        if not isinstance(self.preview_id, UUID) or not isinstance(
            self.request_id, UUID
        ):
            raise TypeError("preview and request IDs must be UUID values")
        if self.status is not None and not isinstance(self.status, SimulationStatus):
            raise TypeError("status must be SimulationStatus or None")
        if self.result is not None and not isinstance(
            self.result, SimulatedExecutionResult
        ):
            raise TypeError("result must be SimulatedExecutionResult or None")
        if self.reason is not None and (
            not isinstance(self.reason, str) or not self.reason.strip()
        ):
            raise ValueError("reason must be nonblank or None")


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


class OperationalSyntheticObservationSource:
    """Private synthetic account state for the explicit A149 operating profile."""

    def __init__(self, fixture: object, account_binding: AccountBinding) -> None:
        from trading_bot.portfolio_manager.pm_operational_strategy import (
            SyntheticA149OperationalFixture,
        )

        if type(fixture) is not SyntheticA149OperationalFixture:
            raise TypeError("fixture must be SyntheticA149OperationalFixture")
        if account_binding != synthetic_account_binding():
            raise ValueError("operational simulation requires the fixed fake account")
        observation = fixture.observation
        if (
            not isinstance(observation, PortfolioObservation)
            or observation.provenance is not ObservationProvenance.SYNTHETIC
            or observation.account_fingerprint != account_binding.fingerprint
            or observation.observed_account_fingerprint != account_binding.fingerprint
            or observation.observed_at != fixture.session_close
            or not observation.coverage.account_bound
            or not observation.coverage.portfolio_complete
            or not observation.coverage.positions_complete
            or not observation.coverage.quotes_complete
            or not observation.coverage.pagination_complete
            or observation.coverage.order_scope is not OrderCoverage.SYNTHETIC_COMPLETE
            or observation.conditions
            or observation.orders
        ):
            raise ValueError(
                "operational fixture observation is not exact synthetic state"
            )
        self._fixture = fixture
        self._account = account_binding
        self._observation = observation
        self._hold_reason: str | None = None

    @property
    def hold_reason(self) -> str | None:
        return self._hold_reason

    def observe(self) -> PortfolioObservation:
        return self._observation

    def require_reobservation_after_restart(self) -> None:
        self._hold_reason = "SYNTHETIC_RESTART_REOBSERVATION_REQUIRED"

    def apply_filled_leg(self, leg, response: SimulatedOrderResponse) -> bool:
        """Advance synthetic state without crediting proceeds from a sale."""
        if (
            not isinstance(response, SimulatedOrderResponse)
            or response.disposition is not SimulatedDisposition.FILLED
            or response.filled_quantity != leg.quantity
            or response.observed_at <= self._observation.observed_at
        ):
            self._hold_reason = "SYNTHETIC_FILL_TRANSITION_UNVERIFIED"
            return False
        panel = self._fixture.market_binding.execution_panel
        if panel is None:
            self._hold_reason = "SYNTHETIC_EXECUTION_PANEL_UNAVAILABLE"
            return False
        prices = {series.symbol: series.bars[0].close for series in panel.series}
        price = prices.get(leg.symbol)
        if price is None or price != leg.reference_price:
            self._hold_reason = "SYNTHETIC_FILL_MARK_MISMATCH"
            return False

        positions = list(self._observation.positions)
        index = next(
            (i for i, item in enumerate(positions) if item.symbol == leg.symbol),
            None,
        )
        prior = Decimal("0") if index is None else positions[index].quantity
        next_quantity = (
            decimal_sum((prior, leg.quantity))
            if leg.side is PreviewSide.BUY
            else decimal_subtract(prior, leg.quantity)
        )
        if next_quantity < 0:
            self._hold_reason = "SYNTHETIC_SELL_EXCEEDS_HELD_QUANTITY"
            return False
        prior_cash = self._observation.cash
        if prior_cash is None:
            self._hold_reason = "SYNTHETIC_CASH_UNAVAILABLE"
            return False
        if leg.side is PreviewSide.BUY:
            cost = decimal_sum(
                (leg.gross_notional, leg.estimated_slippage, leg.estimated_commission)
            )
            cash = decimal_subtract(prior_cash, cost)
        else:
            # Never make a sale's proceeds available to a later buy.
            cash = prior_cash
        if cash < 0:
            self._hold_reason = "SYNTHETIC_BUY_EXCEEDS_OBSERVED_CASH"
            return False
        if next_quantity == 0 and index is not None:
            positions.pop(index)
        else:
            position = PositionObservation(
                symbol=leg.symbol,
                quantity=next_quantity,
                available_to_sell=next_quantity,
                average_cost=price if index is None else positions[index].average_cost,
                current_price=price,
                price_observed_at=self._fixture.session_close,
                supported=True,
            )
            if index is None:
                positions.append(position)
            else:
                positions[index] = position
        position_value = decimal_sum(
            tuple(
                value for item in positions if (value := item.market_value) is not None
            )
        )
        self._observation = replace(
            self._observation,
            observed_at=response.observed_at + timedelta(seconds=1),
            broker_reported_equity=decimal_sum((cash, position_value)),
            broker_reported_position_value=position_value,
            cash=cash,
            buying_power=cash,
            unleveraged_buying_power=cash,
            positions=tuple(positions),
        )
        self._hold_reason = None
        return True


class OperationalSyntheticPilotController:
    """Preview-first, explicitly approved, synthetic-only execution controller."""

    def __init__(
        self,
        store: PortfolioManagerStore,
        fixture: object,
        *,
        fake_response: Callable[[SimulatedOrderInstruction], SimulatedOrderResponse]
        | None = None,
        monotonic_ns: Callable[[], int] = monotonic_time.monotonic_ns,
    ) -> None:
        from trading_bot.portfolio_manager.pm_operational_strategy import (
            A149OperationalStrategyPipeline,
            SyntheticA149OperationalFixture,
        )

        if type(fixture) is not SyntheticA149OperationalFixture:
            raise TypeError("fixture must be SyntheticA149OperationalFixture")
        if type(fixture.pipeline) is not A149OperationalStrategyPipeline:
            raise TypeError("fixture strategy pipeline type rejected")
        if not isinstance(store, PortfolioManagerStore):
            raise TypeError("store must be PortfolioManagerStore")
        if not callable(monotonic_ns):
            raise TypeError("monotonic_ns must be callable")
        if fake_response is not None and not callable(fake_response):
            raise TypeError("fake_response must be callable or None")
        self._store = store
        self._account = synthetic_account_binding()
        if store.account_fingerprint != self._account.fingerprint:
            raise ValueError("synthetic operating store account mismatch")
        self._fixture = fixture
        self._pipeline = fixture.pipeline
        self._source = OperationalSyntheticObservationSource(fixture, self._account)
        self._risk_policy = RiskPolicy()
        self._fake_response_override = fake_response
        self._monotonic_ns = monotonic_ns
        self._stop_gate = SimulationStopGate()
        self._stop_gate.stop()
        self._started = False
        self._last_preview: SyntheticPilotPreview | None = None
        self._last_authorization: SyntheticPilotAuthorization | None = None
        self._last_dispatch_result: SyntheticPilotDispatchResult | None = None
        self._fake_call_count = 0
        if any(
            item.account_changed_at is not None for item in self.simulation_status()
        ):
            self._source.require_reobservation_after_restart()

    @property
    def store(self) -> PortfolioManagerStore:
        return self._store

    @property
    def observation_source(self) -> OperationalSyntheticObservationSource:
        return self._source

    @property
    def current_decision_at(self) -> datetime:
        """Return the synthetic session clock, never the process wall clock."""
        return max(self._fixture.session_close, self._source.observe().observed_at)

    @property
    def last_preview(self) -> SyntheticPilotPreview | None:
        return self._last_preview

    @property
    def last_authorization(self) -> SyntheticPilotAuthorization | None:
        return self._last_authorization

    @property
    def last_dispatch_result(self) -> SyntheticPilotDispatchResult | None:
        return self._last_dispatch_result

    @property
    def fake_call_count(self) -> int:
        return self._fake_call_count

    def remaining_validity_seconds(
        self,
        *,
        preview: SyntheticPilotPreview | None = None,
        authorization: SyntheticPilotAuthorization | None = None,
    ) -> tuple[float | None, float | None]:
        """Return remaining preview and authorization validity in seconds."""
        now_ns = self._monotonic_value()
        target_preview = self._last_preview if preview is None else preview
        target_auth = (
            self._last_authorization if authorization is None else authorization
        )
        preview_remaining: float | None = None
        if target_preview is not None:
            elapsed = now_ns - target_preview._issued_monotonic_ns
            preview_remaining = (
                0.0
                if elapsed < 0 or elapsed >= _OPERATIONAL_PREVIEW_TTL_NS
                else (_OPERATIONAL_PREVIEW_TTL_NS - elapsed) / 1_000_000_000
            )
        auth_remaining: float | None = None
        if target_auth is not None:
            elapsed = now_ns - target_auth._issued_monotonic_ns
            auth_remaining = (
                0.0
                if elapsed < 0 or elapsed >= _OPERATIONAL_PREVIEW_TTL_NS
                else (_OPERATIONAL_PREVIEW_TTL_NS - elapsed) / 1_000_000_000
            )
        return preview_remaining, auth_remaining

    def on_start(self) -> None:
        self._last_preview = None
        self._last_authorization = None
        self._last_dispatch_result = None
        self._stop_gate = SimulationStopGate()
        self._started = True

    def on_stop(self) -> None:
        self._stop_gate.stop()
        self._started = False
        self._last_preview = None
        self._last_authorization = None
        self._last_dispatch_result = None

    def __call__(
        self, observation: PortfolioObservation, *, decision_at: datetime
    ) -> PipelineEvaluation:
        """Service worker ticks compose a preview only; they never dispatch."""
        return self._pipeline.compose(
            observation, decision_at=decision_at
        ).pipeline_evaluation

    def simulation_status(self) -> tuple[SimulationStatusProjection, ...]:
        if not self._store.path.is_file():
            return ()
        return load_simulation_status(self._store)

    def export_simulation_status(self, destination: str | Path) -> Path:
        target = Path(destination).expanduser()
        if not target.is_absolute():
            raise ValueError("simulation status export path must be absolute")
        target = target.resolve(strict=False)
        if not target.parent.is_dir():
            raise ValueError("simulation status export directory must already exist")
        database = self._store.path.resolve(strict=False)
        if target.exists() and database.is_file() and target.samefile(database):
            raise ValueError(
                "simulation status export must not alias the state database"
            )
        restricted_roots = {
            database.parent.parent.parent,
            PM1_STATE_ROOT.parent,
            PM1_BACKUP_ROOT.parent,
            SIMULATION_STATE_ROOT.parent,
        }
        if any(
            root.resolve(strict=False) == target
            or root.resolve(strict=False) in target.parents
            for root in restricted_roots
        ):
            raise ValueError(
                "simulation status export must be outside restorable state and backup "
                "areas"
            )
        payload = {
            "schema": "pm-operational-synthetic-status/v1",
            "mode": SimulationMode.SIMULATION_DISARMED.value,
            "qualification": "SYNTHETIC_A149_ONLY",
            "records": [_status_record(item) for item in self.simulation_status()],
        }
        with target.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(json.dumps(payload, indent=2, sort_keys=True) + "\n")
        return target

    def preview(self, *, decision_at: datetime) -> SyntheticPilotPreview:
        stamp = normalize_utc(decision_at, "decision_at")
        observation = self._source.observe()
        if stamp < self._fixture.session_close or stamp < observation.observed_at:
            raise ValueError(
                "synthetic decision time precedes its session/account state"
            )
        composition = self._pipeline.compose(observation, decision_at=stamp)
        adoption = adopt_observation(
            observation,
            self._account,
            as_of=stamp,
            policy=BrokeragePolicy(
                maximum_observation_age=self._risk_policy.maximum_observation_age
            ),
        )
        proposal = bind_order_plan(
            adoption,
            composition.decision_batch,
            composition.order_plan,
            as_of=stamp,
            maximum_observation_age=self._risk_policy.maximum_observation_age,
        )
        reasons: list[str] = []
        if not adoption.usable_for_order_preview:
            reasons.extend(adoption.reasons or ("OBSERVATION_NOT_ADOPTED",))
        if not proposal.ready_for_manual_approval:
            reasons.extend(proposal.reasons or ("PREVIEW_NOT_EXECUTABLE",))
        plan = composition.order_plan
        leg = plan.legs[0] if plan.legs else None
        if leg is None:
            status = SyntheticPilotPreviewStatus.NO_ORDER
        elif any(item.side is PreviewSide.SELL for item in plan.legs) and (
            leg.side is not PreviewSide.SELL
        ):
            status = SyntheticPilotPreviewStatus.BLOCKED
            reasons.append("SELL_LEGS_MUST_PRECEDE_BUY_LEGS")
        elif not self._started:
            status = SyntheticPilotPreviewStatus.HELD
            reasons.append("SIMULATION_SERVICE_STOPPED")
        elif reasons:
            status = SyntheticPilotPreviewStatus.BLOCKED
        elif self._source.hold_reason is not None:
            status = SyntheticPilotPreviewStatus.HELD
            reasons.append(self._source.hold_reason)
        else:
            hold = self._existing_execution_hold()
            if hold is not None:
                status = SyntheticPilotPreviewStatus.HELD
                reasons.append(hold)
            else:
                status = SyntheticPilotPreviewStatus.READY
        result = SyntheticPilotPreview(
            preview_id=proposal.proposal_id,
            request_id=proposal.intent_id,
            status=status,
            reason_codes=tuple(dict.fromkeys(reasons)),
            snapshot_id=observation.snapshot_id,
            preview_digest=proposal.preview_digest,
            decision_at=stamp,
            composition=composition,
            observation=observation,
            adoption=adoption,
            proposal=proposal,
            leg_id=None if leg is None else leg.leg_id,
            _issued_monotonic_ns=self._monotonic_value(),
        )
        self._last_preview = result
        self._last_authorization = None
        return result

    def authorize(
        self, preview: SyntheticPilotPreview, *, approved_at: datetime
    ) -> SyntheticPilotAuthorization:
        if type(preview) is not SyntheticPilotPreview or preview != self._last_preview:
            raise BrokerageBindingError("preview is not the controller's latest result")
        if not self._started or self._stop_gate.stopped:
            raise BrokerageDisarmedError("simulation service is stopped")
        if preview.status is not SyntheticPilotPreviewStatus.READY:
            raise BrokerageDisarmedError(
                "only a ready synthetic preview can be approved"
            )
        now_ns = self._monotonic_value()
        elapsed = now_ns - preview._issued_monotonic_ns
        if elapsed < 0 or elapsed >= _OPERATIONAL_PREVIEW_TTL_NS:
            raise BrokerageDisarmedError("synthetic preview expired")
        stamp = normalize_utc(approved_at, "approved_at")
        if stamp != preview.decision_at:
            raise BrokerageBindingError("approval must use the preview session time")
        approval = approve_preview(
            preview.proposal,
            intent_id=preview.request_id,
            approved_at=stamp,
        )
        authorization = SyntheticPilotAuthorization(
            authorization_id=approval.approval_id,
            preview_id=preview.preview_id,
            request_id=preview.request_id,
            preview_digest=preview.preview_digest,
            approved_at=stamp,
            approval=approval,
            _issued_monotonic_ns=now_ns,
        )
        self._last_authorization = authorization
        return authorization

    def dispatch(
        self,
        preview: SyntheticPilotPreview,
        authorization: SyntheticPilotAuthorization,
        *,
        decision_at: datetime,
    ) -> SyntheticPilotDispatchResult:
        if type(preview) is not SyntheticPilotPreview or preview != self._last_preview:
            raise BrokerageBindingError("preview is not the controller's latest result")
        if (
            type(authorization) is not SyntheticPilotAuthorization
            or authorization != self._last_authorization
            or authorization.preview_id != preview.preview_id
            or authorization.request_id != preview.request_id
            or authorization.preview_digest != preview.preview_digest
            or authorization.approval.preview_digest != preview.preview_digest
        ):
            raise BrokerageBindingError("authorization does not match exact preview")
        now_ns = self._monotonic_value()
        preview_age = now_ns - preview._issued_monotonic_ns
        authorization_age = now_ns - authorization._issued_monotonic_ns
        if (
            preview_age < 0
            or authorization_age < 0
            or preview_age >= _OPERATIONAL_PREVIEW_TTL_NS
            or authorization_age >= _OPERATIONAL_PREVIEW_TTL_NS
        ):
            return self._held_result(preview, "SYNTHETIC_APPROVAL_EXPIRED")
        if not self._started or self._stop_gate.stopped:
            return self._held_result(preview, "SIMULATION_STOPPED")
        stamp = normalize_utc(decision_at, "decision_at")
        if stamp != preview.decision_at:
            return self._held_result(preview, "PREVIEW_SESSION_TIME_CHANGED")
        observation = self._source.observe()
        if (
            observation.snapshot_id != preview.snapshot_id
            or observation.observed_at != preview.observation.observed_at
        ):
            return self._held_result(preview, "STALE_PREVIEW_REOBSERVATION_REQUIRED")
        if self._source.hold_reason is not None:
            return self._held_result(preview, self._source.hold_reason)
        composed = self._pipeline.compose(observation, decision_at=stamp)
        adoption = adopt_observation(
            observation,
            self._account,
            as_of=stamp,
            policy=BrokeragePolicy(
                maximum_observation_age=self._risk_policy.maximum_observation_age
            ),
        )
        proposal = bind_order_plan(
            adoption,
            composed.decision_batch,
            composed.order_plan,
            as_of=stamp,
            maximum_observation_age=self._risk_policy.maximum_observation_age,
        )
        if (
            proposal.preview_digest != preview.preview_digest
            or composed.order_plan != preview.composition.order_plan
            or composed.decision_batch != preview.composition.decision_batch
        ):
            return self._held_result(preview, "PREVIEW_RECOMPUTATION_MISMATCH")
        leg_id = preview.leg_id
        if leg_id is None or not proposal.ready_for_manual_approval:
            return self._held_result(preview, "PREVIEW_HAS_NO_DISPATCHABLE_LEG")
        hold = self._existing_execution_hold(request_id=preview.request_id)
        if hold is not None:
            return self._held_result(preview, hold)
        existing = next(
            (
                item
                for item in self.simulation_status()
                if item.intent_id == preview.request_id and item.leg_id == leg_id
            ),
            None,
        )
        if existing is not None:
            return self._held_result(preview, "SYNTHETIC_REQUEST_ALREADY_CONSUMED")
        request = SimulatedExecutionRequest(
            mode=SimulationMode.SIMULATION_DISARMED,
            account_binding=self._account,
            observation=observation,
            research=composed.research,
            decision_batch=composed.decision_batch,
            risk_policy=self._risk_policy,
            plan=composed.order_plan,
            proposal=proposal,
            approval=authorization.approval,
            leg_id=leg_id,
            as_of=stamp,
        )
        response_holder: list[SimulatedOrderResponse] = []

        def invoke_fake(
            instruction: SimulatedOrderInstruction,
        ) -> SimulatedOrderResponse:
            self._fake_call_count += 1
            response = (
                self._default_fill(instruction, leg_id, stamp)
                if self._fake_response_override is None
                else self._fake_response_override(instruction)
            )
            if isinstance(response, SimulatedOrderResponse):
                response_holder.append(response)
            return response

        result = simulate_leg(
            request,
            self._store,
            invoke_fake,
            stop_gate=self._stop_gate,
            auto_recover_known_response_conflict=False,
        )
        transition_ok = True
        if (
            result.status is SimulationStatus.FILLED
            and response_holder
            and response_holder[-1].disposition is SimulatedDisposition.FILLED
        ):
            leg = next(
                item for item in composed.order_plan.legs if item.leg_id == leg_id
            )
            transition_ok = self._source.apply_filled_leg(leg, response_holder[-1])
        dispatch_result = SyntheticPilotDispatchResult(
            preview_id=preview.preview_id,
            request_id=preview.request_id,
            status=result.status,
            reason=(
                result.reason
                if transition_ok
                else "SYNTHETIC_ACCOUNT_TRANSITION_REQUIRES_REOBSERVATION"
            ),
            result=result,
        )
        self._last_dispatch_result = dispatch_result
        return dispatch_result

    def recover(self, fact: SimulationRecoveryFact) -> SimulatedExecutionResult:
        """Apply one caller-supplied typed synthetic recovery fact; never resend."""
        if type(fact) is not SimulationRecoveryFact:
            raise TypeError("fact must be SimulationRecoveryFact")
        if fact.account_fingerprint != self._account.fingerprint:
            raise BrokerageBindingError("recovery fact account does not match")
        retained = next(
            (
                item
                for item in self.simulation_status()
                if item.intent_id == fact.intent_id and item.leg_id == fact.leg_id
            ),
            None,
        )
        if retained is None or retained.request_digest != fact.request_digest:
            raise BrokerageBindingError("recovery fact does not match retained intent")
        return recover_simulated_intent(self._store, fact)

    def _default_fill(
        self,
        instruction: SimulatedOrderInstruction,
        leg_id: UUID,
        as_of: datetime,
    ) -> SimulatedOrderResponse:
        return SimulatedOrderResponse(
            response_id=_identity_for_ids(
                "operational-fill", instruction.intent_id, leg_id
            ),
            disposition=SimulatedDisposition.FILLED,
            observed_at=as_of + timedelta(seconds=1),
            filled_quantity=instruction.quantity,
        )

    def _existing_execution_hold(self, *, request_id: UUID | None = None) -> str | None:
        records = self.simulation_status()
        if request_id is not None and any(
            item.intent_id == request_id for item in records
        ):
            return "SYNTHETIC_REQUEST_ALREADY_CONSUMED"
        for item in records:
            if item.recovery_required or item.status in {
                SimulationStatus.PENDING,
                SimulationStatus.PARTIAL,
                SimulationStatus.UNKNOWN,
            }:
                return "SYNTHETIC_RECONCILIATION_REQUIRED"
            if (
                item.account_changed_at is not None
                and self._source.observe().observed_at <= item.account_changed_at
            ):
                return "REOBSERVATION_AFTER_ACCOUNT_CHANGE_REQUIRED"
        return None

    def _held_result(
        self, preview: SyntheticPilotPreview, reason: str
    ) -> SyntheticPilotDispatchResult:
        result = SyntheticPilotDispatchResult(
            preview_id=preview.preview_id,
            request_id=preview.request_id,
            status=None,
            reason=reason,
            result=None,
        )
        self._last_dispatch_result = result
        return result

    def _monotonic_value(self) -> int:
        value = self._monotonic_ns()
        if type(value) is not int or value < 0:
            raise ValueError("monotonic clock result rejected")
        return value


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


def build_operational_simulation_service(
    *,
    state_root: str | Path | None = None,
    research_interval: float = 0.0,
    fake_response: Callable[[SimulatedOrderInstruction], SimulatedOrderResponse]
    | None = None,
    synthetic_pilot_controller: OperationalSyntheticPilotController | None = None,
    fixture: object | None = None,
) -> PortfolioManagerApplicationService:
    """Build the separate preview/authorize/dispatch synthetic A149 profile."""
    from trading_bot.portfolio_manager.pm_operational_strategy import (
        build_synthetic_a149_operational_fixture,
    )
    from trading_bot.portfolio_manager.state_maintenance import (
        OPERATIONAL_SIMULATION_STATE_ROOT,
        SIMULATION_STATE_ROOT,
    )

    binding = synthetic_account_binding()
    root = Path(
        OPERATIONAL_SIMULATION_STATE_ROOT if state_root is None else state_root
    ).expanduser()
    if not root.is_absolute():
        raise ValueError("operational simulation state root must be absolute")
    if root.resolve(strict=False) == Path(SIMULATION_STATE_ROOT).resolve(strict=False):
        raise ValueError("operational simulation requires its separate state profile")
    store = PortfolioManagerStore(root, binding.fingerprint)
    if synthetic_pilot_controller is None:
        selected_fixture = (
            build_synthetic_a149_operational_fixture() if fixture is None else fixture
        )
        controller = OperationalSyntheticPilotController(
            store,
            selected_fixture,
            fake_response=fake_response,
        )
    else:
        if fixture is not None or fake_response is not None:
            raise ValueError(
                "controller injection cannot be combined with fixture or fake overrides"
            )
        if type(synthetic_pilot_controller) is not OperationalSyntheticPilotController:
            raise TypeError("synthetic_pilot_controller type rejected")
        if synthetic_pilot_controller.store.path != store.path:
            raise ValueError("controller store does not match operational state root")
        controller = synthetic_pilot_controller
    return PortfolioManagerApplicationService(
        account_binding=binding,
        state_root=root,
        observation_source=controller.observation_source,
        pipeline=controller,
        research_interval=research_interval,
        clock=lambda: controller.current_decision_at,
        state_store=controller.store,
        simulation_status_reader=controller.simulation_status,
        simulation_status_exporter=controller.export_simulation_status,
        synthetic_pilot_controller=controller,
        operating_mode=OperatingMode.SYNTHETIC_SIMULATION,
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
    "OperationalSyntheticObservationSource",
    "OperationalSyntheticPilotController",
    "SIMULATION_STATE_ROOT",
    "SyntheticCompositionObservationSource",
    "SyntheticPilotAuthorization",
    "SyntheticPilotDispatchResult",
    "SyntheticPilotPipeline",
    "SyntheticPilotPreview",
    "SyntheticPilotPreviewStatus",
    "build_operational_simulation_service",
    "build_simulated_pilot_service",
    "synthetic_market_binding",
]
