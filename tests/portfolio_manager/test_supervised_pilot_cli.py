from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from trading_bot.portfolio_manager import operational_market_inputs as omi
from trading_bot.portfolio_manager import supervised_pilot_cli as pilot
from trading_bot.portfolio_manager.pm_shadow_strategy import (
    LOW_TURN_DUAL_TREND_UNIVERSE,
)
from trading_bot.portfolio_manager.shadow_preview import (
    _SHADOW_JSON_SCHEMA,
    ShadowObservationAttestation,
)
from trading_bot.portfolio_manager.supervised_execution import (
    SupervisedExecutionStore,
)

_NY = ZoneInfo("America/New_York")
# Wednesday 2026-04-08 11:00 ET (15:00 UTC) — inside NYSE regular hours.
_IN_WINDOW_UTC = datetime(2026, 4, 8, 15, 0, tzinfo=UTC)
# Wednesday 2026-04-08 17:00 ET (21:00 UTC) — after hours.
_AFTER_HOURS_UTC = datetime(2026, 4, 8, 21, 0, tzinfo=UTC)
_VALUATION_SESSION = date(2026, 4, 7)


class FakeBrokerTransport:
    """In-memory fake BrokerExecutionTransport with zero network calls."""

    def __init__(self) -> None:
        self.review_calls: list[dict[str, object]] = []
        self.place_calls: list[dict[str, object]] = []
        self.cancel_calls: list[dict[str, object]] = []
        self._order_seq = 0

    def review_equity_order(self, **kwargs: object) -> Mapping[str, object]:
        self.review_calls.append(dict(kwargs))
        return {"ok": True, "status": "approved", "symbol": kwargs.get("symbol")}

    def place_equity_order(self, **kwargs: object) -> Mapping[str, object]:
        self.place_calls.append(dict(kwargs))
        self._order_seq += 1
        return {
            "order_id": f"rh-pilot-order-{self._order_seq}",
            "status": "submitted",
        }

    def cancel_equity_order(self, **kwargs: object) -> Mapping[str, object]:
        self.cancel_calls.append(dict(kwargs))
        return {"ok": True, "status": "cancelled"}


def _make_low_turn_packet_and_admission(
    *,
    valuation_session: date = _VALUATION_SESSION,
    as_of_utc: datetime = _IN_WINDOW_UTC,
) -> tuple[omi.OperationalMarketInputAdmission, omi.OperationalDualBasisPacket]:
    """Build a packet where SPY > SMA200 (risk-on), QQQ < SMA200 (risk-off -> SHY)."""
    scope = omi.resolve_operational_market_input_scope(
        valuation_session=valuation_session,
        as_of_utc=as_of_utc,
    )
    sessions = scope.expected_signal_sessions
    # SPY trends up (above SMA200), QQQ trends down (below SMA200),
    # SHY trends slightly up (beats IEF over 63d safe-haven lookback).
    slopes = {
        "SPY": Decimal("0.20"),
        "QQQ": Decimal("-0.20"),
        "SHY": Decimal("0.05"),
        "IEF": Decimal("-0.05"),
    }
    raw_closes = {
        "SPY": Decimal("520.00"),
        "QQQ": Decimal("440.00"),
        "SHY": Decimal("82.00"),
        "IEF": Decimal("95.00"),
    }

    signal_series_list: list[omi.OperationalSymbolSeries] = []
    exec_series_list: list[omi.OperationalSymbolSeries] = []
    for sym in LOW_TURN_DUAL_TREND_UNIVERSE:
        slope = slopes[sym]
        base = Decimal("200.00")
        sig_bars: list[omi.OperationalDailyBar] = []
        for idx, sess in enumerate(sessions):
            ts_utc = datetime(
                sess.year, sess.month, sess.day, 0, 0, tzinfo=_NY
            ).astimezone(UTC)
            close = (base + Decimal(idx) * slope).quantize(Decimal("0.01"))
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
        raw_close = raw_closes[sym]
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
                        high=raw_close + Decimal("0.50"),
                        low=raw_close - Decimal("0.50"),
                        close=raw_close,
                        volume=500_000,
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
        universe=LOW_TURN_DUAL_TREND_UNIVERSE,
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


_RAW_ACCOUNT_NUMBER = "RH-TEST-PILOT-987654"
_ACCOUNT_FINGERPRINT = hashlib.sha256(_RAW_ACCOUNT_NUMBER.encode("utf-8")).hexdigest()
_TEST_ATTESTATION = ShadowObservationAttestation(
    account_fingerprint=_ACCOUNT_FINGERPRINT,
    schema_baseline_attempt_id="a" * 32,
    account_scope_attempt_id="b" * 32,
    account_scope_evidence_sha256="c" * 64,
    account_scope_receipt_sha256="d" * 64,
)


def _write_shadow_observation_json(
    path: Path,
    *,
    observed_at: datetime = _IN_WINDOW_UTC,
    cash: str = "100.00",
) -> Path:
    observed_iso = observed_at.isoformat().replace("+00:00", "Z")
    quote_prices = {
        "SPY": "520.50",
        "QQQ": "440.25",
        "SHY": "82.10",
        "IEF": "95.05",
    }
    market_quote_payloads = [
        {
            "data": {
                "results": [
                    {
                        "quote": {
                            "symbol": sym,
                            "instrument_id": f"inst-{sym}",
                            "last_trade_price": price,
                            "last_trade_price_source": "consolidated",
                            "bid_price": price,
                            "bid_size": 100,
                            "ask_price": price,
                            "ask_size": 100,
                            "previous_close": price,
                            "adjusted_previous_close": price,
                            "previous_close_date": "2026-04-07",
                            "has_traded": True,
                            "trading_halted": False,
                            "state": "active",
                            "venue_ask_time": observed_iso,
                            "venue_bid_time": observed_iso,
                            "venue_last_trade_time": observed_iso,
                            "updated_at": observed_iso,
                        }
                    }
                    for sym, price in quote_prices.items()
                ]
            }
        }
    ]
    artifact = {
        "schema": _SHADOW_JSON_SCHEMA,
        "observed_at": observed_iso,
        "account_fingerprint": _ACCOUNT_FINGERPRINT,
        "account_payload": {
            "data": {
                "accounts": [
                    {
                        "account_number": _RAW_ACCOUNT_NUMBER,
                        "account_type": "individual",
                        "agentic_allowed": True,
                    }
                ]
            }
        },
        "portfolio_payload": {
            "data": {
                "total_value": cash,
                "cash": cash,
                "equity_value": "0.00",
                "currency": "USD",
                "buying_power": {
                    "buying_power": cash,
                    "unleveraged_buying_power": cash,
                    "display_currency": "USD",
                },
            }
        },
        "position_pages": [{"data": {"positions": []}}],
        "order_pages": [{"data": {"orders": []}}],
        "quote_payloads": [],
        "market_quote_payloads": market_quote_payloads,
        "allow_missing_position_cursor": True,
        "allow_missing_order_cursor": True,
    }
    path.write_text(json.dumps(artifact), encoding="utf-8")
    return path


def _patch_packet_admission(
    monkeypatch: pytest.MonkeyPatch,
    *,
    as_of_utc: datetime = _IN_WINDOW_UTC,
) -> None:
    admission, packet = _make_low_turn_packet_and_admission(as_of_utc=as_of_utc)
    monkeypatch.setattr(
        pilot,
        "admit_operational_market_input_packet",
        lambda *args, **kwargs: (admission, packet),
    )
    monkeypatch.setattr(
        pilot,
        "q6_accepted_account_scope_attestation",
        lambda: _TEST_ATTESTATION,
    )


def test_review_only_default_fractional_low_turn_dual_trend(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_packet_admission(monkeypatch)
    obs_file = _write_shadow_observation_json(tmp_path / "obs.json", cash="100.00")
    fake_transport = FakeBrokerTransport()

    result = pilot.run_supervised_pilot(
        action="review-only",
        state_root=tmp_path / "state",
        packet_dir=tmp_path / "packet",
        observation_file=obs_file,
        strategy="low_turn_dual_trend",
        allow_fractional_shares=True,
        now_utc=_IN_WINDOW_UTC,
        transport=fake_transport,
    )

    assert result["ok"] is True
    assert result["action"] == "review-only"
    assert result["orders_placed"] == 0
    assert result["live_order_dispatch_enabled"] is False
    assert result["trading_window_open"] is True
    assert result["kill_switch_engaged"] is False
    assert result["reconciliation_clean"] is True

    intents = result["intents"]
    assert isinstance(intents, list)
    by_symbol = {item["symbol"]: item for item in intents}
    assert set(by_symbol) == {"SPY", "SHY"}
    assert by_symbol["SPY"]["order_type"] == "market"
    assert by_symbol["SPY"]["dollar_amount"] == "49.99"
    assert by_symbol["SHY"]["order_type"] == "market"
    assert by_symbol["SHY"]["dollar_amount"] == "47.70"
    assert len(fake_transport.review_calls) == 0
    assert len(fake_transport.place_calls) == 0


def test_review_only_with_broker_review_never_places_orders(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_packet_admission(monkeypatch)
    obs_file = _write_shadow_observation_json(tmp_path / "obs.json", cash="100.00")
    fake_transport = FakeBrokerTransport()

    result = pilot.run_supervised_pilot(
        action="review-only",
        state_root=tmp_path / "state",
        packet_dir=tmp_path / "packet",
        observation_file=obs_file,
        broker_review=True,
        now_utc=_IN_WINDOW_UTC,
        transport=fake_transport,
    )

    assert result["orders_placed"] == 0
    assert result["live_order_dispatch_enabled"] is False
    assert len(fake_transport.review_calls) == 2
    assert len(fake_transport.place_calls) == 0


@pytest.mark.parametrize(
    ("flags", "expected_error"),
    [
        (
            {
                "execute_live_orders": False,
                "owner_live_consent": True,
                "live_order_dispatch_enabled": True,
            },
            "MISSING_EXECUTE_LIVE_ORDERS_FLAG",
        ),
        (
            {
                "execute_live_orders": True,
                "owner_live_consent": False,
                "live_order_dispatch_enabled": True,
            },
            "MISSING_OWNER_LIVE_CONSENT_FLAG",
        ),
        (
            {
                "execute_live_orders": True,
                "owner_live_consent": True,
                "live_order_dispatch_enabled": False,
            },
            "LIVE_ORDER_DISPATCH_DISABLED",
        ),
    ],
)
def test_execute_live_fails_closed_without_all_three_consent_flags(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    flags: dict[str, bool],
    expected_error: str,
) -> None:
    _patch_packet_admission(monkeypatch)
    obs_file = _write_shadow_observation_json(tmp_path / "obs.json", cash="100.00")
    fake_transport = FakeBrokerTransport()

    with pytest.raises(pilot.SupervisedPilotCliError, match=expected_error):
        pilot.run_supervised_pilot(
            action="execute-live",
            state_root=tmp_path / "state",
            packet_dir=tmp_path / "packet",
            observation_file=obs_file,
            now_utc=_IN_WINDOW_UTC,
            transport=fake_transport,
            confirm_order_fn=lambda intent, review: pilot.expected_confirmation_phrase(
                intent
            ),
            **flags,
        )

    assert len(fake_transport.review_calls) == 0
    assert len(fake_transport.place_calls) == 0


def test_execute_live_fails_closed_outside_trading_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_packet_admission(monkeypatch, as_of_utc=_AFTER_HOURS_UTC)
    obs_file = _write_shadow_observation_json(
        tmp_path / "obs.json", observed_at=_AFTER_HOURS_UTC, cash="100.00"
    )
    fake_transport = FakeBrokerTransport()

    with pytest.raises(pilot.SupervisedPilotCliError, match="OUTSIDE_TRADING_WINDOW"):
        pilot.run_supervised_pilot(
            action="execute-live",
            state_root=tmp_path / "state",
            packet_dir=tmp_path / "packet",
            observation_file=obs_file,
            execute_live_orders=True,
            owner_live_consent=True,
            live_order_dispatch_enabled=True,
            now_utc=_AFTER_HOURS_UTC,
            transport=fake_transport,
            confirm_order_fn=lambda intent, review: pilot.expected_confirmation_phrase(
                intent
            ),
        )

    assert len(fake_transport.review_calls) == 0
    assert len(fake_transport.place_calls) == 0


def test_engage_kill_switch_persists_and_blocks_execute_live(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_packet_admission(monkeypatch)
    obs_file = _write_shadow_observation_json(tmp_path / "obs.json", cash="100.00")
    state_root = tmp_path / "state"
    fake_transport = FakeBrokerTransport()

    ks_result = pilot.run_supervised_pilot(
        action="engage-kill-switch",
        state_root=state_root,
        kill_switch_reason="PILOT_DRILL_STOP",
        now_utc=_IN_WINDOW_UTC,
    )
    assert ks_result["ok"] is True
    assert ks_result["kill_switch_engaged"] is True
    assert ks_result["kill_switch_reason"] == "PILOT_DRILL_STOP"
    assert ks_result["orders_placed"] == 0

    store = SupervisedExecutionStore(state_root, _TEST_ATTESTATION.account_fingerprint)
    assert store.kill_switch_state().engaged is True

    with pytest.raises(pilot.SupervisedPilotCliError, match="KILL_SWITCH_ENGAGED"):
        pilot.run_supervised_pilot(
            action="execute-live",
            state_root=state_root,
            packet_dir=tmp_path / "packet",
            observation_file=obs_file,
            execute_live_orders=True,
            owner_live_consent=True,
            live_order_dispatch_enabled=True,
            now_utc=_IN_WINDOW_UTC,
            transport=fake_transport,
            confirm_order_fn=lambda intent, review: pilot.expected_confirmation_phrase(
                intent
            ),
        )

    assert len(fake_transport.review_calls) == 0
    assert len(fake_transport.place_calls) == 0


def test_execute_live_fails_closed_on_hard_cap_and_order_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_packet_admission(monkeypatch)
    obs_file = _write_shadow_observation_json(tmp_path / "obs.json", cash="100.00")
    fake_transport = FakeBrokerTransport()

    # Exceeds non-overridable PILOT_HARD_MAX_ORDER_NOTIONAL ($250.00).
    with pytest.raises(
        pilot.SupervisedPilotCliError, match="MAX_ORDER_NOTIONAL_EXCEEDS_PILOT_HARD_CAP"
    ):
        pilot.run_supervised_pilot(
            action="execute-live",
            state_root=tmp_path / "state",
            packet_dir=tmp_path / "packet",
            observation_file=obs_file,
            max_order_notional=Decimal("250.01"),
            execute_live_orders=True,
            owner_live_consent=True,
            live_order_dispatch_enabled=True,
            now_utc=_IN_WINDOW_UTC,
            transport=fake_transport,
        )

    # Intent is $45.00, cap is $40.00 -> fails closed.
    with pytest.raises(
        pilot.SupervisedPilotCliError, match="ORDER_NOTIONAL_EXCEEDS_PILOT_CAP"
    ):
        pilot.run_supervised_pilot(
            action="execute-live",
            state_root=tmp_path / "state",
            packet_dir=tmp_path / "packet",
            observation_file=obs_file,
            max_order_notional=Decimal("40.00"),
            execute_live_orders=True,
            owner_live_consent=True,
            live_order_dispatch_enabled=True,
            now_utc=_IN_WINDOW_UTC,
            transport=fake_transport,
        )

    assert len(fake_transport.place_calls) == 0


def test_execute_live_dispatches_on_exact_phrase_and_deduplicates_on_replay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_packet_admission(monkeypatch)
    obs_file = _write_shadow_observation_json(tmp_path / "obs.json", cash="100.00")
    state_root = tmp_path / "state"
    fake_transport = FakeBrokerTransport()
    seen_phrases: list[str] = []

    def _approve(
        intent: pilot.SupervisedOrderIntent, review: Mapping[str, object] | None
    ) -> str:
        assert review is not None and review.get("ok") is True
        phrase = pilot.expected_confirmation_phrase(intent)
        seen_phrases.append(phrase)
        return phrase

    first = pilot.run_supervised_pilot(
        action="execute-live",
        state_root=state_root,
        packet_dir=tmp_path / "packet",
        observation_file=obs_file,
        execute_live_orders=True,
        owner_live_consent=True,
        live_order_dispatch_enabled=True,
        now_utc=_IN_WINDOW_UTC,
        transport=fake_transport,
        confirm_order_fn=_approve,
    )

    assert first["ok"] is True
    assert first["orders_placed"] == 2
    assert first["live_order_dispatch_enabled"] is True
    assert len(fake_transport.place_calls) == 2
    assert set(seen_phrases) == {
        "APPROVE LIVE ORDER SPY $49.99",
        "APPROVE LIVE ORDER SHY $47.70",
    }

    # Replay of exact same preview/observation deduplicates with zero new placements.
    replay = pilot.run_supervised_pilot(
        action="execute-live",
        state_root=state_root,
        packet_dir=tmp_path / "packet",
        observation_file=obs_file,
        execute_live_orders=True,
        owner_live_consent=True,
        live_order_dispatch_enabled=True,
        now_utc=_IN_WINDOW_UTC,
        transport=fake_transport,
        confirm_order_fn=_approve,
    )
    assert replay["orders_placed"] == 0
    assert len(fake_transport.place_calls) == 2
    dispatch_results = replay["dispatch_results"]
    assert isinstance(dispatch_results, list)
    assert all(item["reason"] == "DUPLICATE_ORDER_INTENT" for item in dispatch_results)


def test_execute_live_wrong_confirmation_phrase_aborts_with_zero_placements(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_packet_admission(monkeypatch)
    obs_file = _write_shadow_observation_json(tmp_path / "obs.json", cash="100.00")
    fake_transport = FakeBrokerTransport()

    result = pilot.run_supervised_pilot(
        action="execute-live",
        state_root=tmp_path / "state",
        packet_dir=tmp_path / "packet",
        observation_file=obs_file,
        execute_live_orders=True,
        owner_live_consent=True,
        live_order_dispatch_enabled=True,
        now_utc=_IN_WINDOW_UTC,
        transport=fake_transport,
        confirm_order_fn=lambda intent, review: "YES",
    )

    assert result["orders_placed"] == 0
    assert len(fake_transport.place_calls) == 0
    dispatch_results = result["dispatch_results"]
    assert isinstance(dispatch_results, list)
    assert len(dispatch_results) == 1
    assert dispatch_results[0]["status"] == "ABORTED_BY_OPERATOR"
    assert dispatch_results[0]["reason"] == "CONFIRMATION_PHRASE_MISMATCH"


def test_cli_main_review_only_outputs_redacted_json(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _patch_packet_admission(monkeypatch)
    obs_file = _write_shadow_observation_json(tmp_path / "obs.json", cash="100.00")

    exit_code = pilot.main(
        [
            "--action",
            "review-only",
            "--state-root",
            str(tmp_path / "state"),
            "--packet-dir",
            str(tmp_path / "packet"),
            "--observation-file",
            str(obs_file),
        ],
        now_utc=_IN_WINDOW_UTC,
    )
    assert exit_code == 0
    captured = capsys.readouterr()
    assert _RAW_ACCOUNT_NUMBER not in captured.out
    payload = json.loads(captured.out)
    assert payload["ok"] is True
    assert payload["orders_placed"] == 0
    assert payload["live_order_dispatch_enabled"] is False
    assert payload["account_fingerprint"] == _ACCOUNT_FINGERPRINT
