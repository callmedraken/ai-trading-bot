"""Disarmed synthetic application composition for the accepted A149 candidate.

The only strategy targets shown here come from the frozen Architecture-149
replay and adapter, using generated in-memory prices. The application keeps
those targets and hypothetical rebalance legs outside Recommendation,
OrderPlan, provider, and brokerage authority.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, time
from decimal import ROUND_FLOOR, Decimal, localcontext
from enum import StrEnum
from pathlib import Path
from uuid import UUID
from zoneinfo import ZoneInfo

from trading_bot.domain import Bar, Symbol
from trading_bot.domain._validation import normalize_utc
from trading_bot.experiments.arch149_monthly_defensive_rotation import (
    CASH,
    STRATEGY_ID,
    MonthlyTarget,
    TargetResolution,
    monthly_rotation_identity,
    replay_monthly_defensive_rotation,
)
from trading_bot.experiments.filtered_trend_campaign import (
    ALLOCATION,
    BASE_COSTS,
    CONTEXT,
    STRESS_COSTS,
    Costs,
)
from trading_bot.experiments.filtered_trend_data import (
    UNIVERSE,
    MultiAssetDataset,
    ProviderProvenance,
    SymbolDataset,
)
from trading_bot.experiments.historical_research_sessions import (
    published_historical_session_authority,
)
from trading_bot.portfolio_manager.application_service import (
    Arch149DiagnosticLegDisplay,
    Arch149PreviewDisplay,
    OutcomePresentation,
    PipelineEvaluation,
    PortfolioManagerApplicationService,
)
from trading_bot.portfolio_manager.arch149_adapter import (
    Arch149AuthorityStatus,
    Arch149EvidenceStatus,
    Arch149SignalBatch,
    adapt_arch149_replay,
)
from trading_bot.portfolio_manager.models import (
    AccountBinding,
    ObservationCondition,
    ObservationCoverage,
    ObservationProvenance,
    OrderCoverage,
    OrderObservation,
    PortfolioObservation,
    PositionObservation,
    canonical_decimal,
)
from trading_bot.portfolio_manager.risk import RiskPolicy
from trading_bot.portfolio_manager.store import PortfolioManagerStore
from trading_bot.portfolio_manager.synthetic_demo import synthetic_account_binding

_NEW_YORK = ZoneInfo("America/New_York")
_HISTORICAL_REPORT_ID = "8a3d7c3a-d2f9-5f10-91e6-ba06c3935d84"
_HISTORICAL_REPORT_SHA256 = (
    "69f941721aaba736cef45b80543f7a238a30dcdb74f03c046c3fc01aabb5dbcf"
)
_HISTORICAL_SUMMARY = (
    "Accepted 2017–2023 exploratory STRESS facts only: net return about +82.59%; "
    "CAGR about 8.98%; maximum drawdown about 28.15%; median annual return "
    "about 10.86%; six of seven calendar years positive. No confirmation claim."
)
_INPUT_SOURCE = "GENERATED SYNTHETIC IN-MEMORY A149 FIXTURE"
_MISMATCHED_ACCOUNT = hashlib.sha256(
    b"portfolio-manager/arch149-demo-mismatched-account/v1"
).hexdigest()


class Arch149DemoScenario(StrEnum):
    """Finite fake scenarios for the owner-visible disarmed demo."""

    HOLD = "hold"
    SWITCH = "switch"
    CASH = "cash"
    MISSING_INPUT = "missing-input"
    STALE_INPUT = "stale-input"
    UNKNOWN_ACCOUNT = "unknown-account"
    UNRESOLVED_ORDER = "unresolved-order"
    RISK_REJECTED = "risk-rejected"


@dataclass(frozen=True, slots=True)
class Arch149DemoInputs:
    """Synthetic replay target and next-open prices, with no replay metrics."""

    scenario: Arch149DemoScenario
    batch: Arch149SignalBatch | None
    target: MonthlyTarget | None
    next_open_prices: tuple[tuple[str, Decimal], ...]
    costs: Costs
    cost_case: str
    input_status: str
    input_reason: str

    def price_for(self, symbol: str) -> Decimal | None:
        return next(
            (
                price
                for candidate, price in self.next_open_prices
                if candidate == symbol
            ),
            None,
        )


def synthetic_arch149_dataset(
    *, target_symbol: str | None = "SPY"
) -> MultiAssetDataset:
    """Build a complete fake 2016–2023 dataset on the accepted session calendar."""
    if target_symbol is not None and target_symbol not in UNIVERSE:
        raise ValueError("synthetic target must be in the frozen A149 universe")
    sessions = tuple(
        session
        for session in published_historical_session_authority().sessions
        if date(2016, 1, 1) <= session < date(2024, 1, 1)
    )
    provenance = ProviderProvenance()
    datasets: list[SymbolDataset] = []
    with localcontext(CONTEXT):
        for symbol_index, symbol in enumerate(UNIVERSE):
            if target_symbol is None:
                slope = Decimal(0)
            elif symbol == target_symbol:
                slope = Decimal("0.01")
            else:
                slope = Decimal("0.001") / Decimal(symbol_index + 1)
            bars: list[Bar] = []
            for index, session in enumerate(sessions):
                price = Decimal(100) + slope * index
                timestamp = datetime.combine(session, time.min, _NEW_YORK).astimezone(
                    UTC
                )
                bars.append(
                    Bar(
                        Symbol(symbol),
                        timestamp,
                        price,
                        price + Decimal(1),
                        price - Decimal(1),
                        price,
                        1000,
                    )
                )
            datasets.append(SymbolDataset(symbol, tuple(bars), provenance))
    return MultiAssetDataset(tuple(datasets))


def build_arch149_demo_inputs(
    scenario: Arch149DemoScenario | str = Arch149DemoScenario.SWITCH,
    *,
    synthetic_dataset: object | None = None,
    costs: Costs = BASE_COSTS,
) -> Arch149DemoInputs:
    """Evaluate only generated fake bars; reject absent or malformed input."""
    try:
        selected_scenario = Arch149DemoScenario(scenario)
    except ValueError:
        raise ValueError("unsupported A149 synthetic demo scenario") from None
    if type(costs) is not Costs or costs not in (BASE_COSTS, STRESS_COSTS):
        raise ValueError("A149 demo supports only the frozen BASE or STRESS costs")
    cost_case = "BASE" if costs == BASE_COSTS else "STRESS"

    if (
        selected_scenario is Arch149DemoScenario.MISSING_INPUT
        and synthetic_dataset is None
    ):
        synthetic_dataset = object()
    dataset = (
        synthetic_arch149_dataset(
            target_symbol=(
                None if selected_scenario is Arch149DemoScenario.CASH else "SPY"
            )
        )
        if synthetic_dataset is None
        else synthetic_dataset
    )
    try:
        if selected_scenario is Arch149DemoScenario.MISSING_INPUT:
            raise ValueError("synthetic input is absent")
        replay = replay_monthly_defensive_rotation(dataset, costs=costs)  # type: ignore[arg-type]
        batch = adapt_arch149_replay(replay)
    except (TypeError, ValueError):
        return Arch149DemoInputs(
            selected_scenario,
            None,
            None,
            (),
            costs,
            cost_case,
            "MISSING",
            "Complete all-eight-symbol synthetic A149 input is unavailable; "
            "no target was selected.",
        )

    executable_targets = tuple(
        item
        for item in batch.targets
        if item.next_session is not None
        and item.resolution is not TargetResolution.MISSING_INPUT
    )
    if not executable_targets:
        return Arch149DemoInputs(
            selected_scenario,
            None,
            None,
            (),
            costs,
            cost_case,
            "MISSING",
            "No completed synthetic signal has an in-range next-session OPEN.",
        )
    target = executable_targets[-1]
    if selected_scenario is Arch149DemoScenario.STALE_INPUT:
        input_status = "STALE"
        reason = (
            "Synthetic market inputs are marked stale; rebalance preview is blocked."
        )
    else:
        input_status = "SYNTHETIC_FRESH"
        reason = (
            "Inputs are complete and fresh only inside this dated synthetic scenario."
        )

    next_open_prices: list[tuple[str, Decimal]] = []
    exact_dataset = dataset
    assert isinstance(exact_dataset, MultiAssetDataset)
    for symbol_dataset in exact_dataset.datasets:
        bar = next(
            (
                item
                for item in symbol_dataset.bars
                if item.timestamp.astimezone(_NEW_YORK).date() == target.next_session
            ),
            None,
        )
        if bar is None:
            return Arch149DemoInputs(
                selected_scenario,
                batch,
                target,
                (),
                costs,
                cost_case,
                "MISSING",
                "A required next-qualified-session OPEN is absent; "
                "no preview was built.",
            )
        next_open_prices.append((symbol_dataset.symbol, bar.open))
    return Arch149DemoInputs(
        selected_scenario,
        batch,
        target,
        tuple(next_open_prices),
        costs,
        cost_case,
        input_status,
        reason,
    )


class Arch149DemoObservationSource:
    """A bounded local account fixture whose positions use whole shares only."""

    def __init__(
        self,
        inputs: Arch149DemoInputs,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._inputs = inputs
        self._clock = clock or (lambda: datetime.now(UTC))
        self._binding = synthetic_account_binding()

    def observe(self) -> PortfolioObservation:
        stamp = normalize_utc(self._clock(), "observed_at")
        target_symbol = (
            self._inputs.target.target if self._inputs.target is not None else None
        )
        held_symbol = (
            target_symbol
            if self._inputs.scenario is Arch149DemoScenario.HOLD
            and target_symbol not in (None, CASH)
            else "SPY"
            if target_symbol in (None, CASH)
            else "QQQ"
        )
        price = self._inputs.price_for(held_symbol) or Decimal("100")
        quantity = Decimal("19") if held_symbol == target_symbol else Decimal("10")
        with localcontext(CONTEXT):
            cash = price if held_symbol == target_symbol else quantity * price
            market_value = quantity * price
            total_equity = market_value + cash
        position = PositionObservation(
            symbol=Symbol(held_symbol),
            quantity=quantity,
            available_to_sell=quantity,
            average_cost=price,
            current_price=price,
            price_observed_at=stamp,
            supported=True,
        )
        order_scope = OrderCoverage.SYNTHETIC_COMPLETE
        orders: tuple[OrderObservation, ...] = ()
        conditions: tuple[ObservationCondition, ...] = ()
        observed_fingerprint = self._binding.fingerprint
        account_bound = True
        if self._inputs.scenario is Arch149DemoScenario.UNKNOWN_ACCOUNT:
            observed_fingerprint = _MISMATCHED_ACCOUNT
            account_bound = False
            conditions = (
                ObservationCondition.ACCOUNT_NOT_BOUND,
                ObservationCondition.ACCOUNT_MISMATCH,
            )
        elif self._inputs.scenario is Arch149DemoScenario.UNRESOLVED_ORDER:
            order_scope = OrderCoverage.UNKNOWN
            orders = (
                OrderObservation(
                    order_id="synthetic-unresolved-order",
                    symbol=Symbol(held_symbol),
                    side="BUY",
                    state="UNKNOWN",
                    quantity=Decimal(1),
                    filled_quantity=Decimal(0),
                    created_at=stamp,
                ),
            )
            conditions = (
                ObservationCondition.ORDER_SCOPE_INCOMPLETE,
                ObservationCondition.UNKNOWN_ORDER_OWNER,
                ObservationCondition.UNKNOWN_ORDER_STATE,
            )
        return PortfolioObservation(
            observed_at=stamp,
            account_fingerprint=self._binding.fingerprint,
            observed_account_fingerprint=observed_fingerprint,
            broker_reported_equity=total_equity,
            broker_reported_position_value=market_value,
            cash=cash,
            buying_power=cash,
            unleveraged_buying_power=cash,
            positions=(position,),
            orders=orders,
            coverage=ObservationCoverage(
                account_bound=account_bound,
                portfolio_complete=True,
                positions_complete=True,
                quotes_complete=True,
                pagination_complete=True,
                order_scope=order_scope,
            ),
            provenance=ObservationProvenance.SYNTHETIC,
            conditions=conditions,
        )


class Arch149DemoPipeline:
    """Emit only the A149 research diagnostic into the existing PM worker."""

    def __init__(
        self,
        inputs: Arch149DemoInputs,
        *,
        account_binding: AccountBinding,
    ) -> None:
        self.inputs = inputs
        self._binding = account_binding

    def __call__(
        self, observation: PortfolioObservation, *, decision_at: datetime
    ) -> PipelineEvaluation:
        preview = build_arch149_preview(self.inputs, observation)
        target = self.inputs.target
        batch = self.inputs.batch
        semantic_inputs = {
            "pipeline": "A149_SYNTHETIC_DIAGNOSTIC_ONLY",
            "scenario": self.inputs.scenario.value,
            "source_replay_id": (
                "NOT_AVAILABLE" if batch is None else batch.source_replay_id
            ),
            "target_identity": ("NOT_AVAILABLE" if target is None else target.identity),
            "selected_target": preview.selected_target,
            "input_status": preview.input_status,
            "next_session": preview.next_session,
            "binding_fingerprint": self._binding.fingerprint,
            "portfolio": {
                "cash": (
                    None
                    if observation.cash is None
                    else canonical_decimal(observation.cash)
                ),
                "positions": [
                    {
                        "symbol": str(item.symbol),
                        "quantity": canonical_decimal(item.quantity),
                        "current_price": (
                            None
                            if item.current_price is None
                            else canonical_decimal(item.current_price)
                        ),
                    }
                    for item in observation.positions
                ],
                "order_scope": observation.coverage.order_scope.value,
            },
        }
        research_input_id = UUID(
            monthly_rotation_identity(
                "portfolio-manager-arch149-demo-input/v1",
                (
                    "A149_SYNTHETIC_DIAGNOSTIC_ONLY",
                    preview.source_replay_id,
                    preview.signal_date,
                    preview.next_session,
                    preview.input_status,
                ),
            )
        )
        decision_batch_id = UUID(
            monthly_rotation_identity(
                "portfolio-manager-arch149-demo-evaluation/v1",
                (
                    str(research_input_id),
                    observation.account_fingerprint,
                    observation.cash,
                    tuple(
                        (str(item.symbol), item.quantity, item.current_price)
                        for item in observation.positions
                    ),
                    self.inputs.scenario.value,
                ),
            )
        )
        presentation = OutcomePresentation(
            portfolio_snapshot_id=observation.snapshot_id,
            research_input_id=research_input_id,
            decision_batch_id=decision_batch_id,
            strategy_id=STRATEGY_ID,
            strategy_version="A149_SYNTHETIC_DIAGNOSTIC_V1",
            decision_at=normalize_utc(decision_at, "decision_at"),
            decisions=(),
            preview_legs=(),
            diagnostics=(f"A149_DIAGNOSTIC:{preview.status}",),
            arch149_preview=preview,
        )
        return PipelineEvaluation(
            presentation=presentation,
            semantic_inputs=semantic_inputs,
            audit_payload={"arch149_synthetic_demo": _preview_audit_record(preview)},
        )


def build_arch149_preview(
    inputs: Arch149DemoInputs, observation: PortfolioObservation
) -> Arch149PreviewDisplay:
    """Build target and hypothetical legs without creating PM recommendations."""
    batch = inputs.batch
    target = inputs.target
    scores = (
        ()
        if target is None
        else tuple(
            (symbol, canonical_decimal(score)) for symbol, score in target.ranked_scores
        )
    )
    selected_target = None if target is None else target.target
    account_value = (
        observation.broker_reported_equity or observation.locally_computed_equity
    )
    current_allocation = _current_allocation(observation)
    target_allocation = (
        "Unavailable: no complete A149 target"
        if target is None
        else "100% CASH target"
        if target.target == CASH
        else (
            f"{canonical_decimal(ALLOCATION)} allocation; whole shares; "
            f"{inputs.cost_case} costs; residual cash retained"
        )
    )
    data_checks = [
        "Synthetic-only source; no market-data provider or credentials.",
        "A149 target was generated from the fixed month-end 21/252 ranking rule.",
        "The December 2023 terminal target is excluded; next-session OPEN is in-range.",
        (
            "A149 freezes a 95% cash-after-sells strategy sizing basis. The "
            "proposed synthetic diagnostic checks resulting position and total "
            "exposure against 95% of projected net equity and retains a 5% cash "
            "reserve; generic PM1 limits remain unchanged."
        ),
        (
            "Synthetic account identity, complete holdings, quote freshness, "
            "buying power, and order visibility are required."
        ),
        "No A149 recommendation, OrderPlan, provider call, or broker "
        "reconciliation is created.",
    ]
    reasons: list[str] = []
    legs: tuple[Arch149DiagnosticLegDisplay, ...] = ()
    status = "HYPOTHETICAL_ONLY"
    risk_status = "RESEARCH_ONLY_NOT_ADMITTED"
    risk_reasons: tuple[str, ...] = ()
    risk_policy = _a149_diagnostic_risk_policy(inputs)

    if inputs.input_status == "MISSING" or batch is None or target is None:
        status = "UNAVAILABLE"
        reasons.append(inputs.input_reason)
        data_checks.append("All-eight-symbol input completeness: FAIL CLOSED.")
    elif inputs.input_status == "STALE":
        status = "BLOCKED_STALE_INPUT"
        reasons.append(inputs.input_reason)
        data_checks.append("Input freshness: STALE; no rebalance legs generated.")
    elif (
        observation.account_fingerprint != synthetic_account_binding().fingerprint
        or observation.observed_account_fingerprint
        != synthetic_account_binding().fingerprint
        or not observation.coverage.account_bound
    ):
        status = "BLOCKED_ACCOUNT_UNCERTAINTY"
        reasons.append("Synthetic account binding is absent or mismatched.")
        data_checks.append("Account identity: FAIL CLOSED.")
    elif (
        observation.coverage.order_scope is not OrderCoverage.SYNTHETIC_COMPLETE
        or not observation.preview_eligible
        or any(order.pending for order in observation.orders)
    ):
        status = "BLOCKED_RECONCILIATION_UNCERTAINTY"
        reasons.append("Order visibility or account reconciliation is unresolved.")
        data_checks.append("Account/order state: FAIL CLOSED.")
    elif target.next_session is None:
        status = "BLOCKED_NO_NEXT_SESSION"
        reasons.append("No in-range next-qualified-session OPEN is available.")
        data_checks.append("Next qualified OPEN: unavailable; no lookup attempted.")
    else:
        data_checks.extend(
            (
                "All eight ordered synthetic symbol series: PASS.",
                "Synthetic account identity and portfolio completeness: PASS.",
                "Synthetic order-state visibility: COMPLETE.",
                f"Input freshness: {inputs.input_status} inside the dated scenario.",
            )
        )
        held = tuple(
            position for position in observation.positions if position.quantity > 0
        )
        if any(
            position.quantity != position.quantity.to_integral_value()
            or position.current_price is None
            or not position.supported
            for position in held
        ):
            status = "BLOCKED_UNSUPPORTED_POSITION"
            reasons.append(
                "A149 preview requires supported whole-share positions and prices."
            )
        elif len(held) > 1:
            status = "BLOCKED_MULTIPLE_HOLDINGS"
            reasons.append(
                "A149 permits one ETF or CASH; multiple holdings are unresolved."
            )
        elif target.target is None:
            status = "BLOCKED_MISSING_TARGET"
            reasons.append("A149 has no valid complete-universe target.")
        elif target.target != CASH and target.target not in UNIVERSE:
            status = "BLOCKED_UNKNOWN_TARGET"
            reasons.append("A149 target is outside its frozen eight-symbol universe.")
        elif target.target != CASH and inputs.price_for(target.target) is None:
            status = "BLOCKED_MISSING_TARGET_OPEN"
            reasons.append(
                "The target next-session OPEN is missing; no substitution used."
            )
        elif target.target != CASH and account_value is None:
            status = "BLOCKED_MISSING_ACCOUNT_VALUE"
            reasons.append("Account value is unavailable; target sizing failed closed.")
        elif target.target != CASH and observation.cash is None:
            status = "BLOCKED_MISSING_CASH"
            reasons.append(
                "Cash is unavailable; cost-aware whole-share sizing failed closed."
            )
        elif len(held) == 1 and str(held[0].symbol) == target.target:
            status = "UNCHANGED_TARGET"
            reasons.append("Target is unchanged; A149 specifies no fill.")
        elif target.target == CASH and not held:
            status = "UNCHANGED_TARGET"
            reasons.append("Portfolio is already in CASH; A149 specifies no fill.")
        else:
            built: list[Arch149DiagnosticLegDisplay] = []
            cash_after_sells = observation.cash or Decimal(0)
            buying_power_after_sells = observation.unleveraged_buying_power
            for position in held:
                price = inputs.price_for(str(position.symbol))
                if price is None:
                    status = "BLOCKED_MISSING_POSITION_OPEN"
                    reasons.append(
                        f"The {position.symbol} next-session OPEN is missing; "
                        "no sell was estimated."
                    )
                    built = []
                    break
                with localcontext(CONTEXT):
                    sell_fill = price * (Decimal(1) - risk_policy.slippage_rate)
                    net_sale_proceeds = (
                        position.quantity * sell_fill - risk_policy.estimated_commission
                    )
                    cash_after_sells += net_sale_proceeds
                    if buying_power_after_sells is not None:
                        buying_power_after_sells += net_sale_proceeds
                built.append(
                    Arch149DiagnosticLegDisplay(
                        symbol=str(position.symbol),
                        side="SELL",
                        quantity=canonical_decimal(position.quantity),
                        reference_price=canonical_decimal(price),
                        estimated_fill_price=canonical_decimal(sell_fill),
                        estimated_commission=canonical_decimal(
                            risk_policy.estimated_commission
                        ),
                        cost_case=inputs.cost_case,
                        status="HYPOTHETICAL_ONLY",
                        rationale=(
                            "Raw next-session OPEN is shown separately from the "
                            "slippage-adjusted estimated fill; sell before any BUY."
                        ),
                    )
                )
            if status == "HYPOTHETICAL_ONLY" and target.target != CASH:
                target_open = inputs.price_for(target.target)
                assert target_open is not None and account_value is not None
                with localcontext(CONTEXT):
                    buy_fill = target_open * (Decimal(1) + risk_policy.slippage_rate)
                    allocated_cash = (
                        cash_after_sells * ALLOCATION - inputs.costs.commission
                    )
                    quantity = max(
                        Decimal(0), allocated_cash / buy_fill
                    ).to_integral_value(rounding=ROUND_FLOOR)
                if quantity > 0:
                    with localcontext(CONTEXT):
                        estimated_buy_cost = (
                            quantity * buy_fill + risk_policy.estimated_commission
                        )
                    built.append(
                        Arch149DiagnosticLegDisplay(
                            symbol=target.target,
                            side="BUY",
                            quantity=canonical_decimal(quantity),
                            reference_price=canonical_decimal(target_open),
                            estimated_fill_price=canonical_decimal(buy_fill),
                            estimated_commission=canonical_decimal(
                                risk_policy.estimated_commission
                            ),
                            cost_case=inputs.cost_case,
                            status="HYPOTHETICAL_ONLY",
                            rationale=(
                                f"{canonical_decimal(ALLOCATION)} whole-share "
                                "strategy sizing basis uses cash after sell "
                                "slippage/commission, then buy "
                                "slippage and commission. Estimated only; "
                                "no fill occurs."
                            ),
                        )
                    )
                    if buying_power_after_sells is None:
                        status = "BLOCKED_UNKNOWN_UNLEVERAGED_BUYING_POWER"
                        reasons.append(
                            "Unleveraged buying power is unknown. Estimated SELL "
                            "proceeds do not establish available buying power, so "
                            "the hypothetical BUY is blocked."
                        )
                    elif estimated_buy_cost > buying_power_after_sells:
                        status = "BLOCKED_INSUFFICIENT_BUYING_POWER"
                        reasons.append(
                            "The hypothetical BUY costs "
                            f"{canonical_decimal(estimated_buy_cost)}, above "
                            "projected unleveraged buying power after the "
                            "estimated SELL of "
                            f"{canonical_decimal(buying_power_after_sells)}."
                        )
                else:
                    status = "SELL_ONLY_INSUFFICIENT_TARGET_SHARES"
                    reasons.append(
                        "The target rounds to zero after frozen costs; completed "
                        "SELL diagnostics are retained and no BUY is estimated."
                    )
            if status in {
                "HYPOTHETICAL_ONLY",
                "SELL_ONLY_INSUFFICIENT_TARGET_SHARES",
                "BLOCKED_INSUFFICIENT_BUYING_POWER",
            }:
                legs = tuple(built)
                reasons.append(
                    "Hypothetical sequence is sell-before-buy; this is not "
                    "a PM order plan."
                )

    if target is not None and target.target not in (None, CASH):
        buy_leg = next((leg for leg in legs if leg.side == "BUY"), None)
        if buy_leg is None:
            risk_status = status
            risk_reasons = (
                "A149 profile selected for synthetic diagnostics only. The "
                "95% strategy target, cost-aware whole-share sizing, and "
                "unleveraged buying-power checks do not grant strategy or "
                "execution authority.",
            )
        elif status == "BLOCKED_INSUFFICIENT_BUYING_POWER":
            risk_status = status
            risk_reasons = tuple(reasons)
        elif status == "BLOCKED_UNKNOWN_UNLEVERAGED_BUYING_POWER":
            risk_status = status
            risk_reasons = tuple(reasons)
        else:
            with localcontext(CONTEXT):
                buy_quantity = Decimal(buy_leg.quantity)
                buy_reference_price = Decimal(buy_leg.reference_price)
                buy_fill_price = Decimal(buy_leg.estimated_fill_price)
                cash_before_buy = cash_after_sells
                buy_notional_at_fill = buy_quantity * buy_fill_price
                buy_slippage_cost = buy_quantity * (
                    buy_fill_price - buy_reference_price
                )
                estimated_buy_execution_cost = (
                    buy_slippage_cost + risk_policy.estimated_commission
                )
                remaining_cash = (
                    cash_before_buy
                    - buy_notional_at_fill
                    - risk_policy.estimated_commission
                )
                # Mark at the raw next-session OPEN, below the slippage-adjusted
                # entry fill, so exposure and reserve share one conservative net
                # equity basis.
                projected_position_value = buy_quantity * buy_reference_price
                projected_net_equity = remaining_cash + projected_position_value
                projected_position_weight = (
                    projected_position_value / projected_net_equity
                    if projected_net_equity > 0
                    else Decimal(1)
                )
                projected_total_exposure = projected_position_weight
                minimum_reserve = (
                    projected_net_equity * risk_policy.minimum_cash_reserve_weight
                )
            risk_reasons = (
                "A149 diagnostic profile keeps the frozen 95% cash-after-sells "
                "strategy sizing basis separate from the proposed resulting "
                "single-position limit "
                f"{_risk_percentage_text(risk_policy.maximum_position_weight)} "
                "and total exposure limit "
                f"{_risk_percentage_text(risk_policy.maximum_total_exposure_weight)}; "
                f"minimum cash reserve {_risk_amount_text(minimum_reserve)}.",
                (
                    "Cash before BUY is "
                    f"{_risk_amount_text(cash_before_buy)}; estimated BUY "
                    "execution cost including commission is "
                    f"{_risk_amount_text(estimated_buy_execution_cost)} "
                    "(slippage "
                    f"{_risk_amount_text(buy_slippage_cost)} plus commission "
                    f"{_risk_amount_text(risk_policy.estimated_commission)}); "
                    f"remaining cash is {_risk_amount_text(remaining_cash)}."
                ),
                (
                    "Projected post-trade position and total exposure are "
                    f"{_risk_percentage_text(projected_position_weight)} and "
                    f"{_risk_percentage_text(projected_total_exposure)} of "
                    f"{_risk_amount_text(projected_net_equity)} projected net "
                    "equity. Position value uses the conservative raw "
                    "next-session OPEN: "
                    f"{_risk_amount_text(projected_position_value)}."
                ),
                (
                    "Sizing includes the synthetic next-session OPEN, frozen "
                    f"{inputs.cost_case} slippage and commission, whole-share "
                    "rounding, and projected unleveraged buying power after "
                    "sell-before-buy sequencing."
                ),
                (
                    "This synthetic risk diagnostic does not admit the A149 "
                    "strategy or authorize an executable order plan."
                ),
            )
            if (
                projected_position_weight > risk_policy.maximum_position_weight
                or projected_total_exposure > risk_policy.maximum_total_exposure_weight
            ):
                risk_status = "BLOCKED_A149_PROJECTED_EXPOSURE_LIMIT"
                status = "RISK_BLOCKED_DIAGNOSTIC"
                risk_reasons = (
                    *risk_reasons,
                    (
                        "The computed rebalance exceeds the proposed 95% "
                        "exposure ceiling. The displayed hypothetical quantity "
                        "is unchanged and remains blocked."
                    ),
                )
            elif remaining_cash < minimum_reserve:
                risk_status = "BLOCKED_A149_CASH_RESERVE"
                status = "RISK_BLOCKED_DIAGNOSTIC"
                risk_reasons = (
                    *risk_reasons,
                    (
                        "The computed rebalance leaves less than the proposed "
                        "5% cash reserve. The displayed hypothetical quantity "
                        "is unchanged and remains blocked."
                    ),
                )
            else:
                risk_status = "A149_SYNTHETIC_DIAGNOSTIC_ONLY"
    else:
        risk_status = "NO_BUY_TARGET / RESEARCH_ONLY"
    if legs and risk_status.startswith("BLOCKED_"):
        legs = tuple(
            replace(
                leg,
                status="HYPOTHETICAL_ONLY / PM_RISK_BLOCKED",
                rationale=leg.rationale + " " + "; ".join(risk_reasons),
            )
            for leg in legs
        )
        if status in {
            "HYPOTHETICAL_ONLY",
            "BLOCKED_INSUFFICIENT_BUYING_POWER",
            "BLOCKED_UNKNOWN_UNLEVERAGED_BUYING_POWER",
        }:
            status = "RISK_BLOCKED_DIAGNOSTIC"

    return Arch149PreviewDisplay(
        strategy_id=STRATEGY_ID,
        classification="EXPLORATORY_CANDIDATE_ONLY",
        evidence_status=(
            Arch149EvidenceStatus.UNADMITTED.value
            if batch is not None
            else "UNAVAILABLE"
        ),
        authority_status=Arch149AuthorityStatus.RESEARCH_SIGNAL_ONLY_NO_ORDER_AUTHORITY.value,
        source_replay_id=("NOT_AVAILABLE" if batch is None else batch.source_replay_id),
        historical_evidence_summary=(
            f"Report {_HISTORICAL_REPORT_ID} / SHA-256 {_HISTORICAL_REPORT_SHA256}. "
            + _HISTORICAL_SUMMARY
        ),
        input_source=_INPUT_SOURCE,
        input_status=inputs.input_status,
        input_as_of=(
            None
            if target is None or target.next_session is None
            else target.next_session.isoformat()
        ),
        signal_date=None if target is None else target.signal_date.isoformat(),
        next_session=None
        if target is None
        else (None if target.next_session is None else target.next_session.isoformat()),
        selected_target=selected_target,
        ranked_scores=scores,
        account_value=(
            None if account_value is None else canonical_decimal(account_value)
        ),
        current_allocation=current_allocation,
        target_allocation=target_allocation,
        status=status,
        reasons=tuple(reasons),
        data_checks=tuple(data_checks),
        risk_status=risk_status,
        risk_reasons=risk_reasons,
        legs=legs,
    )


def _current_allocation(observation: PortfolioObservation) -> str:
    equity = observation.broker_reported_equity or observation.locally_computed_equity
    if equity is None or equity <= 0 or observation.cash is None:
        return "Unknown: account value or cash unavailable"
    with localcontext(CONTEXT):
        parts = [
            f"{position.symbol} {canonical_decimal(position.market_value / equity)}"
            for position in observation.positions
            if position.market_value is not None and position.quantity > 0
        ]
        parts.append(f"CASH {canonical_decimal(observation.cash / equity)}")
    return "; ".join(parts)


def _a149_diagnostic_risk_policy(inputs: Arch149DemoInputs) -> RiskPolicy:
    """Return limits used only for the synthetic A149 diagnostic display."""
    return RiskPolicy(
        maximum_position_weight=ALLOCATION,
        maximum_total_exposure_weight=ALLOCATION,
        minimum_cash_reserve_weight=Decimal("0.05"),
        estimated_commission=inputs.costs.commission,
        slippage_bps=inputs.costs.slippage_bps,
    )


def _risk_percentage_text(value: Decimal) -> str:
    return _risk_decimal_text(value * Decimal(100)) + "%"


def _risk_amount_text(value: Decimal) -> str:
    return "$" + _risk_decimal_text(value)


def _risk_decimal_text(value: Decimal) -> str:
    return format(value, ".4f").rstrip("0").rstrip(".")


def _preview_audit_record(preview: Arch149PreviewDisplay) -> dict[str, object]:
    return {
        "strategy_id": preview.strategy_id,
        "classification": preview.classification,
        "evidence_status": preview.evidence_status,
        "authority_status": preview.authority_status,
        "source_replay_id": preview.source_replay_id,
        "input_source": preview.input_source,
        "input_status": preview.input_status,
        "signal_date": preview.signal_date,
        "next_session": preview.next_session,
        "selected_target": preview.selected_target,
        "ranked_scores": [list(item) for item in preview.ranked_scores],
        "status": preview.status,
        "reasons": list(preview.reasons),
        "risk_status": preview.risk_status,
        "risk_reasons": list(preview.risk_reasons),
        "order_authority": preview.order_authority,
        "performance_evidence_available": preview.performance_evidence_available,
        "legs": [
            {
                "symbol": item.symbol,
                "side": item.side,
                "quantity": item.quantity,
                "reference_price": item.reference_price,
                "estimated_fill_price": item.estimated_fill_price,
                "estimated_commission": item.estimated_commission,
                "cost_case": item.cost_case,
                "status": item.status,
                "rationale": item.rationale,
            }
            for item in preview.legs
        ],
    }


def build_arch149_demo_service(
    *,
    state_root: str | Path,
    scenario: Arch149DemoScenario | str = Arch149DemoScenario.SWITCH,
    costs: Costs = BASE_COSTS,
    research_interval: float = 0.0,
) -> PortfolioManagerApplicationService:
    """Build the A149-first synthetic desktop with isolated external state."""
    inputs = build_arch149_demo_inputs(scenario, costs=costs)
    binding = synthetic_account_binding()
    store = PortfolioManagerStore(state_root, binding.fingerprint)
    source = Arch149DemoObservationSource(inputs)
    pipeline = Arch149DemoPipeline(
        inputs,
        account_binding=binding,
    )
    return PortfolioManagerApplicationService(
        account_binding=binding,
        state_root=state_root,
        observation_source=source,
        pipeline=pipeline,
        research_interval=research_interval,
        state_store=store,
    )
