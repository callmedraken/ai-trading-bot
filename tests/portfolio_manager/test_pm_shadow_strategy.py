from __future__ import annotations

import hashlib
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Context, Decimal, localcontext
from zoneinfo import ZoneInfo

import pytest

from trading_bot.domain import Bar, Symbol
from trading_bot.experiments import arch149_monthly_defensive_rotation as a149
from trading_bot.portfolio_manager import operational_market_inputs as omi
from trading_bot.portfolio_manager import pm_shadow_strategy as pss
from trading_bot.portfolio_manager.application_service import (
    PipelineEvaluation,
    _research_view_from_payload,
    _risk_summary,
)
from trading_bot.portfolio_manager.decision import MarketQuote
from trading_bot.portfolio_manager.models import (
    AccountBinding,
    ObservationCondition,
    ObservationCoverage,
    ObservationProvenance,
    OrderCoverage,
    PortfolioObservation,
    PositionObservation,
    PositionType,
)
from trading_bot.portfolio_manager.operational_composition import (
    research_lineage_display,
)
from trading_bot.portfolio_manager.planning import PreviewSide
from trading_bot.portfolio_manager.risk import RiskDisposition, RiskPolicy
from trading_bot.portfolio_manager.shadow_preview import (
    SHADOW_ATTESTED_CAVEATS,
    ShadowPortfolioSnapshot,
    ShadowPreviewError,
    adopt_shadow_observation,
    q6_accepted_account_scope_attestation,
)

_NY = ZoneInfo("America/New_York")


def _make_dual_basis_packet_and_admission(
    *,
    valuation_session: date,
    as_of_utc: datetime,
    slopes_by_symbol: dict[str, Decimal],
    raw_close_by_symbol: dict[str, Decimal] | None = None,
    tail_override_last_21: dict[str, Decimal] | None = None,
    universe: tuple[str, ...] = omi.OPERATIONAL_UNIVERSE,
) -> tuple[omi.OperationalMarketInputAdmission, omi.OperationalDualBasisPacket]:
    scope = omi.resolve_operational_market_input_scope(
        valuation_session=valuation_session,
        as_of_utc=as_of_utc,
    )
    sessions = scope.expected_signal_sessions
    signal_idx = sessions.index(scope.signal_date)
    signal_series_list: list[omi.OperationalSymbolSeries] = []
    exec_series_list: list[omi.OperationalSymbolSeries] = []

    for sym_idx, sym in enumerate(universe):
        slope = slopes_by_symbol[sym]
        base = Decimal("100.00") + Decimal(sym_idx * 5)
        sig_bars: list[omi.OperationalDailyBar] = []
        for idx, sess in enumerate(sessions):
            ts_utc = datetime(
                sess.year, sess.month, sess.day, 0, 0, tzinfo=_NY
            ).astimezone(UTC)
            close = (base + Decimal(idx) * slope).quantize(Decimal("0.01"))
            if (
                tail_override_last_21 is not None
                and sym in tail_override_last_21
                and idx > signal_idx - a149.SIGNAL_LOOKBACK
            ):
                # Mutate bars strictly AFTER (signal_idx - 21) to prove 12-1m parity.
                close = tail_override_last_21[sym]
            sig_bars.append(
                omi.OperationalDailyBar(
                    symbol=sym,
                    session_date=sess,
                    timestamp=ts_utc,
                    open=close,
                    high=close + Decimal("0.50"),
                    low=close - Decimal("0.50"),
                    close=close,
                    volume=1_000_000 + idx,
                )
            )
        signal_series_list.append(
            omi.OperationalSymbolSeries(
                symbol=sym,
                price_basis=omi.OPERATIONAL_SIGNAL_PRICE_BASIS,
                bars=tuple(sig_bars),
            )
        )

        val_ts = datetime(
            valuation_session.year,
            valuation_session.month,
            valuation_session.day,
            0,
            0,
            tzinfo=_NY,
        ).astimezone(UTC)
        raw_close = (
            raw_close_by_symbol[sym]
            if raw_close_by_symbol is not None and sym in raw_close_by_symbol
            else (Decimal("200.00") + Decimal(sym_idx * 20))
        )
        exec_series_list.append(
            omi.OperationalSymbolSeries(
                symbol=sym,
                price_basis=omi.OPERATIONAL_EXECUTION_PRICE_BASIS,
                bars=(
                    omi.OperationalDailyBar(
                        symbol=sym,
                        session_date=valuation_session,
                        timestamp=val_ts,
                        open=raw_close,
                        high=raw_close + Decimal("1.00"),
                        low=raw_close - Decimal("1.00"),
                        close=raw_close,
                        volume=2_000_000,
                    ),
                ),
            )
        )

    sig_tuple = tuple(signal_series_list)
    exe_tuple = tuple(exec_series_list)
    sig_id = omi._derive_dataset_identity(omi.OPERATIONAL_SIGNAL_PRICE_BASIS, sig_tuple)
    exe_id = omi._derive_dataset_identity(
        omi.OPERATIONAL_EXECUTION_PRICE_BASIS, exe_tuple
    )
    sig_sha = hashlib.sha256(sig_id.encode("utf-8")).hexdigest()
    exe_sha = hashlib.sha256(exe_id.encode("utf-8")).hexdigest()
    man_id = omi._derive_uuid5(
        "test-manifest", (valuation_session.isoformat(), sig_id, exe_id)
    )
    man_sha = hashlib.sha256(man_id.encode("utf-8")).hexdigest()
    pkt_id = omi._derive_packet_identity(
        scope=scope,
        manifest_identity=man_id,
        signal_dataset_identity=sig_id,
        execution_dataset_identity=exe_id,
        universe=universe,
    )
    packet = omi.OperationalDualBasisPacket(
        packet_identity=pkt_id,
        manifest_identity=man_id,
        scope=scope,
        signal_bars=sig_tuple,
        execution_bars=exe_tuple,
        signal_dataset_identity=sig_id,
        signal_dataset_sha256=sig_sha,
        execution_dataset_identity=exe_id,
        execution_dataset_sha256=exe_sha,
        manifest_sha256=man_sha,
    )
    admission = omi.OperationalMarketInputAdmission(
        shadow_market_inputs_admitted=True,
        valuation_session=scope.valuation_session,
        signal_date=scope.signal_date,
        as_of_utc=as_of_utc,
        signal_dataset_identity=sig_id,
        signal_dataset_sha256=sig_sha,
        execution_dataset_identity=exe_id,
        execution_dataset_sha256=exe_sha,
        manifest_identity=man_id,
        manifest_sha256=man_sha,
        packet_identity=pkt_id,
    )
    return admission, packet


def _make_q6_shadow_snapshot(
    *,
    observed_at: datetime,
    cash: Decimal,
    positions: tuple[PositionObservation, ...] = (),
) -> ShadowPortfolioSnapshot:
    att = q6_accepted_account_scope_attestation()
    binding = AccountBinding(att.account_fingerprint)
    pos_value = sum(
        (pos.quantity * pos.current_price for pos in positions if pos.current_price),
        Decimal("0"),
    )
    equity = cash + pos_value
    obs = PortfolioObservation(
        observed_at=observed_at,
        account_fingerprint=att.account_fingerprint,
        observed_account_fingerprint=att.account_fingerprint,
        broker_reported_equity=equity,
        broker_reported_position_value=pos_value,
        cash=cash,
        buying_power=cash,
        unleveraged_buying_power=cash,
        positions=positions,
        orders=(),
        coverage=ObservationCoverage(
            account_bound=True,
            portfolio_complete=True,
            positions_complete=True,
            quotes_complete=True,
            pagination_complete=True,
            order_scope=OrderCoverage.ROBINHOOD_ACCOUNT_SCOPE_UNQUALIFIED,
        ),
        provenance=ObservationProvenance.ROBINHOOD_READ_ONLY,
    )
    return adopt_shadow_observation(
        obs,
        binding,
        attestation=att,
        as_of=observed_at,
    )


def _to_a149_bar_series(
    packet: omi.OperationalDualBasisPacket,
) -> tuple[tuple[Bar, ...], ...]:
    return tuple(
        tuple(
            Bar(
                symbol=Symbol(series.symbol),
                timestamp=b.timestamp,
                open=b.open,
                high=b.high,
                low=b.low,
                close=b.close,
                volume=b.volume,
            )
            for b in series.bars
        )
        for series in packet.signal_bars
    )


def test_signal_parity_with_arch149_etf_selected_and_cash_cases() -> None:
    valuation = date(2026, 12, 7)
    as_of = datetime(2026, 12, 7, 21, 1, 0, tzinfo=UTC)

    # 1. ETF-selected case with deliberate post-(signal_idx - 21) price collapse
    #    on QQQ to prove exact 12-1m (RANK_LOOKBACK=252, SIGNAL_LOOKBACK=21) parity.
    slopes_etf = {
        "SPY": Decimal("0.10"),
        "QQQ": Decimal("0.35"),
        "IWM": Decimal("0.05"),
        "EFA": Decimal("0.02"),
        "EEM": Decimal("-0.03"),
        "TLT": Decimal("0.01"),
        "GLD": Decimal("0.15"),
        "PDBC": Decimal("-0.05"),
    }
    _, pkt_etf = _make_dual_basis_packet_and_admission(
        valuation_session=valuation,
        as_of_utc=as_of,
        slopes_by_symbol=slopes_etf,
        tail_override_last_21={"QQQ": Decimal("10.00")},
    )
    shadow_sig = pss.compute_a149_shadow_signal(pkt_etf)

    # Run reference experiments/arch149_monthly_defensive_rotation._signals directly.
    a149_series = _to_a149_bar_series(pkt_etf)
    with localcontext(a149.DECIMAL_CONTEXT):
        ref_signals = a149._signals(
            a149_series,
            signal_start=pkt_etf.scope.signal_date,
            action_end=date(2027, 1, 1),
        )
    ref = next(s for s in ref_signals if s.signal_date == pkt_etf.scope.signal_date)
    assert shadow_sig.target_symbol == "QQQ" == ref.target
    assert shadow_sig.ranked_scores == ref.ranked_scores
    assert shadow_sig.signal_date == pkt_etf.scope.signal_date
    assert shadow_sig.valuation_session == valuation

    # 2. CASH case (all 8 symbols negative momentum).
    slopes_cash = {sym: Decimal("-0.10") for sym in omi.OPERATIONAL_UNIVERSE}
    _, pkt_cash = _make_dual_basis_packet_and_admission(
        valuation_session=valuation,
        as_of_utc=as_of,
        slopes_by_symbol=slopes_cash,
    )
    shadow_cash = pss.compute_a149_shadow_signal(pkt_cash)
    a149_cash_series = _to_a149_bar_series(pkt_cash)
    with localcontext(a149.DECIMAL_CONTEXT):
        ref_cash_signals = a149._signals(
            a149_cash_series,
            signal_start=pkt_cash.scope.signal_date,
            action_end=date(2027, 1, 1),
        )
    ref_cash = next(
        s for s in ref_cash_signals if s.signal_date == pkt_cash.scope.signal_date
    )
    assert shadow_cash.target_symbol == "CASH" == ref_cash.target
    assert shadow_cash.ranked_scores == ref_cash.ranked_scores


def test_confirmed_candidate_reference_invariants() -> None:
    ref = pss.q2_confirmed_a149_reference()
    assert ref.pair_identity == "e415b7ad-16e1-5e13-a58c-3cef6ee0ca80"
    assert ref.classification == "CONFIRMATION_CANDIDATE_ONLY"
    assert (
        ref.warmup_dataset_sha256
        == "db8fa02afde0651c59bc04da798308400c8438d62ced4d2f6b65cd1acfd1a176"
    )
    assert (
        ref.warmup_manifest_sha256
        == "6d3b7b5e37c0c58aec9a31fd0cc981cddee7ce6ae162a784b840ffb3b52328c2"
    )
    assert (
        ref.confirmation_dataset_sha256
        == "068f9d969cda4271a7732e2a02d93ebcf4698eb748e19c070e12875b7af535d6"
    )
    assert (
        ref.confirmation_manifest_sha256
        == "661dc836eb9f6c02704ba7bfb4123737fc3d661427a9f3a06351c196767c51cc"
    )
    assert ref.live_trading_approved is False

    with pytest.raises(pss.ShadowStrategyError, match="live trading"):
        pss.ConfirmedCandidateReference(
            pair_identity=ref.pair_identity,
            classification=ref.classification,
            warmup_dataset_sha256=ref.warmup_dataset_sha256,
            warmup_manifest_sha256=ref.warmup_manifest_sha256,
            confirmation_dataset_sha256=ref.confirmation_dataset_sha256,
            confirmation_manifest_sha256=ref.confirmation_manifest_sha256,
            live_trading_approved=True,
        )
    with pytest.raises(pss.ShadowStrategyError, match="classification"):
        pss.ConfirmedCandidateReference(
            pair_identity=ref.pair_identity,
            classification="LIVE_APPROVED",
            warmup_dataset_sha256=ref.warmup_dataset_sha256,
            warmup_manifest_sha256=ref.warmup_manifest_sha256,
            confirmation_dataset_sha256=ref.confirmation_dataset_sha256,
            confirmation_manifest_sha256=ref.confirmation_manifest_sha256,
        )


def test_q6_cash_only_buy_preview_and_lineage_display_compatibility() -> None:
    valuation = date(2026, 12, 7)
    close_utc = datetime(2026, 12, 7, 21, 0, 0, tzinfo=UTC)
    observed_at = datetime(2026, 12, 7, 21, 1, 0, tzinfo=UTC)
    decision_at = datetime(2026, 12, 7, 21, 2, 0, tzinfo=UTC)

    slopes = {sym: Decimal("0.01") for sym in omi.OPERATIONAL_UNIVERSE}
    slopes["GLD"] = Decimal("0.40")
    raw_closes = {sym: Decimal("250.00") for sym in omi.OPERATIONAL_UNIVERSE}
    raw_closes["GLD"] = Decimal("240.00")

    admission, packet = _make_dual_basis_packet_and_admission(
        valuation_session=valuation,
        as_of_utc=observed_at,
        slopes_by_symbol=slopes,
        raw_close_by_symbol=raw_closes,
    )
    snapshot = _make_q6_shadow_snapshot(
        observed_at=observed_at,
        cash=Decimal("10000.00"),
    )
    ref = pss.q2_confirmed_a149_reference()
    pipeline = pss.A149ShadowStrategyPipeline(packet, admission, ref)

    preview, lineage = pipeline.preview(snapshot, decision_at=decision_at)
    preview2, lineage2 = pipeline(snapshot, decision_at=decision_at)
    assert preview == preview2
    assert lineage == lineage2

    # Disarmed shadow invariants.
    assert preview.shadow_only is True
    assert preview.preview_only is True
    assert preview.dispatch_authorized is False
    assert preview.order_plan.preview_only is True
    assert preview.order_plan.dispatch_authorized is False

    # Cash=10000, default max_position_weight=0.25 -> $2500 / $240 = 10 shares GLD.
    assert len(preview.order_plan.legs) == 1
    leg = preview.order_plan.legs[0]
    assert leg.symbol == Symbol("GLD")
    assert leg.side is PreviewSide.BUY
    assert leg.quantity == Decimal("10")
    assert leg.reference_price == Decimal("240.00")
    assert leg.dispatch_authorized is False
    assert not preview.order_plan.blocked
    assert (
        sum(
            e.disposition is RiskDisposition.PREVIEW_APPROVED
            for e in preview.evaluations
        )
        == 1
    )
    assert (
        sum(e.disposition is RiskDisposition.NO_ORDER for e in preview.evaluations) == 7
    )

    # Lineage invariants & operational_composition.research_lineage_display compat.
    assert lineage.status == "SHADOW_PREVIEW_CANDIDATE_ONLY"
    assert lineage.source_kind == "PRACTICAL_ALPACA_DUAL_BASIS_SHADOW"
    assert lineage.order_authority is False
    assert lineage.production_status == "SHADOW_PREVIEW_ONLY_NO_LIVE_AUTHORITY"
    assert lineage.target_symbol == "GLD"
    assert lineage.signal_date == "2026-11-30"
    assert lineage.effective_session == "2026-12-07"
    assert lineage.market_input_binding_id == admission.manifest_identity
    assert lineage.shadow_preview_id == preview.preview_id
    assert lineage.confirmation_report_id == ref.pair_identity
    assert lineage.confirmation_classification == "CONFIRMATION_CANDIDATE_ONLY"

    for payload in (
        lineage,
        lineage.to_dict(),
        {"research_lineage": lineage.to_dict()},
    ):
        display = research_lineage_display(payload)
        assert display is not None
        assert display.status == "SHADOW_PREVIEW_CANDIDATE_ONLY"
        assert display.order_authority is False
        assert display.production_status == "SHADOW_PREVIEW_ONLY_NO_LIVE_AUTHORITY"
        assert display.target_symbol == "GLD"
        assert display.signal_date == "2026-11-30"
        assert display.effective_session == "2026-12-07"
        assert display.market_input_binding_id == admission.manifest_identity
        assert display.confirmation_report_id == ref.pair_identity
        assert display.confirmation_classification == "CONFIRMATION_CANDIDATE_ONLY"
        assert len(display.ranked_scores) == 8

    # Verify quote timestamps match valuation_session close (16:00 EST = 21:00 UTC).
    assert close_utc == datetime(2026, 12, 7, 21, 0, 0, tzinfo=UTC)


def test_holding_target_etf_holds_and_holding_non_target_rebalances() -> None:
    valuation = date(2026, 12, 7)
    close_utc = datetime(2026, 12, 7, 21, 0, 0, tzinfo=UTC)
    observed_at = datetime(2026, 12, 7, 21, 1, 0, tzinfo=UTC)
    decision_at = datetime(2026, 12, 7, 21, 2, 0, tzinfo=UTC)

    slopes = {sym: Decimal("0.01") for sym in omi.OPERATIONAL_UNIVERSE}
    slopes["SPY"] = Decimal("0.50")
    raw_closes = {sym: Decimal("200.00") for sym in omi.OPERATIONAL_UNIVERSE}
    admission, packet = _make_dual_basis_packet_and_admission(
        valuation_session=valuation,
        as_of_utc=observed_at,
        slopes_by_symbol=slopes,
        raw_close_by_symbol=raw_closes,
    )
    ref = pss.q2_confirmed_a149_reference()

    # 1. Already holding target ETF (SPY) -> HOLD (zero order legs).
    snap_hold = _make_q6_shadow_snapshot(
        observed_at=observed_at,
        cash=Decimal("8000.00"),
        positions=(
            PositionObservation(
                symbol=Symbol("SPY"),
                quantity=Decimal("10"),
                available_to_sell=Decimal("10"),
                average_cost=Decimal("190.00"),
                current_price=Decimal("200.00"),
                price_observed_at=close_utc,
                supported=True,
                position_type=PositionType.LONG,
            ),
        ),
    )
    preview_hold, lineage_hold = pss.build_a149_shadow_preview(
        shadow_snapshot=snap_hold,
        packet=packet,
        admission=admission,
        confirmed_candidate=ref,
        decision_at=decision_at,
    )
    assert lineage_hold.target_symbol == "SPY"
    assert preview_hold.order_plan.legs == ()
    assert not preview_hold.order_plan.blocked

    # 2. Holding non-target ETF (QQQ) -> SELL QQQ + BUY SPY with dependency.
    snap_rot = _make_q6_shadow_snapshot(
        observed_at=observed_at,
        cash=Decimal("8000.00"),
        positions=(
            PositionObservation(
                symbol=Symbol("QQQ"),
                quantity=Decimal("10"),
                available_to_sell=Decimal("10"),
                average_cost=Decimal("195.00"),
                current_price=Decimal("200.00"),
                price_observed_at=close_utc,
                supported=True,
                position_type=PositionType.LONG,
            ),
        ),
    )
    preview_rot, _ = pss.build_a149_shadow_preview(
        shadow_snapshot=snap_rot,
        packet=packet,
        admission=admission,
        confirmed_candidate=ref,
        decision_at=decision_at,
    )
    assert preview_rot.dispatch_authorized is False
    assert preview_rot.order_plan.sell_before_buy_dependency is True
    assert len(preview_rot.order_plan.legs) == 2
    sell_leg, buy_leg = preview_rot.order_plan.legs
    assert sell_leg.symbol == Symbol("QQQ") and sell_leg.side is PreviewSide.SELL
    assert buy_leg.symbol == Symbol("SPY") and buy_leg.side is PreviewSide.BUY
    assert buy_leg.depends_on == (sell_leg.leg_id,)

    # 3. CASH target on cash-only account -> HOLD all 8 ETFs.
    slopes_cash = {sym: Decimal("-0.05") for sym in omi.OPERATIONAL_UNIVERSE}
    adm_cash, pkt_cash = _make_dual_basis_packet_and_admission(
        valuation_session=valuation,
        as_of_utc=observed_at,
        slopes_by_symbol=slopes_cash,
        raw_close_by_symbol=raw_closes,
    )
    snap_cash = _make_q6_shadow_snapshot(
        observed_at=observed_at,
        cash=Decimal("10000.00"),
    )
    preview_cash, lineage_cash = pss.build_a149_shadow_preview(
        shadow_snapshot=snap_cash,
        packet=pkt_cash,
        admission=adm_cash,
        confirmed_candidate=ref,
        decision_at=decision_at,
    )
    assert lineage_cash.target_symbol == "CASH"
    assert preview_cash.order_plan.legs == ()
    assert not preview_cash.order_plan.blocked


def test_fail_closed_rejections_mismatch_stale_and_non_shadow() -> None:
    valuation = date(2026, 12, 7)
    observed_at = datetime(2026, 12, 7, 21, 1, 0, tzinfo=UTC)
    decision_at = datetime(2026, 12, 7, 21, 2, 0, tzinfo=UTC)
    slopes = {sym: Decimal("0.05") for sym in omi.OPERATIONAL_UNIVERSE}
    admission, packet = _make_dual_basis_packet_and_admission(
        valuation_session=valuation,
        as_of_utc=observed_at,
        slopes_by_symbol=slopes,
    )
    snapshot = _make_q6_shadow_snapshot(
        observed_at=observed_at,
        cash=Decimal("10000.00"),
    )
    ref = pss.q2_confirmed_a149_reference()

    # 1. Mismatched packet / admission fails closed.
    bad_admission = replace(
        admission,
        manifest_sha256="f" * 64,
    )
    with pytest.raises(pss.ShadowStrategyError, match="does not match"):
        pss.build_a149_shadow_preview(
            shadow_snapshot=snapshot,
            packet=packet,
            admission=bad_admission,
            confirmed_candidate=ref,
            decision_at=decision_at,
        )

    # 2. Stale decision_at (> 5 minutes after observation) fails closed.
    with pytest.raises(pss.ShadowStrategyError, match="stale"):
        pss.build_a149_shadow_preview(
            shadow_snapshot=snapshot,
            packet=packet,
            admission=admission,
            confirmed_candidate=ref,
            decision_at=observed_at + timedelta(minutes=10),
            policy=RiskPolicy(),
        )

    # 3. decision_at before valuation_session close fails closed.
    with pytest.raises(pss.ShadowStrategyError, match="precedes valuation_session"):
        pss.build_a149_shadow_preview(
            shadow_snapshot=snapshot,
            packet=packet,
            admission=admission,
            confirmed_candidate=ref,
            decision_at=datetime(2026, 12, 7, 20, 59, 0, tzinfo=UTC),
        )

    # 4. Non-shadow snapshot (raw PortfolioObservation) fails closed.
    with pytest.raises(pss.ShadowStrategyError, match="ShadowPortfolioSnapshot"):
        pss.build_a149_shadow_preview(
            shadow_snapshot=snapshot.observation,  # type: ignore[arg-type]
            packet=packet,
            admission=admission,
            confirmed_candidate=ref,
            decision_at=decision_at,
        )


def test_a149_shadow_evaluation_pipeline_presentation_and_determinism() -> None:
    valuation = date(2026, 12, 7)
    observed_at = datetime(2026, 12, 7, 21, 1, 0, tzinfo=UTC)
    decision_at = datetime(2026, 12, 7, 21, 2, 0, tzinfo=UTC)

    slopes = {sym: Decimal("0.01") for sym in omi.OPERATIONAL_UNIVERSE}
    slopes["GLD"] = Decimal("0.40")
    raw_closes = {sym: Decimal("250.00") for sym in omi.OPERATIONAL_UNIVERSE}
    raw_closes["GLD"] = Decimal("240.00")

    admission, packet = _make_dual_basis_packet_and_admission(
        valuation_session=valuation,
        as_of_utc=observed_at,
        slopes_by_symbol=slopes,
        raw_close_by_symbol=raw_closes,
    )
    snapshot = _make_q6_shadow_snapshot(
        observed_at=observed_at,
        cash=Decimal("10000.00"),
    )
    att = q6_accepted_account_scope_attestation()
    binding = AccountBinding(att.account_fingerprint)
    strategy_pipeline = pss.A149ShadowStrategyPipeline(packet, admission)
    eval_pipeline = pss.A149ShadowEvaluationPipeline(
        strategy_pipeline,
        account_binding=binding,
    )
    assert eval_pipeline.shadow_pipeline is strategy_pipeline
    assert eval_pipeline.account_binding == binding
    assert eval_pipeline.attestation == att

    evaluation = eval_pipeline(snapshot.observation, decision_at=decision_at)
    assert isinstance(evaluation, PipelineEvaluation)
    assert evaluation.reconciliation_request is None

    presentation = evaluation.presentation
    assert presentation.portfolio_snapshot_id == snapshot.observation.snapshot_id
    assert presentation.strategy_id == a149.STRATEGY_ID
    assert presentation.strategy_version == pss.SHADOW_STRATEGY_VERSION
    assert presentation.decision_at == decision_at
    assert presentation.arch149_preview is None
    assert "SHADOW_PREVIEW_ONLY: no live or paper order authority." in (
        presentation.diagnostics
    )
    for caveat in SHADOW_ATTESTED_CAVEATS:
        assert caveat in presentation.diagnostics

    assert len(presentation.decisions) == len(omi.OPERATIONAL_UNIVERSE)
    by_symbol = {item.symbol: item for item in presentation.decisions}
    assert by_symbol["GLD"].action == "BUY"
    assert by_symbol["GLD"].target_quantity is not None
    assert Decimal(by_symbol["GLD"].target_quantity) == Decimal("10")
    assert by_symbol["GLD"].risk_status == "PREVIEW_ONLY"
    for caveat in SHADOW_ATTESTED_CAVEATS:
        assert caveat in by_symbol["GLD"].provider_diagnostics
    for sym in omi.OPERATIONAL_UNIVERSE:
        assert by_symbol[sym].risk_status in {"PREVIEW_ONLY", "BLOCKED", "NO_ORDER"}
        if sym != "GLD":
            assert by_symbol[sym].action == "HOLD"
            assert by_symbol[sym].target_quantity is None
            assert by_symbol[sym].risk_status == "NO_ORDER"

    assert len(presentation.preview_legs) == 1
    leg_display = presentation.preview_legs[0]
    assert leg_display.symbol == "GLD"
    assert leg_display.side == "BUY"
    assert Decimal(leg_display.quantity) == Decimal("10")
    assert leg_display.reference_price is not None
    assert Decimal(leg_display.reference_price) == Decimal("240")
    assert leg_display.status == "PREVIEW_ONLY"

    risk_summary = _risk_summary(presentation)
    assert risk_summary.approved == 1
    assert risk_summary.blocked == 0
    assert risk_summary.unavailable == 0

    research_view = _research_view_from_payload(evaluation.audit_payload, presentation)
    assert research_view is not None
    assert research_view.provider_id == pss.SHADOW_SOURCE_KIND
    assert research_view.provider_version == pss.SHADOW_STRATEGY_VERSION
    assert research_view.evidence_available is True
    assert len(research_view.symbols) == 8
    assert research_view.snapshot_id == str(presentation.research_input_id)
    assert research_view.lineage is not None
    assert research_view.lineage.strategy_id == a149.STRATEGY_ID
    assert research_view.lineage.target_symbol == "GLD"
    assert (
        research_view.lineage.confirmation_classification
        == pss.CONFIRMATION_CLASSIFICATION_REQUIRED
    )
    assert research_view.lineage.order_authority is False
    assert research_lineage_display(evaluation) == research_view.lineage

    shadow_meta = evaluation.audit_payload["shadow_preview"]
    assert isinstance(shadow_meta, dict)
    assert shadow_meta["shadow_only"] is True
    assert shadow_meta["preview_only"] is True
    assert shadow_meta["dispatch_authorized"] is False
    assert shadow_meta["attested_scope_caveats"] == list(SHADOW_ATTESTED_CAVEATS)

    # Repeated call at a slightly later decision_at yields identical semantic_inputs.
    evaluation2 = eval_pipeline(
        snapshot.observation, decision_at=decision_at + timedelta(seconds=45)
    )
    assert evaluation2.semantic_inputs == evaluation.semantic_inputs
    assert "decision_at" not in evaluation.semantic_inputs

    # Blocked leg coverage: held non-target with available_to_sell=0 triggers BLOCKED.
    close_utc = datetime(2026, 12, 7, 21, 0, 0, tzinfo=UTC)
    blocked_snap = _make_q6_shadow_snapshot(
        observed_at=observed_at,
        cash=Decimal("8000.00"),
        positions=(
            PositionObservation(
                symbol=Symbol("QQQ"),
                quantity=Decimal("10"),
                available_to_sell=Decimal("0"),
                average_cost=Decimal("200.00"),
                current_price=Decimal("250.00"),
                price_observed_at=close_utc,
                supported=True,
                position_type=PositionType.LONG,
            ),
        ),
    )
    blocked_eval = eval_pipeline(blocked_snap.observation, decision_at=decision_at)
    blocked_summary = _risk_summary(blocked_eval.presentation)
    assert blocked_summary.blocked == 2
    assert blocked_summary.approved == 0
    assert {leg.status for leg in blocked_eval.presentation.preview_legs} == {"BLOCKED"}


def test_compute_balanced_top3_shadow_allocation_counts_and_context() -> None:
    valuation = date(2026, 12, 7)
    as_of = datetime(2026, 12, 7, 21, 1, 0, tzinfo=UTC)

    cases: list[tuple[int, int, Decimal]] = [
        (0, 0, Decimal("1")),
        (1, 1, Decimal("0.75")),
        (2, 2, Decimal("0.50")),
        (3, 3, Decimal("0.25")),
        (6, 3, Decimal("0.25")),
    ]
    ranked_positive_order = ("QQQ", "GLD", "SPY", "IWM", "EFA", "TLT", "EEM", "PDBC")

    for positive_count, expected_count, expected_cash in cases:
        slopes = {sym: Decimal("-0.05") for sym in omi.OPERATIONAL_UNIVERSE}
        for rank_idx, sym in enumerate(ranked_positive_order[:positive_count]):
            slopes[sym] = Decimal("0.80") - Decimal(rank_idx) * Decimal("0.10")
        _, packet = _make_dual_basis_packet_and_admission(
            valuation_session=valuation,
            as_of_utc=as_of,
            slopes_by_symbol=slopes,
        )
        # Verify ambient Decimal context independence.
        with localcontext(Context(prec=4)):
            alloc = pss.compute_balanced_top3_shadow_allocation(packet)
        expected_syms = tuple(
            sym for sym, score in alloc.ranked_scores if score > Decimal("0")
        )[:expected_count]
        assert alloc.strategy_id == pss.BALANCED_TOP3_STRATEGY_ID
        assert alloc.evidence_status == pss.BALANCED_TOP3_EVIDENCE_STATUS
        assert alloc.live_trading_approved is False
        assert len(alloc.selected_targets) == expected_count
        assert tuple(sym for sym, _ in alloc.selected_targets) == expected_syms
        assert all(w == Decimal("0.25") for _, w in alloc.selected_targets)
        assert alloc.cash_weight == expected_cash
        assert sum((w for _, w in alloc.selected_targets), Decimal("0")) <= Decimal(
            "0.75"
        )
        assert alloc.cash_weight >= Decimal("0.25")
        assert alloc.benchmark_symbol == "SPY"
        score_map = dict(alloc.ranked_scores)
        assert alloc.benchmark_momentum_score == score_map["SPY"]
        if alloc.selected_targets:
            with localcontext(pss._FIXED_DECIMAL_CONTEXT):
                expected_avg = sum(
                    (score_map[sym] for sym, _ in alloc.selected_targets),
                    Decimal("0"),
                ) / Decimal(len(alloc.selected_targets))
                expected_rel = expected_avg - score_map["SPY"]
        else:
            expected_avg = Decimal("0")
            with localcontext(pss._FIXED_DECIMAL_CONTEXT):
                expected_rel = expected_avg - score_map["SPY"]
        assert alloc.selected_average_momentum == expected_avg
        assert alloc.relative_momentum_vs_benchmark == expected_rel

    # Fail-closed bounds on max_positions and allocation invariants.
    _, pkt = _make_dual_basis_packet_and_admission(
        valuation_session=valuation,
        as_of_utc=as_of,
        slopes_by_symbol={sym: Decimal("0.10") for sym in omi.OPERATIONAL_UNIVERSE},
    )
    with pytest.raises(pss.ShadowStrategyError, match="max_positions"):
        pss.compute_balanced_top3_shadow_allocation(pkt, max_positions=0)
    with pytest.raises(pss.ShadowStrategyError, match="max_positions"):
        pss.compute_balanced_top3_shadow_allocation(pkt, max_positions=9)
    with pytest.raises(pss.ShadowStrategyError, match="max_positions"):
        pss.compute_balanced_top3_shadow_allocation(pkt, max_positions=True)  # type: ignore[arg-type]

    sample = pss.compute_balanced_top3_shadow_allocation(pkt)
    with pytest.raises(pss.ShadowStrategyError, match="live trading"):
        pss.BalancedShadowAllocation(
            allocation_identity=sample.allocation_identity,
            strategy_id=sample.strategy_id,
            evidence_status=sample.evidence_status,
            signal_date=sample.signal_date,
            valuation_session=sample.valuation_session,
            selected_targets=sample.selected_targets,
            cash_weight=sample.cash_weight,
            ranked_scores=sample.ranked_scores,
            signal_dataset_sha256=sample.signal_dataset_sha256,
            live_trading_approved=True,
        )
    with pytest.raises(pss.ShadowStrategyError, match="0.25"):
        pss.BalancedShadowAllocation(
            allocation_identity=sample.allocation_identity,
            strategy_id=sample.strategy_id,
            evidence_status=sample.evidence_status,
            signal_date=sample.signal_date,
            valuation_session=sample.valuation_session,
            selected_targets=(("SPY", Decimal("0.30")),),
            cash_weight=Decimal("0.70"),
            ranked_scores=sample.ranked_scores,
            signal_dataset_sha256=sample.signal_dataset_sha256,
        )


def test_build_balanced_top3_shadow_preview_q6_and_rebalance() -> None:
    valuation = date(2026, 12, 7)
    close_utc = datetime(2026, 12, 7, 21, 0, 0, tzinfo=UTC)
    observed_at = datetime(2026, 12, 7, 21, 1, 0, tzinfo=UTC)
    decision_at = datetime(2026, 12, 7, 21, 2, 0, tzinfo=UTC)

    # 6 positive ETFs -> top 3 (QQQ, GLD, SPY) selected at 25% each.
    slopes = {
        "SPY": Decimal("0.20"),
        "QQQ": Decimal("0.40"),
        "IWM": Decimal("0.10"),
        "EFA": Decimal("0.05"),
        "EEM": Decimal("-0.02"),
        "TLT": Decimal("0.02"),
        "GLD": Decimal("0.30"),
        "PDBC": Decimal("-0.04"),
    }
    raw_closes = {sym: Decimal("200.00") for sym in omi.OPERATIONAL_UNIVERSE}
    admission, packet = _make_dual_basis_packet_and_admission(
        valuation_session=valuation,
        as_of_utc=observed_at,
        slopes_by_symbol=slopes,
        raw_close_by_symbol=raw_closes,
    )
    cash_snap = _make_q6_shadow_snapshot(
        observed_at=observed_at,
        cash=Decimal("10000.00"),
    )
    preview, lineage = pss.build_balanced_top3_shadow_preview(
        shadow_snapshot=cash_snap,
        packet=packet,
        admission=admission,
        decision_at=decision_at,
    )

    assert preview.shadow_only is True
    assert preview.preview_only is True
    assert preview.dispatch_authorized is False
    assert preview.order_plan.preview_only is True
    assert preview.order_plan.dispatch_authorized is False
    assert not preview.order_plan.blocked
    assert len(preview.order_plan.legs) == 3

    equity = Decimal("10000.00")
    total_gross = Decimal("0")
    for leg in preview.order_plan.legs:
        assert leg.side is PreviewSide.BUY
        assert leg.dispatch_authorized is False
        assert leg.gross_notional <= equity * Decimal("0.25")
        total_gross += leg.gross_notional
    assert {str(leg.symbol) for leg in preview.order_plan.legs} == {"QQQ", "GLD", "SPY"}
    assert total_gross <= equity * Decimal("0.75")
    assert equity - total_gross >= equity * Decimal("0.25")
    assert (
        sum(
            e.disposition is RiskDisposition.PREVIEW_APPROVED
            for e in preview.evaluations
        )
        == 3
    )
    assert (
        sum(e.disposition is RiskDisposition.NO_ORDER for e in preview.evaluations) == 5
    )

    # Lineage must explicitly mark exploratory unconfirmed status (never Q2 A149).
    assert lineage.strategy_id == pss.BALANCED_TOP3_STRATEGY_ID
    assert lineage.evidence_status == pss.BALANCED_TOP3_EVIDENCE_STATUS
    assert lineage.target_symbol == "QQQ,GLD,SPY"
    assert lineage.source_replay_id == "UNCONFIRMED_EXPLORATORY"
    assert lineage.confirmation_report_id is None
    assert (
        lineage.confirmation_classification
        == pss.BALANCED_TOP3_CONFIRMATION_CLASSIFICATION
    )
    assert lineage.order_authority is False
    assert lineage.production_status == pss.SHADOW_PRODUCTION_STATUS
    display = research_lineage_display(lineage.to_dict())
    assert display is not None
    assert display.confirmation_report_id is None
    assert display.confirmation_classification == "UNCONFIRMED_EXPLORATORY"
    assert display.strategy_id == pss.BALANCED_TOP3_STRATEGY_ID

    # Rebalance case: holding non-target EEM ($2000) + $8000 cash -> SELL EEM + BUY
    # within remaining cash/exposure headroom (sell_proceeds_assumed_available == 0).
    rebalance_snap = _make_q6_shadow_snapshot(
        observed_at=observed_at,
        cash=Decimal("8000.00"),
        positions=(
            PositionObservation(
                symbol=Symbol("EEM"),
                quantity=Decimal("10"),
                available_to_sell=Decimal("10"),
                average_cost=Decimal("195.00"),
                current_price=Decimal("200.00"),
                price_observed_at=close_utc,
                supported=True,
                position_type=PositionType.LONG,
            ),
        ),
    )
    reb_preview, _ = pss.build_balanced_top3_shadow_preview(
        shadow_snapshot=rebalance_snap,
        packet=packet,
        admission=admission,
        decision_at=decision_at,
    )
    assert reb_preview.dispatch_authorized is False
    assert not reb_preview.order_plan.blocked
    assert reb_preview.order_plan.sell_before_buy_dependency is True
    assert reb_preview.order_plan.sell_proceeds_assumed_available == Decimal("0")
    sell_legs = [
        leg for leg in reb_preview.order_plan.legs if leg.side is PreviewSide.SELL
    ]
    buy_legs = [
        leg for leg in reb_preview.order_plan.legs if leg.side is PreviewSide.BUY
    ]
    assert len(sell_legs) == 1 and sell_legs[0].symbol == Symbol("EEM")
    assert len(buy_legs) == 3
    for leg in buy_legs:
        assert leg.depends_on == (sell_legs[0].leg_id,)
    # Total new buys cannot exceed remaining exposure headroom ($7500 - $2000 = $5500).
    assert sum(leg.gross_notional for leg in buy_legs) <= Decimal("5500.00")


def test_balanced_top3_shadow_evaluation_pipeline() -> None:
    valuation = date(2026, 12, 7)
    observed_at = datetime(2026, 12, 7, 21, 1, 0, tzinfo=UTC)
    decision_at = datetime(2026, 12, 7, 21, 2, 0, tzinfo=UTC)

    slopes = {sym: Decimal("-0.05") for sym in omi.OPERATIONAL_UNIVERSE}
    slopes["QQQ"] = Decimal("0.35")
    slopes["GLD"] = Decimal("0.25")
    slopes["SPY"] = Decimal("0.15")
    slopes["IWM"] = Decimal("0.05")
    raw_closes = {sym: Decimal("200.00") for sym in omi.OPERATIONAL_UNIVERSE}

    admission, packet = _make_dual_basis_packet_and_admission(
        valuation_session=valuation,
        as_of_utc=observed_at,
        slopes_by_symbol=slopes,
        raw_close_by_symbol=raw_closes,
    )
    snapshot = _make_q6_shadow_snapshot(
        observed_at=observed_at,
        cash=Decimal("10000.00"),
    )
    att = q6_accepted_account_scope_attestation()
    binding = AccountBinding(att.account_fingerprint)
    strategy_pipeline = pss.BalancedTop3ShadowStrategyPipeline(packet, admission)
    eval_pipeline = pss.BalancedTop3ShadowEvaluationPipeline(
        strategy_pipeline,
        account_binding=binding,
    )
    assert eval_pipeline.shadow_pipeline is strategy_pipeline
    assert eval_pipeline.account_binding == binding
    assert eval_pipeline.attestation == att

    evaluation = eval_pipeline(snapshot.observation, decision_at=decision_at)
    assert isinstance(evaluation, PipelineEvaluation)
    assert evaluation.reconciliation_request is None

    presentation = evaluation.presentation
    assert presentation.strategy_id == pss.BALANCED_TOP3_STRATEGY_ID
    assert presentation.strategy_version == pss.BALANCED_TOP3_STRATEGY_VERSION
    assert presentation.arch149_preview is None
    assert len(presentation.preview_legs) == 3
    assert all(leg.status == "PREVIEW_ONLY" for leg in presentation.preview_legs)
    assert _risk_summary(presentation).approved == 3
    assert _risk_summary(presentation).blocked == 0

    research_view = _research_view_from_payload(evaluation.audit_payload, presentation)
    assert research_view is not None
    assert research_view.provider_version == pss.BALANCED_TOP3_STRATEGY_VERSION
    assert research_view.lineage is not None
    assert research_view.lineage.strategy_id == pss.BALANCED_TOP3_STRATEGY_ID
    assert research_view.lineage.confirmation_report_id is None
    assert (
        research_view.lineage.confirmation_classification == "UNCONFIRMED_EXPLORATORY"
    )
    assert research_view.lineage.target_symbol == "QQQ,GLD,SPY"
    assert evaluation.audit_payload["shadow_preview"]["dispatch_authorized"] is False

    # Semantic inputs remain stable across decision_at advances.
    evaluation2 = eval_pipeline(
        snapshot.observation, decision_at=decision_at + timedelta(seconds=30)
    )
    assert evaluation2.semantic_inputs == evaluation.semantic_inputs

    # Non-shadow provenance observation fails closed.
    bad_obs = PortfolioObservation(
        observed_at=observed_at,
        account_fingerprint=att.account_fingerprint,
        observed_account_fingerprint=att.account_fingerprint,
        broker_reported_equity=Decimal("10000.00"),
        broker_reported_position_value=Decimal("0"),
        cash=Decimal("10000.00"),
        buying_power=Decimal("10000.00"),
        unleveraged_buying_power=Decimal("10000.00"),
        positions=(),
        orders=(),
        coverage=ObservationCoverage(
            account_bound=True,
            portfolio_complete=True,
            positions_complete=True,
            quotes_complete=True,
            pagination_complete=True,
            order_scope=OrderCoverage.ROBINHOOD_ACCOUNT_SCOPE_UNQUALIFIED,
        ),
        provenance=ObservationProvenance.SYNTHETIC,
        conditions=(ObservationCondition.ORDER_SCOPE_INCOMPLETE,),
    )
    with pytest.raises(ShadowPreviewError, match="SHADOW_PROVENANCE_INVALID"):
        eval_pipeline(bad_obs, decision_at=decision_at)


def test_balanced_allocation_and_lineage_custom_symbol_validation() -> None:
    valuation = date(2026, 12, 7)
    as_of = datetime(2026, 12, 7, 21, 1, 0, tzinfo=UTC)
    slopes = {sym: Decimal("-0.02") for sym in omi.OPERATIONAL_UNIVERSE}
    slopes["QQQ"] = Decimal("0.30")
    _, pkt = _make_dual_basis_packet_and_admission(
        valuation_session=valuation,
        as_of_utc=as_of,
        slopes_by_symbol=slopes,
    )

    # benchmark_symbol=None clears all benchmark fields cleanly.
    no_bench = pss.compute_balanced_top3_shadow_allocation(pkt, benchmark_symbol=None)
    assert no_bench.benchmark_symbol is None
    assert no_bench.benchmark_momentum_score is None
    assert no_bench.selected_average_momentum is None
    assert no_bench.relative_momentum_vs_benchmark is None

    # Direct BalancedShadowAllocation & ShadowStrategyLineage accept non-8-ETF scores.
    custom_scores = (
        ("NVDA", Decimal("0.50")),
        ("AAPL", Decimal("0.30")),
        ("SPY", Decimal("0.20")),
        ("MSFT", Decimal("0.10")),
        ("GLD", Decimal("-0.05")),
        ("TLT", Decimal("-0.10")),
    )
    with localcontext(pss._FIXED_DECIMAL_CONTEXT):
        expected_avg = (Decimal("0.50") + Decimal("0.30") + Decimal("0.20")) / Decimal(
            "3"
        )
        expected_rel = expected_avg - Decimal("0.20")
    custom_alloc = pss.BalancedShadowAllocation(
        allocation_identity=no_bench.allocation_identity,
        strategy_id=pss.BALANCED_TOP3_STRATEGY_ID,
        evidence_status=pss.BALANCED_TOP3_EVIDENCE_STATUS,
        signal_date=no_bench.signal_date,
        valuation_session=no_bench.valuation_session,
        selected_targets=(
            ("NVDA", Decimal("0.25")),
            ("AAPL", Decimal("0.25")),
            ("SPY", Decimal("0.25")),
        ),
        cash_weight=Decimal("0.25"),
        ranked_scores=custom_scores,
        signal_dataset_sha256=no_bench.signal_dataset_sha256,
        benchmark_symbol="SPY",
        benchmark_momentum_score=Decimal("0.20"),
        selected_average_momentum=expected_avg,
        relative_momentum_vs_benchmark=expected_rel,
    )
    assert custom_alloc.relative_momentum_vs_benchmark == expected_rel

    with pytest.raises(pss.ShadowStrategyError, match="benchmark"):
        pss.BalancedShadowAllocation(
            allocation_identity=no_bench.allocation_identity,
            strategy_id=pss.BALANCED_TOP3_STRATEGY_ID,
            evidence_status=pss.BALANCED_TOP3_EVIDENCE_STATUS,
            signal_date=no_bench.signal_date,
            valuation_session=no_bench.valuation_session,
            selected_targets=custom_alloc.selected_targets,
            cash_weight=Decimal("0.25"),
            ranked_scores=custom_scores,
            signal_dataset_sha256=no_bench.signal_dataset_sha256,
            benchmark_symbol="SPY",
        )

    lineage = pss.ShadowStrategyLineage(
        status=pss.SHADOW_LINEAGE_STATUS,
        evidence_status=pss.BALANCED_TOP3_EVIDENCE_STATUS,
        source_kind=pss.SHADOW_SOURCE_KIND,
        strategy_id=pss.BALANCED_TOP3_STRATEGY_ID,
        source_replay_id="UNCONFIRMED_EXPLORATORY",
        target_symbol="NVDA,AAPL,SPY",
        signal_date="2026-11-30",
        effective_session="2026-12-07",
        market_input_binding_id="binding-1",
        market_input_session="2026-12-07",
        sizing_policy=pss.BALANCED_TOP3_SIZING_POLICY,
        order_authority=False,
        production_status=pss.SHADOW_PRODUCTION_STATUS,
        ranked_scores=tuple((sym, str(val)) for sym, val in custom_scores),
        confirmation_report_id=None,
        confirmation_classification=pss.BALANCED_TOP3_CONFIRMATION_CLASSIFICATION,
        research_snapshot_id="snap-1",
        decision_batch_id="batch-1",
        shadow_preview_id="prev-1",
    )
    assert len(lineage.ranked_scores) == 6
    assert lineage.confirmation_report_id is None
    assert lineage.order_authority is False


def test_balanced_custom_universe_and_spy_relative_momentum() -> None:
    valuation = date(2026, 12, 7)
    observed_at = datetime(2026, 12, 7, 21, 1, 0, tzinfo=UTC)
    decision_at = datetime(2026, 12, 7, 21, 2, 0, tzinfo=UTC)
    custom_universe = ("SPY", "AAPL", "MSFT", "NVDA", "GLD", "TLT")
    slopes = {
        "SPY": Decimal("0.10"),
        "AAPL": Decimal("0.30"),
        "MSFT": Decimal("0.25"),
        "NVDA": Decimal("0.45"),
        "GLD": Decimal("0.05"),
        "TLT": Decimal("-0.05"),
    }
    raw_closes = {sym: Decimal("200.00") for sym in custom_universe}
    admission, packet = _make_dual_basis_packet_and_admission(
        valuation_session=valuation,
        as_of_utc=observed_at,
        slopes_by_symbol=slopes,
        raw_close_by_symbol=raw_closes,
        universe=custom_universe,
    )

    with localcontext(Context(prec=4)):
        alloc = pss.compute_balanced_top3_shadow_allocation(packet)
    assert alloc.selected_targets == (
        ("NVDA", Decimal("0.25")),
        ("AAPL", Decimal("0.25")),
        ("MSFT", Decimal("0.25")),
    )
    assert alloc.cash_weight == Decimal("0.25")
    assert alloc.benchmark_symbol == "SPY"
    score_map = dict(alloc.ranked_scores)
    with localcontext(pss._FIXED_DECIMAL_CONTEXT):
        expected_avg = (
            score_map["NVDA"] + score_map["AAPL"] + score_map["MSFT"]
        ) / Decimal("3")
        expected_rel = expected_avg - score_map["SPY"]
    assert alloc.benchmark_momentum_score == score_map["SPY"]
    assert alloc.selected_average_momentum == expected_avg
    assert alloc.relative_momentum_vs_benchmark == expected_rel
    assert alloc.relative_momentum_vs_benchmark > Decimal("0")

    snapshot = _make_q6_shadow_snapshot(
        observed_at=observed_at,
        cash=Decimal("10000.00"),
    )
    preview, lineage = pss.build_balanced_top3_shadow_preview(
        shadow_snapshot=snapshot,
        packet=packet,
        admission=admission,
        decision_at=decision_at,
    )
    assert preview.dispatch_authorized is False
    assert {str(leg.symbol) for leg in preview.order_plan.legs} == {
        "NVDA",
        "AAPL",
        "MSFT",
    }
    assert lineage.evidence_status == pss.BALANCED_TOP3_EVIDENCE_STATUS
    assert lineage.confirmation_report_id is None
    assert lineage.order_authority is False
    assert len(lineage.ranked_scores) == 6

    att = q6_accepted_account_scope_attestation()
    binding = AccountBinding(att.account_fingerprint)
    strategy_pipeline = pss.BalancedTop3ShadowStrategyPipeline(packet, admission)
    eval_pipeline = pss.BalancedTop3ShadowEvaluationPipeline(
        strategy_pipeline,
        account_binding=binding,
    )
    evaluation = eval_pipeline(snapshot.observation, decision_at=decision_at)
    assert len(evaluation.presentation.decisions) == 6
    assert len(evaluation.presentation.preview_legs) == 3
    research_view = _research_view_from_payload(
        evaluation.audit_payload, evaluation.presentation
    )
    assert research_view is not None
    assert research_view.lineage is not None
    assert research_view.lineage.confirmation_report_id is None
    assert evaluation.audit_payload["shadow_preview"]["dispatch_authorized"] is False


def test_balanced_custom_universe_without_spy_benchmark_none() -> None:
    valuation = date(2026, 12, 7)
    observed_at = datetime(2026, 12, 7, 21, 1, 0, tzinfo=UTC)
    no_spy_universe = ("AAPL", "MSFT", "NVDA", "GOOGL", "AMZN", "TLT")
    slopes = {
        "AAPL": Decimal("0.20"),
        "MSFT": Decimal("0.15"),
        "NVDA": Decimal("0.40"),
        "GOOGL": Decimal("0.10"),
        "AMZN": Decimal("0.05"),
        "TLT": Decimal("-0.04"),
    }
    _, packet = _make_dual_basis_packet_and_admission(
        valuation_session=valuation,
        as_of_utc=observed_at,
        slopes_by_symbol=slopes,
        universe=no_spy_universe,
    )
    alloc = pss.compute_balanced_top3_shadow_allocation(packet, max_positions=4)
    assert len(alloc.selected_targets) == 4
    assert alloc.benchmark_symbol is None
    assert alloc.benchmark_momentum_score is None
    assert alloc.selected_average_momentum is None
    assert alloc.relative_momentum_vs_benchmark is None
    with pytest.raises(pss.ShadowStrategyError, match="max_positions"):
        pss.compute_balanced_top3_shadow_allocation(packet, max_positions=7)


def test_a149_custom_universe_packet_rejected_fail_closed() -> None:
    valuation = date(2026, 12, 7)
    observed_at = datetime(2026, 12, 7, 21, 1, 0, tzinfo=UTC)
    decision_at = datetime(2026, 12, 7, 21, 2, 0, tzinfo=UTC)
    custom_universe = ("SPY", "AAPL", "MSFT", "NVDA", "GLD", "TLT")
    slopes = {sym: Decimal("0.10") for sym in custom_universe}
    admission, packet = _make_dual_basis_packet_and_admission(
        valuation_session=valuation,
        as_of_utc=observed_at,
        slopes_by_symbol=slopes,
        universe=custom_universe,
    )
    snapshot = _make_q6_shadow_snapshot(
        observed_at=observed_at,
        cash=Decimal("10000.00"),
    )
    ref = pss.q2_confirmed_a149_reference()

    with pytest.raises(pss.ShadowStrategyError, match="signal_bars"):
        pss.compute_a149_shadow_signal(packet)
    with pytest.raises(pss.ShadowStrategyError, match="OPERATIONAL_UNIVERSE"):
        pss.A149ShadowStrategyPipeline(packet, admission, ref)
    with pytest.raises(pss.ShadowStrategyError, match="signal_bars"):
        pss.build_a149_shadow_preview(
            shadow_snapshot=snapshot,
            packet=packet,
            admission=admission,
            confirmed_candidate=ref,
            decision_at=decision_at,
        )


def _make_oscillating_packet_and_admission(
    *,
    valuation_session: date,
    as_of_utc: datetime,
    slopes_by_symbol: dict[str, Decimal],
    oscillation_by_symbol: dict[str, Decimal],
    raw_close_by_symbol: dict[str, Decimal] | None = None,
    universe: tuple[str, ...] = omi.OPERATIONAL_UNIVERSE,
) -> tuple[omi.OperationalMarketInputAdmission, omi.OperationalDualBasisPacket]:
    """Build a packet with controlled trailing daily return volatility per symbol."""
    scope = omi.resolve_operational_market_input_scope(
        valuation_session=valuation_session,
        as_of_utc=as_of_utc,
    )
    sessions = scope.expected_signal_sessions
    signal_series_list: list[omi.OperationalSymbolSeries] = []
    exec_series_list: list[omi.OperationalSymbolSeries] = []

    for sym_idx, sym in enumerate(universe):
        slope = slopes_by_symbol[sym]
        osc = oscillation_by_symbol.get(sym, Decimal("0"))
        base = Decimal("100.00") + Decimal(sym_idx * 5)
        sig_bars: list[omi.OperationalDailyBar] = []
        for idx, sess in enumerate(sessions):
            ts_utc = datetime(
                sess.year, sess.month, sess.day, 0, 0, tzinfo=_NY
            ).astimezone(UTC)
            trend = base + Decimal(idx) * slope
            jitter = osc if idx % 2 == 0 else -osc
            close = (trend + jitter).quantize(Decimal("0.01"))
            sig_bars.append(
                omi.OperationalDailyBar(
                    symbol=sym,
                    session_date=sess,
                    timestamp=ts_utc,
                    open=close,
                    high=close + Decimal("0.50"),
                    low=close - Decimal("0.50"),
                    close=close,
                    volume=1_000_000 + idx,
                )
            )
        signal_series_list.append(
            omi.OperationalSymbolSeries(
                symbol=sym,
                price_basis=omi.OPERATIONAL_SIGNAL_PRICE_BASIS,
                bars=tuple(sig_bars),
            )
        )
        val_ts = datetime(
            valuation_session.year,
            valuation_session.month,
            valuation_session.day,
            0,
            0,
            tzinfo=_NY,
        ).astimezone(UTC)
        raw_close = (
            raw_close_by_symbol[sym]
            if raw_close_by_symbol is not None and sym in raw_close_by_symbol
            else Decimal("200.00")
        )
        exec_series_list.append(
            omi.OperationalSymbolSeries(
                symbol=sym,
                price_basis=omi.OPERATIONAL_EXECUTION_PRICE_BASIS,
                bars=(
                    omi.OperationalDailyBar(
                        symbol=sym,
                        session_date=valuation_session,
                        timestamp=val_ts,
                        open=raw_close,
                        high=raw_close + Decimal("1.00"),
                        low=raw_close - Decimal("1.00"),
                        close=raw_close,
                        volume=2_000_000,
                    ),
                ),
            )
        )

    sig_tuple = tuple(signal_series_list)
    exe_tuple = tuple(exec_series_list)
    sig_id = omi._derive_dataset_identity(omi.OPERATIONAL_SIGNAL_PRICE_BASIS, sig_tuple)
    exe_id = omi._derive_dataset_identity(
        omi.OPERATIONAL_EXECUTION_PRICE_BASIS, exe_tuple
    )
    sig_sha = hashlib.sha256(sig_id.encode("utf-8")).hexdigest()
    exe_sha = hashlib.sha256(exe_id.encode("utf-8")).hexdigest()
    man_id = omi._derive_uuid5(
        "test-manifest-osc", (valuation_session.isoformat(), sig_id, exe_id)
    )
    man_sha = hashlib.sha256(man_id.encode("utf-8")).hexdigest()
    pkt_id = omi._derive_packet_identity(
        scope=scope,
        manifest_identity=man_id,
        signal_dataset_identity=sig_id,
        execution_dataset_identity=exe_id,
        universe=universe,
    )
    packet = omi.OperationalDualBasisPacket(
        packet_identity=pkt_id,
        manifest_identity=man_id,
        scope=scope,
        signal_bars=sig_tuple,
        execution_bars=exe_tuple,
        signal_dataset_identity=sig_id,
        signal_dataset_sha256=sig_sha,
        execution_dataset_identity=exe_id,
        execution_dataset_sha256=exe_sha,
        manifest_sha256=man_sha,
    )
    admission = omi.OperationalMarketInputAdmission(
        shadow_market_inputs_admitted=True,
        valuation_session=scope.valuation_session,
        signal_date=scope.signal_date,
        as_of_utc=as_of_utc,
        signal_dataset_identity=sig_id,
        signal_dataset_sha256=sig_sha,
        execution_dataset_identity=exe_id,
        execution_dataset_sha256=exe_sha,
        manifest_identity=man_id,
        manifest_sha256=man_sha,
        packet_identity=pkt_id,
    )
    return admission, packet


def test_balanced_90pct_risk_policy_sizing() -> None:
    valuation = date(2026, 12, 7)
    observed_at = datetime(2026, 12, 7, 21, 1, 0, tzinfo=UTC)
    decision_at = datetime(2026, 12, 7, 21, 2, 0, tzinfo=UTC)
    slopes = {
        "SPY": Decimal("0.20"),
        "QQQ": Decimal("0.40"),
        "IWM": Decimal("0.10"),
        "EFA": Decimal("0.05"),
        "EEM": Decimal("-0.02"),
        "TLT": Decimal("0.02"),
        "GLD": Decimal("0.30"),
        "PDBC": Decimal("-0.04"),
    }
    raw_closes = {sym: Decimal("100.00") for sym in omi.OPERATIONAL_UNIVERSE}
    admission, packet = _make_dual_basis_packet_and_admission(
        valuation_session=valuation,
        as_of_utc=observed_at,
        slopes_by_symbol=slopes,
        raw_close_by_symbol=raw_closes,
    )
    policy_90 = RiskPolicy(
        maximum_position_weight=Decimal("0.30"),
        maximum_total_exposure_weight=Decimal("0.90"),
        minimum_cash_reserve_weight=Decimal("0.10"),
    )
    alloc_90 = pss.compute_balanced_top3_shadow_allocation(packet, policy=policy_90)
    assert alloc_90.selected_targets == (
        ("QQQ", Decimal("0.30")),
        ("GLD", Decimal("0.30")),
        ("SPY", Decimal("0.30")),
    )
    assert alloc_90.cash_weight == Decimal("0.10")
    assert alloc_90.maximum_position_weight == Decimal("0.30")
    assert alloc_90.maximum_total_exposure_weight == Decimal("0.90")
    assert alloc_90.minimum_cash_reserve_weight == Decimal("0.10")

    # Preview sizes 3 x 30% = 90% invested + 10% cash reserve.
    snap = _make_q6_shadow_snapshot(observed_at=observed_at, cash=Decimal("10000.00"))
    preview, _ = pss.build_balanced_top3_shadow_preview(
        shadow_snapshot=snap,
        packet=packet,
        admission=admission,
        decision_at=decision_at,
        policy=policy_90,
    )
    assert not preview.order_plan.blocked
    assert len(preview.order_plan.legs) == 3
    total_gross = sum(
        (leg.gross_notional for leg in preview.order_plan.legs), Decimal("0")
    )
    assert total_gross > Decimal("7500.00")
    assert total_gross <= Decimal("9000.00")

    # Default RiskPolicy() remains 25% x 3 = 75% + 25% cash.
    alloc_default = pss.compute_balanced_top3_shadow_allocation(packet)
    assert all(w == Decimal("0.25") for _, w in alloc_default.selected_targets)
    assert alloc_default.cash_weight == Decimal("0.25")


def test_balanced_inverse_volatility_weighting_and_ambient_context() -> None:
    valuation = date(2026, 12, 7)
    observed_at = datetime(2026, 12, 7, 21, 1, 0, tzinfo=UTC)
    decision_at = datetime(2026, 12, 7, 21, 2, 0, tzinfo=UTC)
    slopes = {
        "SPY": Decimal("0.20"),
        "QQQ": Decimal("0.40"),
        "GLD": Decimal("0.30"),
        "IWM": Decimal("0.05"),
        "EFA": Decimal("-0.01"),
        "EEM": Decimal("-0.02"),
        "TLT": Decimal("-0.03"),
        "PDBC": Decimal("-0.04"),
    }
    # SPY has low volatility, GLD medium, QQQ high.
    oscillations = {
        "SPY": Decimal("0.50"),
        "GLD": Decimal("2.00"),
        "QQQ": Decimal("6.00"),
    }
    raw_closes = {sym: Decimal("100.00") for sym in omi.OPERATIONAL_UNIVERSE}
    admission, packet = _make_oscillating_packet_and_admission(
        valuation_session=valuation,
        as_of_utc=observed_at,
        slopes_by_symbol=slopes,
        oscillation_by_symbol=oscillations,
        raw_close_by_symbol=raw_closes,
    )
    policy = RiskPolicy(
        maximum_position_weight=Decimal("0.40"),
        maximum_total_exposure_weight=Decimal("0.80"),
        minimum_cash_reserve_weight=Decimal("0.20"),
    )

    alloc_normal = pss.compute_balanced_top3_shadow_allocation(
        packet,
        policy=policy,
        weighting_mode="inverse_volatility",
    )
    with localcontext(Context(prec=4)):
        alloc_prec4 = pss.compute_balanced_top3_shadow_allocation(
            packet,
            policy=policy,
            weighting_mode="inverse_volatility",
        )
    assert alloc_prec4 == alloc_normal
    assert alloc_normal.weighting_mode == "inverse_volatility"

    weights = dict(alloc_normal.selected_targets)
    assert set(weights) == {"QQQ", "GLD", "SPY"}
    # Lower volatility receives higher weight (capped at 0.40).
    assert weights["SPY"] > weights["GLD"] > weights["QQQ"]
    assert all(Decimal("0") < w <= Decimal("0.40") for w in weights.values())
    total_w = sum(weights.values(), Decimal("0"))
    assert total_w <= Decimal("0.80")
    assert alloc_normal.cash_weight >= Decimal("0.20")

    snap = _make_q6_shadow_snapshot(observed_at=observed_at, cash=Decimal("10000.00"))
    preview, _ = pss.build_balanced_top3_shadow_preview(
        shadow_snapshot=snap,
        packet=packet,
        admission=admission,
        decision_at=decision_at,
        policy=policy,
        weighting_mode="inverse_volatility",
    )
    assert not preview.order_plan.blocked
    qty_by_sym = {str(leg.symbol): leg.quantity for leg in preview.order_plan.legs}
    assert qty_by_sym["SPY"] > qty_by_sym["GLD"] > qty_by_sym["QQQ"]

    with pytest.raises(pss.ShadowStrategyError, match="weighting_mode"):
        pss.compute_balanced_top3_shadow_allocation(packet, weighting_mode="invalid")


def test_balanced_rank_buffer_reduces_turnover() -> None:
    valuation = date(2026, 12, 7)
    close_utc = datetime(2026, 12, 7, 21, 0, 0, tzinfo=UTC)
    observed_at = datetime(2026, 12, 7, 21, 1, 0, tzinfo=UTC)
    decision_at = datetime(2026, 12, 7, 21, 2, 0, tzinfo=UTC)

    # Positive ranks: QQQ (1), GLD (2), SPY (3), IWM (4), EFA (5); EEM negative.
    slopes = {
        "QQQ": Decimal("0.45"),
        "GLD": Decimal("0.35"),
        "SPY": Decimal("0.25"),
        "IWM": Decimal("0.15"),
        "EFA": Decimal("0.08"),
        "TLT": Decimal("0.02"),
        "EEM": Decimal("-0.05"),
        "PDBC": Decimal("-0.10"),
    }
    raw_closes = {sym: Decimal("200.00") for sym in omi.OPERATIONAL_UNIVERSE}
    admission, packet = _make_dual_basis_packet_and_admission(
        valuation_session=valuation,
        as_of_utc=observed_at,
        slopes_by_symbol=slopes,
        raw_close_by_symbol=raw_closes,
    )
    # Currently holding rank-4 IWM (positive) and negative-momentum EEM.
    snap = _make_q6_shadow_snapshot(
        observed_at=observed_at,
        cash=Decimal("6000.00"),
        positions=(
            PositionObservation(
                symbol=Symbol("IWM"),
                quantity=Decimal("10"),
                available_to_sell=Decimal("10"),
                average_cost=Decimal("195.00"),
                current_price=Decimal("200.00"),
                price_observed_at=close_utc,
                supported=True,
                position_type=PositionType.LONG,
            ),
            PositionObservation(
                symbol=Symbol("EEM"),
                quantity=Decimal("10"),
                available_to_sell=Decimal("10"),
                average_cost=Decimal("195.00"),
                current_price=Decimal("200.00"),
                price_observed_at=close_utc,
                supported=True,
                position_type=PositionType.LONG,
            ),
        ),
    )

    # Without rank_buffer: IWM and EEM are both sold.
    preview_no_buf, lineage_no_buf = pss.build_balanced_top3_shadow_preview(
        shadow_snapshot=snap,
        packet=packet,
        admission=admission,
        decision_at=decision_at,
        rank_buffer=0,
    )
    sells_no_buf = {
        str(leg.symbol)
        for leg in preview_no_buf.order_plan.legs
        if leg.side is PreviewSide.SELL
    }
    assert sells_no_buf == {"IWM", "EEM"}
    assert lineage_no_buf.target_symbol == "QQQ,GLD,SPY"

    # With rank_buffer=2: IWM (rank 4 <= 3+2) is retained; negative EEM is still sold.
    preview_buf, lineage_buf = pss.build_balanced_top3_shadow_preview(
        shadow_snapshot=snap,
        packet=packet,
        admission=admission,
        decision_at=decision_at,
        rank_buffer=2,
    )
    sells_buf = {
        str(leg.symbol)
        for leg in preview_buf.order_plan.legs
        if leg.side is PreviewSide.SELL
    }
    assert sells_buf == {"EEM"}
    assert lineage_buf.target_symbol == "QQQ,GLD,IWM"

    with pytest.raises(pss.ShadowStrategyError, match="rank_buffer"):
        pss.compute_balanced_top3_shadow_allocation(packet, rank_buffer=-1)


def test_balanced_limit_price_collar_bps_and_pipeline_benchmark_forwarding() -> None:
    valuation = date(2026, 12, 7)
    observed_at = datetime(2026, 12, 7, 21, 1, 0, tzinfo=UTC)
    decision_at = datetime(2026, 12, 7, 21, 2, 0, tzinfo=UTC)
    slopes = {sym: Decimal("-0.05") for sym in omi.OPERATIONAL_UNIVERSE}
    slopes["QQQ"] = Decimal("0.40")
    raw_closes = {sym: Decimal("100.00") for sym in omi.OPERATIONAL_UNIVERSE}
    admission, packet = _make_dual_basis_packet_and_admission(
        valuation_session=valuation,
        as_of_utc=observed_at,
        slopes_by_symbol=slopes,
        raw_close_by_symbol=raw_closes,
    )
    # Cash = 1000, zero slippage/commission, 0% reserve, 100% pos/exp cap:
    # At price 100, collar=0 -> 10 shares ($1000); collar=30 bps -> $100.30 -> 9 shares.
    tight_policy = RiskPolicy(
        maximum_position_weight=Decimal("1.00"),
        maximum_total_exposure_weight=Decimal("1.00"),
        minimum_cash_reserve_weight=Decimal("0.00"),
        slippage_bps=Decimal("0"),
        estimated_commission=Decimal("0"),
    )
    snap = _make_q6_shadow_snapshot(observed_at=observed_at, cash=Decimal("1000.00"))
    preview_0, _ = pss.build_balanced_top3_shadow_preview(
        shadow_snapshot=snap,
        packet=packet,
        admission=admission,
        decision_at=decision_at,
        policy=tight_policy,
        max_positions=1,
        limit_price_collar_bps=0,
    )
    preview_30, _ = pss.build_balanced_top3_shadow_preview(
        shadow_snapshot=snap,
        packet=packet,
        admission=admission,
        decision_at=decision_at,
        policy=tight_policy,
        max_positions=1,
        limit_price_collar_bps=30,
    )
    assert preview_0.order_plan.legs[0].quantity == Decimal("10")
    assert preview_30.order_plan.legs[0].quantity == Decimal("9")

    with pytest.raises(pss.ShadowStrategyError, match="limit_price_collar_bps"):
        pss.build_balanced_top3_shadow_preview(
            shadow_snapshot=snap,
            packet=packet,
            admission=admission,
            decision_at=decision_at,
            limit_price_collar_bps=-1,
        )

    # Verify benchmark_symbol and new options forward through both pipeline wrappers.
    att = q6_accepted_account_scope_attestation()
    binding = AccountBinding(att.account_fingerprint)
    strategy_pipeline = pss.BalancedTop3ShadowStrategyPipeline(
        packet,
        admission,
        policy=tight_policy,
        max_positions=1,
        benchmark_symbol="QQQ",
        weighting_mode="inverse_volatility",
        rank_buffer=1,
        limit_price_collar_bps=30,
    )
    assert strategy_pipeline.benchmark_symbol == "QQQ"
    assert strategy_pipeline.weighting_mode == "inverse_volatility"
    assert strategy_pipeline.rank_buffer == 1
    assert strategy_pipeline.limit_price_collar_bps == 30

    eval_pipeline = pss.BalancedTop3ShadowEvaluationPipeline(
        strategy_pipeline,
        account_binding=binding,
    )
    evaluation = eval_pipeline(snap.observation, decision_at=decision_at)
    assert len(evaluation.presentation.preview_legs) == 1
    assert Decimal(evaluation.presentation.preview_legs[0].quantity) == Decimal("9")


def test_low_turn_dual_trend_regimes_safe_haven_reserve_and_determinism() -> None:
    valuation = date(2026, 12, 7)
    as_of = datetime(2026, 12, 7, 21, 1, 0, tzinfo=UTC)

    # 1. Bull regime: SPY & QQQ rising above SMA200 -> 50% SPY, 50% QQQ.
    _, pkt_bull = _make_dual_basis_packet_and_admission(
        valuation_session=valuation,
        as_of_utc=as_of,
        slopes_by_symbol={
            "SPY": Decimal("0.20"),
            "QQQ": Decimal("0.30"),
            "SHY": Decimal("0.01"),
            "IEF": Decimal("0.05"),
        },
        universe=pss.LOW_TURN_DUAL_TREND_UNIVERSE,
    )
    with localcontext(Context(prec=4)):
        alloc_bull = pss.compute_low_turn_dual_trend_allocation(pkt_bull)
    alloc_bull_2 = pss.compute_low_turn_dual_trend_allocation(pkt_bull)
    assert alloc_bull == alloc_bull_2
    assert alloc_bull.allocation_identity == alloc_bull_2.allocation_identity
    assert alloc_bull.strategy_id == pss.LOW_TURN_DUAL_TREND_STRATEGY_ID
    assert alloc_bull.evidence_status == "EXPLORATORY_UNCONFIRMED_SHADOW_ONLY"
    assert alloc_bull.live_trading_approved is False
    assert alloc_bull.spy_above_sma200 is True
    assert alloc_bull.qqq_above_sma200 is True
    assert alloc_bull.selected_targets == (
        ("SPY", Decimal("0.5")),
        ("QQQ", Decimal("0.5")),
    )
    assert alloc_bull.cash_weight == Decimal("0")

    # 2. Bear regime with bonds UP (IEF > SHY > 0) -> 100% IEF.
    _, pkt_bear_ief = _make_dual_basis_packet_and_admission(
        valuation_session=valuation,
        as_of_utc=as_of,
        slopes_by_symbol={
            "SPY": Decimal("-0.20"),
            "QQQ": Decimal("-0.25"),
            "SHY": Decimal("0.01"),
            "IEF": Decimal("0.15"),
        },
        universe=pss.LOW_TURN_DUAL_TREND_UNIVERSE,
    )
    alloc_ief = pss.compute_low_turn_dual_trend_allocation(pkt_bear_ief)
    assert alloc_ief.spy_above_sma200 is False
    assert alloc_ief.qqq_above_sma200 is False
    assert alloc_ief.safe_haven_symbol == "IEF"
    assert alloc_ief.selected_targets == (("IEF", Decimal("1")),)
    assert alloc_ief.cash_weight == Decimal("0")

    # 3. 2022-style bear regime with bonds DOWN (both SHY & IEF negative) -> 100% SHY.
    _, pkt_bear_shy = _make_dual_basis_packet_and_admission(
        valuation_session=valuation,
        as_of_utc=as_of,
        slopes_by_symbol={
            "SPY": Decimal("-0.20"),
            "QQQ": Decimal("-0.25"),
            "SHY": Decimal("-0.01"),
            "IEF": Decimal("-0.10"),
        },
        universe=pss.LOW_TURN_DUAL_TREND_UNIVERSE,
    )
    alloc_shy = pss.compute_low_turn_dual_trend_allocation(pkt_bear_shy)
    assert alloc_shy.safe_haven_symbol == "SHY"
    assert alloc_shy.selected_targets == (("SHY", Decimal("1")),)

    # 4. Withdrawal reserve fraction scales target weights and leaves cash reserve.
    alloc_res = pss.compute_low_turn_dual_trend_allocation(
        pkt_bull, withdrawal_reserve_fraction=Decimal("0.10")
    )
    assert alloc_res.selected_targets == (
        ("SPY", Decimal("0.45")),
        ("QQQ", Decimal("0.45")),
    )
    assert alloc_res.cash_weight == Decimal("0.10")
    assert alloc_res.allocation_identity != alloc_bull.allocation_identity

    # 5. Fail-closed bounds on withdrawal_reserve_fraction.
    with pytest.raises(pss.ShadowStrategyError, match="withdrawal_reserve_fraction"):
        pss.compute_low_turn_dual_trend_allocation(
            pkt_bull, withdrawal_reserve_fraction=Decimal("0.51")
        )
    with pytest.raises(pss.ShadowStrategyError, match="withdrawal_reserve_fraction"):
        pss.low_turn_dual_trend_risk_policy(Decimal("-0.01"))


def test_low_turn_dual_trend_evaluation_pipeline_end_to_end() -> None:
    valuation = date(2026, 12, 7)
    observed_at = datetime(2026, 12, 7, 21, 1, 0, tzinfo=UTC)
    decision_at = datetime(2026, 12, 7, 21, 2, 0, tzinfo=UTC)

    admission, packet = _make_dual_basis_packet_and_admission(
        valuation_session=valuation,
        as_of_utc=observed_at,
        slopes_by_symbol={
            "SPY": Decimal("0.20"),
            "QQQ": Decimal("0.30"),
            "SHY": Decimal("0.01"),
            "IEF": Decimal("0.05"),
        },
        raw_close_by_symbol={
            "SPY": Decimal("500.00"),
            "QQQ": Decimal("400.00"),
            "SHY": Decimal("82.00"),
            "IEF": Decimal("95.00"),
        },
        universe=pss.LOW_TURN_DUAL_TREND_UNIVERSE,
    )
    snap = _make_q6_shadow_snapshot(observed_at=observed_at, cash=Decimal("10000.00"))
    att = q6_accepted_account_scope_attestation()
    binding = AccountBinding(att.account_fingerprint)

    policy = pss.low_turn_dual_trend_risk_policy(Decimal("0.10"))
    assert policy.maximum_position_weight == Decimal("1.00")
    assert policy.maximum_total_exposure_weight == Decimal("1.00")
    assert policy.minimum_cash_reserve_weight == Decimal("0.10")

    strategy_pipeline = pss.LowTurnDualTrendShadowStrategyPipeline(
        packet,
        admission,
        policy=policy,
        withdrawal_reserve_fraction=Decimal("0.10"),
    )
    preview, lineage = strategy_pipeline.preview(snap, decision_at=decision_at)
    assert preview.shadow_only is True
    assert preview.dispatch_authorized is False
    assert lineage.strategy_id == pss.LOW_TURN_DUAL_TREND_STRATEGY_ID
    assert lineage.evidence_status == "EXPLORATORY_UNCONFIRMED_SHADOW_ONLY"
    assert lineage.confirmation_report_id is None
    assert lineage.order_authority is False
    assert {leg.symbol.value for leg in preview.order_plan.legs} == {"SPY", "QQQ"}

    eval_pipeline = pss.LowTurnDualTrendShadowEvaluationPipeline(
        strategy_pipeline,
        account_binding=binding,
    )
    evaluation = eval_pipeline(snap.observation, decision_at=decision_at)
    assert isinstance(evaluation, PipelineEvaluation)
    assert evaluation.presentation.strategy_id == pss.LOW_TURN_DUAL_TREND_STRATEGY_ID
    assert len(evaluation.presentation.preview_legs) == 2


def test_strategy_k_bull_bear_guard_rank_buffer_reserve_and_pipeline() -> None:
    valuation = date(2026, 12, 7)
    observed_at = datetime(2026, 12, 7, 21, 1, 0, tzinfo=UTC)
    decision_at = datetime(2026, 12, 7, 21, 2, 0, tzinfo=UTC)

    # 1. Bull regime: QQQ > SMA200, SPY > SMA200 -> 50% QQQ + top 3 sectors (1/6 each).
    bull_slopes: dict[str, Decimal] = {
        "SPY": Decimal("0.15"),
        "QQQ": Decimal("0.25"),
        "SHY": Decimal("0.01"),
        "IEF": Decimal("0.05"),
    }
    for idx, sec in enumerate(pss.STRATEGY_K_SECTORS):
        bull_slopes[sec] = Decimal("0.50") - Decimal(idx) * Decimal("0.04")
    admission_bull, pkt_bull = _make_dual_basis_packet_and_admission(
        valuation_session=valuation,
        as_of_utc=observed_at,
        slopes_by_symbol=bull_slopes,
        universe=pss.STRATEGY_K_UNIVERSE,
    )
    with localcontext(Context(prec=4)):
        alloc_bull = pss.compute_strategy_k_allocation(pkt_bull)
    assert alloc_bull.strategy_id == pss.STRATEGY_K_STRATEGY_ID
    assert alloc_bull.evidence_status == "EXPLORATORY_UNCONFIRMED_SHADOW_ONLY"
    assert alloc_bull.live_trading_approved is False
    assert alloc_bull.qqq_above_sma200 is True
    assert alloc_bull.spy_below_sma200 is False
    assert alloc_bull.sleeve_a_symbol == "QQQ"
    assert alloc_bull.sleeve_b_sectors == ("XLK", "XLF", "XLE")
    assert alloc_bull.sleeve_b_assignments == ("XLK", "XLF", "XLE")
    assert alloc_bull.bear_guard_triggered_count == 0
    weights_bull = dict(alloc_bull.selected_targets)
    assert weights_bull["QQQ"] == Decimal("0.5")
    for sec in ("XLK", "XLF", "XLE"):
        assert weights_bull[sec] > Decimal("0.1666")
        assert weights_bull[sec] < Decimal("0.1667")

    # 2. Rank buffer hysteresis (rank_buffer=2 keeps rank #4/#5 held sectors, drops #6).
    ranked_order = [sym for sym, _ in alloc_bull.ranked_sector_scores]
    rank_4 = ranked_order[3]
    rank_5 = ranked_order[4]
    rank_6 = ranked_order[5]
    alloc_buf = pss.compute_strategy_k_allocation(
        pkt_bull,
        current_holdings=(rank_4, rank_5, rank_6),
        rank_buffer=2,
    )
    assert rank_4 in alloc_buf.sleeve_b_sectors
    assert rank_5 in alloc_buf.sleeve_b_sectors
    assert rank_6 not in alloc_buf.sleeve_b_sectors
    assert ranked_order[0] in alloc_buf.sleeve_b_sectors

    # 3. Bear Guard: SPY < SMA200 + negative 12-1m sectors route to safe_haven.
    bear_slopes: dict[str, Decimal] = {
        "SPY": Decimal("-0.20"),
        "QQQ": Decimal("-0.25"),
        "SHY": Decimal("0.01"),
        "IEF": Decimal("0.12"),
    }
    for idx, sec in enumerate(pss.STRATEGY_K_SECTORS):
        # Top sector positive, all other sectors negative.
        bear_slopes[sec] = (
            Decimal("0.20")
            if idx == 0
            else Decimal("-0.10") - Decimal(idx) * Decimal("0.01")
        )
    _, pkt_bear = _make_dual_basis_packet_and_admission(
        valuation_session=valuation,
        as_of_utc=observed_at,
        slopes_by_symbol=bear_slopes,
        universe=pss.STRATEGY_K_UNIVERSE,
    )
    alloc_bear = pss.compute_strategy_k_allocation(pkt_bear)
    assert alloc_bear.spy_below_sma200 is True
    assert alloc_bear.qqq_above_sma200 is False
    assert alloc_bear.safe_haven_symbol == "IEF"
    assert alloc_bear.bear_guard_triggered_count == 2
    assert alloc_bear.sleeve_b_assignments == ("XLK", "IEF", "IEF")
    weights_bear = dict(alloc_bear.selected_targets)
    # 3/6 (Sleeve A) + 2/6 (2 bear-guarded slots) = 5/6 IEF, 1/6 XLK.
    assert weights_bear["IEF"] > Decimal("0.8333")
    assert weights_bear["XLK"] > Decimal("0.1666")

    # 4. All-defensive bear (QQQ/SPY < SMA200, sectors negative) -> 100% safe_haven.
    all_bear_slopes = {sym: Decimal("-0.15") for sym in pss.STRATEGY_K_UNIVERSE}
    all_bear_slopes["SHY"] = Decimal("-0.01")
    _, pkt_all_bear = _make_dual_basis_packet_and_admission(
        valuation_session=valuation,
        as_of_utc=observed_at,
        slopes_by_symbol=all_bear_slopes,
        universe=pss.STRATEGY_K_UNIVERSE,
    )
    alloc_all_bear = pss.compute_strategy_k_allocation(
        pkt_all_bear, withdrawal_reserve_fraction=Decimal("0.20")
    )
    assert alloc_all_bear.bear_guard_triggered_count == 3
    assert alloc_all_bear.safe_haven_symbol == "SHY"
    assert alloc_all_bear.selected_targets == (("SHY", Decimal("0.8")),)
    assert alloc_all_bear.cash_weight == Decimal("0.2")

    # 5. End-to-end StrategyKShadowStrategyPipeline + StrategyKShadowEvaluationPipeline.
    snap = _make_q6_shadow_snapshot(observed_at=observed_at, cash=Decimal("20000.00"))
    att = q6_accepted_account_scope_attestation()
    binding = AccountBinding(att.account_fingerprint)
    strategy_pipeline = pss.StrategyKShadowStrategyPipeline(
        pkt_bull,
        admission_bull,
        policy=pss.strategy_k_risk_policy(Decimal("0.05")),
        rank_buffer=2,
        withdrawal_reserve_fraction=Decimal("0.05"),
    )
    preview, lineage = strategy_pipeline.preview(snap, decision_at=decision_at)
    assert preview.shadow_only is True
    assert preview.dispatch_authorized is False
    assert lineage.strategy_id == pss.STRATEGY_K_STRATEGY_ID
    assert lineage.evidence_status == "EXPLORATORY_UNCONFIRMED_SHADOW_ONLY"
    assert lineage.confirmation_report_id is None
    assert lineage.order_authority is False
    assert {leg.symbol.value for leg in preview.order_plan.legs} == {
        "QQQ",
        "XLK",
        "XLF",
        "XLE",
    }

    eval_pipeline = pss.StrategyKShadowEvaluationPipeline(
        strategy_pipeline,
        account_binding=binding,
    )
    evaluation = eval_pipeline(snap.observation, decision_at=decision_at)
    assert isinstance(evaluation, PipelineEvaluation)
    assert evaluation.presentation.strategy_id == pss.STRATEGY_K_STRATEGY_ID
    assert len(evaluation.presentation.preview_legs) == 4


def test_fractional_shares_low_turn_dual_trend_small_account_and_min_notional() -> None:
    valuation = date(2026, 12, 7)
    observed_at = datetime(2026, 12, 7, 21, 1, 0, tzinfo=UTC)
    decision_at = datetime(2026, 12, 7, 21, 2, 0, tzinfo=UTC)

    # SPY > SMA200 (bullish), QQQ < SMA200 (defensive -> SHY) => 45% SPY / 45% SHY.
    slopes = {
        "SPY": Decimal("0.20"),
        "QQQ": Decimal("-0.20"),
        "SHY": Decimal("0.02"),
        "IEF": Decimal("0.01"),
    }
    raw_closes = {
        "SPY": Decimal("600.00"),
        "QQQ": Decimal("500.00"),
        "SHY": Decimal("82.00"),
        "IEF": Decimal("95.00"),
    }
    admission, packet = _make_dual_basis_packet_and_admission(
        valuation_session=valuation,
        as_of_utc=observed_at,
        slopes_by_symbol=slopes,
        raw_close_by_symbol=raw_closes,
        universe=pss.LOW_TURN_DUAL_TREND_UNIVERSE,
    )
    snap_100 = _make_q6_shadow_snapshot(
        observed_at=observed_at,
        cash=Decimal("100.00"),
    )

    # Default (allow_fractional_shares=False) emits NO_ORDER on $100 account.
    whole_pipe = pss.LowTurnDualTrendShadowStrategyPipeline(
        packet,
        admission,
        withdrawal_reserve_fraction=Decimal("0.10"),
    )
    assert whole_pipe.allow_fractional_shares is False
    whole_preview, _ = whole_pipe.preview(snap_100, decision_at=decision_at)
    assert whole_preview.order_plan.legs == ()
    assert not whole_preview.order_plan.blocked
    assert all(
        e.disposition is RiskDisposition.NO_ORDER for e in whole_preview.evaluations
    )

    # allow_fractional_shares=True produces ~$45 SPY + ~$45 SHY fractional buys.
    frac_pipe = pss.LowTurnDualTrendShadowStrategyPipeline(
        packet,
        admission,
        withdrawal_reserve_fraction=Decimal("0.10"),
        allow_fractional_shares=True,
    )
    assert frac_pipe.allow_fractional_shares is True
    frac_preview, _ = frac_pipe.preview(snap_100, decision_at=decision_at)
    assert not frac_preview.order_plan.blocked
    assert len(frac_preview.order_plan.legs) == 2
    legs_by_sym = {leg.symbol.value: leg for leg in frac_preview.order_plan.legs}
    assert set(legs_by_sym) == {"SPY", "SHY"}
    for sym, leg in legs_by_sym.items():
        assert leg.side is PreviewSide.BUY
        assert leg.quantity > Decimal("0")
        assert leg.quantity == leg.quantity.quantize(Decimal("0.000001"))
        notional = leg.quantity * raw_closes[sym]
        assert Decimal("42.00") <= notional <= Decimal("45.00")
    approved = [
        e
        for e in frac_preview.evaluations
        if e.disposition is RiskDisposition.PREVIEW_APPROVED
    ]
    assert len(approved) == 2

    # EvaluationPipeline adapter preserves allow_fractional_shares=True and rationale.
    att = q6_accepted_account_scope_attestation()
    eval_pipe = pss.LowTurnDualTrendShadowEvaluationPipeline(
        frac_pipe,
        account_binding=AccountBinding(att.account_fingerprint),
    )
    evaluation = eval_pipe(snap_100.observation, decision_at=decision_at)
    assert len(evaluation.presentation.preview_legs) == 2
    buy_decisions = [d for d in evaluation.presentation.decisions if d.action == "BUY"]
    assert len(buy_decisions) == 2
    for dec in buy_decisions:
        assert "share(s)" in dec.rationale
        assert "whole share(s)" not in dec.rationale
        assert "target weight 0.45;" in dec.rationale
        assert "e-" not in dec.rationale.lower()
        assert "0." in dec.rationale.split("shadow preview for ", 1)[1]

    # Sub-$1.00 notional ($1.50 cash -> 45% = $0.675 < $1.00) produces NO_ORDER.
    snap_tiny = _make_q6_shadow_snapshot(
        observed_at=observed_at,
        cash=Decimal("1.50"),
    )
    tiny_preview, _ = frac_pipe.preview(snap_tiny, decision_at=decision_at)
    assert tiny_preview.order_plan.legs == ()
    assert not tiny_preview.order_plan.blocked
    assert all(
        e.disposition is RiskDisposition.NO_ORDER for e in tiny_preview.evaluations
    )

    # Non-bool allow_fractional_shares fails closed.
    with pytest.raises(pss.ShadowStrategyError, match="allow_fractional_shares"):
        pss.LowTurnDualTrendShadowStrategyPipeline(
            packet,
            admission,
            allow_fractional_shares="yes",  # type: ignore[arg-type]
        )


def test_fractional_shares_balanced_top3_and_strategy_k_small_account() -> None:
    valuation = date(2026, 12, 7)
    observed_at = datetime(2026, 12, 7, 21, 1, 0, tzinfo=UTC)
    decision_at = datetime(2026, 12, 7, 21, 2, 0, tzinfo=UTC)
    snap_100 = _make_q6_shadow_snapshot(
        observed_at=observed_at,
        cash=Decimal("100.00"),
    )

    # 1. BalancedTop3 on $100.00 account with $250 prices.
    b3_slopes = {sym: Decimal("-0.05") for sym in omi.OPERATIONAL_UNIVERSE}
    b3_slopes["SPY"] = Decimal("0.30")
    b3_slopes["QQQ"] = Decimal("0.25")
    b3_slopes["GLD"] = Decimal("0.20")
    b3_raw = {sym: Decimal("250.00") for sym in omi.OPERATIONAL_UNIVERSE}
    b3_adm, b3_pkt = _make_dual_basis_packet_and_admission(
        valuation_session=valuation,
        as_of_utc=observed_at,
        slopes_by_symbol=b3_slopes,
        raw_close_by_symbol=b3_raw,
    )
    b3_whole = pss.BalancedTop3ShadowStrategyPipeline(b3_pkt, b3_adm)
    b3_whole_preview, _ = b3_whole.preview(snap_100, decision_at=decision_at)
    assert b3_whole_preview.order_plan.legs == ()

    b3_frac = pss.BalancedTop3ShadowStrategyPipeline(
        b3_pkt,
        b3_adm,
        allow_fractional_shares=True,
    )
    assert b3_frac.allow_fractional_shares is True
    b3_frac_preview, _ = b3_frac.preview(snap_100, decision_at=decision_at)
    assert not b3_frac_preview.order_plan.blocked
    assert {leg.symbol.value for leg in b3_frac_preview.order_plan.legs} == {
        "SPY",
        "QQQ",
        "GLD",
    }
    for leg in b3_frac_preview.order_plan.legs:
        assert leg.quantity > Decimal("0")
        assert leg.quantity * Decimal("250.00") >= Decimal("1.00")

    with pytest.raises(pss.ShadowStrategyError, match="allow_fractional_shares"):
        pss.BalancedTop3ShadowStrategyPipeline(
            b3_pkt,
            b3_adm,
            allow_fractional_shares=1,  # type: ignore[arg-type]
        )

    # 2. StrategyK on $100.00 account with $200+ prices.
    sk_slopes: dict[str, Decimal] = {
        "SPY": Decimal("0.25"),
        "QQQ": Decimal("0.30"),
        "SHY": Decimal("0.01"),
        "IEF": Decimal("0.02"),
    }
    for idx, sec in enumerate(pss.STRATEGY_K_SECTORS):
        sk_slopes[sec] = Decimal("0.40") - Decimal(idx) * Decimal("0.03")
    sk_raw = {sym: Decimal("250.00") for sym in pss.STRATEGY_K_UNIVERSE}
    sk_adm, sk_pkt = _make_dual_basis_packet_and_admission(
        valuation_session=valuation,
        as_of_utc=observed_at,
        slopes_by_symbol=sk_slopes,
        raw_close_by_symbol=sk_raw,
        universe=pss.STRATEGY_K_UNIVERSE,
    )
    sk_whole = pss.StrategyKShadowStrategyPipeline(
        sk_pkt,
        sk_adm,
        withdrawal_reserve_fraction=Decimal("0.05"),
    )
    sk_whole_preview, _ = sk_whole.preview(snap_100, decision_at=decision_at)
    assert sk_whole_preview.order_plan.legs == ()

    sk_frac = pss.StrategyKShadowStrategyPipeline(
        sk_pkt,
        sk_adm,
        withdrawal_reserve_fraction=Decimal("0.05"),
        allow_fractional_shares=True,
    )
    assert sk_frac.allow_fractional_shares is True
    sk_frac_preview, _ = sk_frac.preview(snap_100, decision_at=decision_at)
    assert not sk_frac_preview.order_plan.blocked
    assert {leg.symbol.value for leg in sk_frac_preview.order_plan.legs} == {
        "QQQ",
        "XLK",
        "XLF",
        "XLE",
    }
    for leg in sk_frac_preview.order_plan.legs:
        assert leg.quantity > Decimal("0")
        assert leg.quantity * Decimal("250.00") >= Decimal("1.00")

    with pytest.raises(pss.ShadowStrategyError, match="allow_fractional_shares"):
        pss.StrategyKShadowStrategyPipeline(
            sk_pkt,
            sk_adm,
            allow_fractional_shares=0,  # type: ignore[arg-type]
        )


def test_display_decimal_fixed_point_without_exponent() -> None:
    assert pss._display_decimal(Decimal("45e-2")) == "0.45"
    assert pss._display_decimal(Decimal("62123e-6")) == "0.062123"
    assert pss._display_decimal(Decimal("3")) == "3"
    assert pss._display_decimal(Decimal("3.00")) == "3"
    assert pss._display_decimal(Decimal("0")) == "0"
    assert pss._display_decimal(Decimal("-0.00")) == "0"
    with localcontext(Context(prec=2)):
        assert pss._display_decimal(Decimal("62123e-6")) == "0.062123"


def test_market_quotes_override_next_open_fresh_stale_and_validation() -> None:
    valuation = date(2026, 12, 7)
    close_utc = datetime(2026, 12, 7, 21, 0, 0, tzinfo=UTC)
    admission_as_of = datetime(2026, 12, 7, 21, 5, 0, tzinfo=UTC)
    # Next-day open decision: well > 300s after valuation close.
    next_open_obs = datetime(2026, 12, 8, 14, 34, 0, tzinfo=UTC)
    next_open_decision = datetime(2026, 12, 8, 14, 35, 0, tzinfo=UTC)

    slopes = {
        "SPY": Decimal("0.20"),
        "QQQ": Decimal("-0.20"),
        "SHY": Decimal("0.02"),
        "IEF": Decimal("0.01"),
    }
    raw_closes = {
        "SPY": Decimal("600.00"),
        "QQQ": Decimal("500.00"),
        "SHY": Decimal("82.00"),
        "IEF": Decimal("95.00"),
    }
    admission, packet = _make_dual_basis_packet_and_admission(
        valuation_session=valuation,
        as_of_utc=admission_as_of,
        slopes_by_symbol=slopes,
        raw_close_by_symbol=raw_closes,
        universe=pss.LOW_TURN_DUAL_TREND_UNIVERSE,
    )
    snap_100 = _make_q6_shadow_snapshot(
        observed_at=next_open_obs,
        cash=Decimal("100.00"),
    )

    # 1. Without market_quotes override, next-open preview is BLOCKED STALE_PRICE.
    base_pipe = pss.LowTurnDualTrendShadowStrategyPipeline(
        packet,
        admission,
        withdrawal_reserve_fraction=Decimal("0.10"),
        allow_fractional_shares=True,
    )
    stale_preview, stale_lineage = base_pipe.preview(
        snap_100, decision_at=next_open_decision
    )
    assert stale_preview.order_plan.blocked
    assert any(
        any(c.value == "STALE_PRICE" for c in e.codes)
        for e in stale_preview.evaluations
    )

    # 2. Fresh market_quotes at next-open decision time -> PREVIEW_APPROVED buys.
    fresh_quotes = (
        MarketQuote(
            symbol=Symbol("SPY"),
            price=Decimal("605.00"),
            observed_at=next_open_obs,
            source_id="LIVE_QUOTE_TEST",
        ),
        MarketQuote(
            symbol=Symbol("SHY"),
            price=Decimal("82.50"),
            observed_at=next_open_obs,
            source_id="LIVE_QUOTE_TEST",
        ),
    )
    live_pipe = pss.LowTurnDualTrendShadowStrategyPipeline(
        packet,
        admission,
        withdrawal_reserve_fraction=Decimal("0.10"),
        allow_fractional_shares=True,
        market_quotes=fresh_quotes,
    )
    assert live_pipe.market_quotes == fresh_quotes
    live_preview, live_lineage = live_pipe.preview(
        snap_100, decision_at=next_open_decision
    )
    assert not live_preview.order_plan.blocked
    legs_by_sym = {leg.symbol.value: leg for leg in live_preview.order_plan.legs}
    assert set(legs_by_sym) == {"SPY", "SHY"}
    assert legs_by_sym["SPY"].reference_price == Decimal("605.00")
    assert legs_by_sym["SHY"].reference_price == Decimal("82.50")
    approved = [
        e
        for e in live_preview.evaluations
        if e.disposition is RiskDisposition.PREVIEW_APPROVED
    ]
    assert len(approved) == 2

    # Target weights / ranked scores are identical with or without overrides.
    assert live_lineage.target_symbol == stale_lineage.target_symbol
    assert live_lineage.ranked_scores == stale_lineage.ranked_scores

    # EvaluationPipeline adapter passes market_quotes through and notes live quote.
    att = q6_accepted_account_scope_attestation()
    eval_pipe = pss.LowTurnDualTrendShadowEvaluationPipeline(
        live_pipe,
        account_binding=AccountBinding(att.account_fingerprint),
    )
    evaluation = eval_pipe(snap_100.observation, decision_at=next_open_decision)
    buy_decisions = [d for d in evaluation.presentation.decisions if d.action == "BUY"]
    assert len(buy_decisions) == 2
    for dec in buy_decisions:
        assert "priced from live quote" in dec.rationale

    # 3. Stale overrides (< close_utc or > decision_at) are ignored -> STALE_PRICE.
    bad_window_quotes = (
        MarketQuote(
            symbol=Symbol("SPY"),
            price=Decimal("605.00"),
            observed_at=close_utc - timedelta(minutes=5),
            source_id="OLD_QUOTE",
        ),
        MarketQuote(
            symbol=Symbol("SHY"),
            price=Decimal("82.50"),
            observed_at=next_open_decision + timedelta(minutes=1),
            source_id="FUTURE_QUOTE",
        ),
    )
    ignored_pipe = pss.LowTurnDualTrendShadowStrategyPipeline(
        packet,
        admission,
        withdrawal_reserve_fraction=Decimal("0.10"),
        allow_fractional_shares=True,
        market_quotes=bad_window_quotes,
    )
    ignored_preview, _ = ignored_pipe.preview(snap_100, decision_at=next_open_decision)
    assert ignored_preview.order_plan.blocked
    assert any(
        any(c.value == "STALE_PRICE" for c in e.codes)
        for e in ignored_preview.evaluations
    )

    # 4. Validation errors fail closed.
    with pytest.raises(pss.ShadowStrategyError, match="market_quotes"):
        pss.LowTurnDualTrendShadowStrategyPipeline(
            packet,
            admission,
            market_quotes="SPY",  # type: ignore[arg-type]
        )
    with pytest.raises(pss.ShadowStrategyError, match="MarketQuote"):
        pss.LowTurnDualTrendShadowStrategyPipeline(
            packet,
            admission,
            market_quotes=("not-a-quote",),  # type: ignore[arg-type]
        )
    with pytest.raises(pss.ShadowStrategyError, match="duplicate market_quotes symbol"):
        pss.LowTurnDualTrendShadowStrategyPipeline(
            packet,
            admission,
            market_quotes=(fresh_quotes[0], fresh_quotes[0]),
        )


def test_strategy_k_deposit_topup_deadband_hold_and_overweight_trim() -> None:
    """Policy 1b: cash deploys immediately; <=5% drift holds; >5% trims."""
    valuation = date(2026, 12, 7)
    close_utc = datetime(2026, 12, 7, 21, 0, 0, tzinfo=UTC)
    observed_at = datetime(2026, 12, 7, 21, 1, 0, tzinfo=UTC)
    decision_at = datetime(2026, 12, 7, 21, 2, 0, tzinfo=UTC)
    slopes = {
        "SPY": Decimal("-0.10"),
        "QQQ": Decimal("-0.10"),
        "SHY": Decimal("0.02"),
        "IEF": Decimal("0.01"),
        "XLK": Decimal("0.30"),
        "XLF": Decimal("0.05"),
        "XLE": Decimal("0.28"),
        "XLV": Decimal("0.04"),
        "XLI": Decimal("0.03"),
        "XLY": Decimal("0.02"),
        "XLP": Decimal("0.01"),
        "XLU": Decimal("-0.05"),
        "XLB": Decimal("0.02"),
        "SMH": Decimal("0.35"),
    }
    raw_closes = {sym: Decimal("100.00") for sym in pss.STRATEGY_K_UNIVERSE}
    admission, packet = _make_dual_basis_packet_and_admission(
        valuation_session=valuation,
        as_of_utc=observed_at,
        slopes_by_symbol=slopes,
        raw_close_by_symbol=raw_closes,
        universe=pss.STRATEGY_K_UNIVERSE,
    )
    pipe = pss.StrategyKShadowStrategyPipeline(
        packet,
        admission,
        withdrawal_reserve_fraction=Decimal("0"),
        allow_fractional_shares=True,
    )

    def _pos(sym: str, qty: str) -> PositionObservation:
        q = Decimal(qty)
        return PositionObservation(
            symbol=Symbol(sym),
            quantity=q,
            available_to_sell=q,
            average_cost=Decimal("100.00"),
            current_price=Decimal("100.00"),
            price_observed_at=close_utc,
            supported=True,
            position_type=PositionType.LONG,
        )

    # 1. Large deposit: tiny pilot positions ($100 total) + $900 cash = $1,000.
    # All 4 held targets receive BUY top-up legs.
    snap_deposit = _make_q6_shadow_snapshot(
        observed_at=observed_at,
        cash=Decimal("900.00"),
        positions=(
            _pos("SHY", "0.50"),
            _pos("XLK", "0.17"),
            _pos("XLE", "0.17"),
            _pos("SMH", "0.16"),
        ),
    )
    preview_dep, _ = pipe.preview(snap_deposit, decision_at=decision_at)
    assert not preview_dep.order_plan.blocked
    dep_legs = {leg.symbol.value: leg for leg in preview_dep.order_plan.legs}
    assert set(dep_legs) == {"SHY", "XLK", "XLE", "SMH"}
    assert all(leg.side == "BUY" for leg in dep_legs.values())
    assert dep_legs["SHY"].quantity > Decimal("4.0")

    # 2. Small mid-month deposit (<5% per ETF): $60 cash on $1,000 equity (6% total,
    # 3% shortfall on SHY and 1% each on XLK/XLE/SMH) deploys immediately via BUY
    # with zero sells (Policy 1b asymmetric deadband).
    snap_small_deposit = _make_q6_shadow_snapshot(
        observed_at=observed_at,
        cash=Decimal("60.00"),
        positions=(
            _pos("SHY", "4.70"),
            _pos("XLK", "1.566667"),
            _pos("XLE", "1.566667"),
            _pos("SMH", "1.566666"),
        ),
    )
    preview_small, _ = pipe.preview(snap_small_deposit, decision_at=decision_at)
    assert not preview_small.order_plan.blocked
    small_legs = {leg.symbol.value: leg for leg in preview_small.order_plan.legs}
    assert set(small_legs) == {"SHY", "XLK", "XLE", "SMH"}
    assert all(leg.side == "BUY" for leg in small_legs.values())
    assert small_legs["SHY"].quantity > Decimal("0.25")

    # 3. Fully-invested drift within +/-5% (zero excess cash): HOLD (0 legs, no churn).
    snap_aligned = _make_q6_shadow_snapshot(
        observed_at=observed_at,
        cash=Decimal("0.00"),
        positions=(
            _pos("SHY", "4.80"),
            _pos("XLK", "1.80"),
            _pos("XLE", "1.70"),
            _pos("SMH", "1.70"),
        ),
    )
    preview_hold, _ = pipe.preview(snap_aligned, decision_at=decision_at)
    assert len(preview_hold.order_plan.legs) == 0

    # 4. Overweight / withdrawal reserve: SHY 70% vs 50% (>5%) -> REDUCE leg.
    snap_overweight = _make_q6_shadow_snapshot(
        observed_at=observed_at,
        cash=Decimal("0.00"),
        positions=(
            _pos("SHY", "7.00"),
            _pos("XLK", "1.00"),
            _pos("XLE", "1.00"),
            _pos("SMH", "1.00"),
        ),
    )
    preview_trim, _ = pipe.preview(snap_overweight, decision_at=decision_at)
    assert not preview_trim.order_plan.blocked
    trim_legs = {leg.symbol.value: leg for leg in preview_trim.order_plan.legs}
    assert "SHY" in trim_legs
    assert trim_legs["SHY"].side == "SELL"
    assert trim_legs["SHY"].quantity == Decimal("2.000000")
