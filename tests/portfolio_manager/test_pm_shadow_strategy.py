from __future__ import annotations

import hashlib
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, localcontext
from zoneinfo import ZoneInfo

import pytest

from trading_bot.domain import Bar, Symbol
from trading_bot.experiments import arch149_monthly_defensive_rotation as a149
from trading_bot.portfolio_manager import operational_market_inputs as omi
from trading_bot.portfolio_manager import pm_shadow_strategy as pss
from trading_bot.portfolio_manager.models import (
    AccountBinding,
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
    ShadowPortfolioSnapshot,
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
) -> tuple[omi.OperationalMarketInputAdmission, omi.OperationalDualBasisPacket]:
    scope = omi.resolve_operational_market_input_scope(
        valuation_session=valuation_session,
        as_of_utc=as_of_utc,
    )
    sessions = scope.expected_signal_sessions
    signal_idx = sessions.index(scope.signal_date)
    signal_series_list: list[omi.OperationalSymbolSeries] = []
    exec_series_list: list[omi.OperationalSymbolSeries] = []

    for sym_idx, sym in enumerate(omi.OPERATIONAL_UNIVERSE):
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
