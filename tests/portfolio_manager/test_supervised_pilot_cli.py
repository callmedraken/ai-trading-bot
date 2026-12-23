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


# Saturday 2026-04-11 22:00 ET (Sunday 2026-04-12 02:00 UTC) — weekend off-hours.
_SATURDAY_NIGHT_UTC = datetime(2026, 4, 12, 2, 0, tzinfo=UTC)
# Monday 2026-04-13 09:35 ET (13:35 UTC) — open NYSE trading window (5m buffer).
_MONDAY_OPEN_UTC = datetime(2026, 4, 13, 13, 35, tzinfo=UTC)
# Tuesday 2026-04-14 09:35 ET (13:35 UTC) — past primed Monday session.
_TUESDAY_OPEN_UTC = datetime(2026, 4, 14, 13, 35, tzinfo=UTC)
_FRIDAY_VALUATION_SESSION = date(2026, 4, 10)


class _FakeClock:
    """Deterministic step-wise UTC clock for standby tests (zero real sleeping)."""

    def __init__(self, timestamps: list[datetime]) -> None:
        self._timestamps = list(timestamps)
        self._index = 0

    def __call__(self) -> datetime:
        current = self._timestamps[min(self._index, len(self._timestamps) - 1)]
        if self._index < len(self._timestamps) - 1:
            self._index += 1
        return current


def test_prime_review_weekend_standby_wakes_monday_and_reviews_with_zero_orders(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    admission, packet = _make_low_turn_packet_and_admission(
        valuation_session=_FRIDAY_VALUATION_SESSION,
        as_of_utc=_MONDAY_OPEN_UTC,
    )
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

    clock = _FakeClock(
        [
            _SATURDAY_NIGHT_UTC,
            datetime(2026, 4, 13, 13, 0, tzinfo=UTC),  # Monday 09:00 ET pre-market
            _MONDAY_OPEN_UTC,  # Monday 09:35 ET open trading window
        ]
    )
    slept: list[float] = []
    refreshed_at: list[datetime] = []

    def _refresh(now: datetime) -> tuple[Path, Path]:
        refreshed_at.append(now)
        obs = _write_shadow_observation_json(
            tmp_path / "refreshed_obs.json", observed_at=now, cash="100.00"
        )
        return tmp_path / "refreshed_packet", obs

    fake_transport = FakeBrokerTransport()
    result = pilot.run_supervised_pilot(
        action="prime-review",
        state_root=tmp_path / "state",
        strategy="low_turn_dual_trend",
        allow_fractional_shares=True,
        poll_interval_seconds=15.0,
        clock=clock,
        sleep_fn=slept.append,
        refresh_inputs_fn=_refresh,
        transport=fake_transport,
    )

    assert result["ok"] is True
    assert result["action"] == "prime-review"
    assert result["primed_target_session"] == "2026-04-13"
    assert result["waited_cycles"] == 2
    assert slept == [15.0, 15.0]
    assert refreshed_at == [_MONDAY_OPEN_UTC]
    assert result["orders_placed"] == 0
    assert result["live_order_dispatch_enabled"] is False
    assert len(fake_transport.review_calls) == 2
    assert len(fake_transport.place_calls) == 0

    intents = result["intents"]
    assert isinstance(intents, list)
    by_symbol = {item["symbol"]: item for item in intents}
    assert set(by_symbol) == {"SPY", "SHY"}
    assert by_symbol["SPY"]["order_type"] == "market"
    assert by_symbol["SHY"]["order_type"] == "market"
    assert isinstance(result["broker_reviews"], list)
    assert len(result["broker_reviews"]) == 2


def test_prime_review_halts_cleanly_on_kill_switch_during_standby(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        pilot,
        "q6_accepted_account_scope_attestation",
        lambda: _TEST_ATTESTATION,
    )
    state_root = tmp_path / "state"
    store = SupervisedExecutionStore(state_root, _TEST_ATTESTATION.account_fingerprint)
    clock = _FakeClock(
        [
            _SATURDAY_NIGHT_UTC,
            datetime(2026, 4, 12, 12, 0, tzinfo=UTC),
            _MONDAY_OPEN_UTC,
        ]
    )
    fake_transport = FakeBrokerTransport()
    refresh_calls = 0

    def _sleep_and_engage_kill_switch(seconds: float) -> None:
        assert seconds == 30.0
        store.engage_kill_switch(
            "WEEKEND_OPERATOR_STOP",
            actor="owner",
            at=datetime(2026, 4, 12, 12, 0, tzinfo=UTC),
        )

    def _refresh(now: datetime) -> tuple[Path, Path]:
        nonlocal refresh_calls
        refresh_calls += 1
        return tmp_path / "pkt", tmp_path / "obs.json"

    result = pilot.run_supervised_pilot(
        action="prime-review",
        state_root=state_root,
        clock=clock,
        sleep_fn=_sleep_and_engage_kill_switch,
        refresh_inputs_fn=_refresh,
        transport=fake_transport,
    )

    assert result["ok"] is False
    assert result["action"] == "prime-review"
    assert result["status"] == "HALT_KILL_SWITCH"
    assert result["reason"] == "WEEKEND_OPERATOR_STOP"
    assert result["kill_switch_engaged"] is True
    assert result["waited_cycles"] == 1
    assert result["orders_placed"] == 0
    assert refresh_calls == 0
    assert len(fake_transport.review_calls) == 0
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
def test_prime_live_fails_closed_without_all_three_consent_flags(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    flags: dict[str, bool],
    expected_error: str,
) -> None:
    monkeypatch.setattr(
        pilot,
        "q6_accepted_account_scope_attestation",
        lambda: _TEST_ATTESTATION,
    )
    slept: list[float] = []
    fake_transport = FakeBrokerTransport()

    with pytest.raises(pilot.SupervisedPilotCliError, match=expected_error):
        pilot.run_supervised_pilot(
            action="prime-live",
            state_root=tmp_path / "state",
            clock=_FakeClock([_SATURDAY_NIGHT_UTC]),
            sleep_fn=slept.append,
            transport=fake_transport,
            confirm_prime_fn=lambda phrase, ctx: phrase,
            **flags,
        )

    assert slept == []
    assert len(fake_transport.review_calls) == 0
    assert len(fake_transport.place_calls) == 0


def test_prime_live_fails_closed_on_wrong_priming_phrase_before_standby(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        pilot,
        "q6_accepted_account_scope_attestation",
        lambda: _TEST_ATTESTATION,
    )
    slept: list[float] = []
    fake_transport = FakeBrokerTransport()

    with pytest.raises(
        pilot.SupervisedPilotCliError, match="PRIME_CONFIRMATION_PHRASE_MISMATCH"
    ):
        pilot.run_supervised_pilot(
            action="prime-live",
            state_root=tmp_path / "state",
            execute_live_orders=True,
            owner_live_consent=True,
            live_order_dispatch_enabled=True,
            clock=_FakeClock([_SATURDAY_NIGHT_UTC]),
            sleep_fn=slept.append,
            transport=fake_transport,
            confirm_prime_fn=lambda phrase, ctx: "YES ARM IT",
        )

    assert slept == []
    assert len(fake_transport.review_calls) == 0
    assert len(fake_transport.place_calls) == 0


def test_prime_live_weekend_standby_executes_once_and_deduplicates_on_replay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    admission, packet = _make_low_turn_packet_and_admission(
        valuation_session=_FRIDAY_VALUATION_SESSION,
        as_of_utc=_MONDAY_OPEN_UTC,
    )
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

    state_root = tmp_path / "state"
    fake_transport = FakeBrokerTransport()
    seen_prime_phrases: list[str] = []

    def _confirm_prime(phrase: str, ctx: Mapping[str, object]) -> str:
        seen_prime_phrases.append(phrase)
        return phrase

    def _refresh(now: datetime) -> tuple[Path, Path]:
        obs = _write_shadow_observation_json(
            tmp_path / "refreshed_live_obs.json", observed_at=now, cash="100.00"
        )
        return tmp_path / "refreshed_live_packet", obs

    slept: list[float] = []
    first = pilot.run_supervised_pilot(
        action="prime-live",
        state_root=state_root,
        strategy="low_turn_dual_trend",
        execute_live_orders=True,
        owner_live_consent=True,
        live_order_dispatch_enabled=True,
        clock=_FakeClock([_SATURDAY_NIGHT_UTC, _MONDAY_OPEN_UTC]),
        sleep_fn=slept.append,
        refresh_inputs_fn=_refresh,
        transport=fake_transport,
        confirm_prime_fn=_confirm_prime,
    )

    expected_phrase = (
        "PRIME LIVE PILOT low_turn_dual_trend "
        "MAX_ORDER=$50.00 MAX_SESSION=$100.00 SESSION=2026-04-13"
    )
    assert seen_prime_phrases == [expected_phrase]
    assert first["ok"] is True
    assert first["action"] == "prime-live"
    assert first["primed_target_session"] == "2026-04-13"
    assert first["waited_cycles"] == 1
    assert slept == [30.0]
    assert first["orders_placed"] == 2
    assert first["live_order_dispatch_enabled"] is True
    assert len(fake_transport.place_calls) == 2

    # Replay for the exact same refreshed Monday open deduplicates cleanly.
    replay = pilot.run_supervised_pilot(
        action="prime-live",
        state_root=state_root,
        strategy="low_turn_dual_trend",
        execute_live_orders=True,
        owner_live_consent=True,
        live_order_dispatch_enabled=True,
        clock=_FakeClock([_MONDAY_OPEN_UTC]),
        sleep_fn=slept.append,
        refresh_inputs_fn=_refresh,
        transport=fake_transport,
        confirm_prime_fn=_confirm_prime,
    )
    assert replay["orders_placed"] == 0
    assert len(fake_transport.place_calls) == 2
    dispatch_results = replay["dispatch_results"]
    assert isinstance(dispatch_results, list)
    assert all(item["reason"] == "DUPLICATE_ORDER_INTENT" for item in dispatch_results)


def test_prime_live_fails_closed_if_primed_session_expired(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        pilot,
        "q6_accepted_account_scope_attestation",
        lambda: _TEST_ATTESTATION,
    )
    fake_transport = FakeBrokerTransport()
    refresh_calls = 0

    def _refresh(now: datetime) -> tuple[Path, Path]:
        nonlocal refresh_calls
        refresh_calls += 1
        return tmp_path / "pkt", tmp_path / "obs.json"

    with pytest.raises(pilot.SupervisedPilotCliError, match="PRIMED_SESSION_EXPIRED"):
        pilot.run_supervised_pilot(
            action="prime-live",
            state_root=tmp_path / "state",
            execute_live_orders=True,
            owner_live_consent=True,
            live_order_dispatch_enabled=True,
            clock=_FakeClock([_SATURDAY_NIGHT_UTC, _TUESDAY_OPEN_UTC]),
            sleep_fn=lambda _: None,
            refresh_inputs_fn=_refresh,
            transport=fake_transport,
            confirm_prime_fn=lambda phrase, ctx: phrase,
        )

    assert refresh_calls == 0
    assert len(fake_transport.review_calls) == 0
    assert len(fake_transport.place_calls) == 0


def test_prime_live_halts_cleanly_on_kill_switch_during_standby(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        pilot,
        "q6_accepted_account_scope_attestation",
        lambda: _TEST_ATTESTATION,
    )
    state_root = tmp_path / "state"
    store = SupervisedExecutionStore(state_root, _TEST_ATTESTATION.account_fingerprint)
    fake_transport = FakeBrokerTransport()
    refresh_calls = 0

    def _sleep_and_engage_kill_switch(_seconds: float) -> None:
        store.engage_kill_switch(
            "LIVE_STANDBY_ABORT",
            actor="owner",
            at=datetime(2026, 4, 12, 12, 0, tzinfo=UTC),
        )

    def _refresh(now: datetime) -> tuple[Path, Path]:
        nonlocal refresh_calls
        refresh_calls += 1
        return tmp_path / "pkt", tmp_path / "obs.json"

    result = pilot.run_supervised_pilot(
        action="prime-live",
        state_root=state_root,
        execute_live_orders=True,
        owner_live_consent=True,
        live_order_dispatch_enabled=True,
        clock=_FakeClock(
            [
                _SATURDAY_NIGHT_UTC,
                datetime(2026, 4, 12, 12, 0, tzinfo=UTC),
                _MONDAY_OPEN_UTC,
            ]
        ),
        sleep_fn=_sleep_and_engage_kill_switch,
        refresh_inputs_fn=_refresh,
        transport=fake_transport,
        confirm_prime_fn=lambda phrase, ctx: phrase,
    )

    assert result["ok"] is False
    assert result["action"] == "prime-live"
    assert result["status"] == "HALT_KILL_SWITCH"
    assert result["reason"] == "LIVE_STANDBY_ABORT"
    assert result["kill_switch_engaged"] is True
    assert result["waited_cycles"] == 1
    assert result["orders_placed"] == 0
    assert refresh_calls == 0
    assert len(fake_transport.review_calls) == 0
    assert len(fake_transport.place_calls) == 0


def test_poll_interval_seconds_must_be_positive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        pilot,
        "q6_accepted_account_scope_attestation",
        lambda: _TEST_ATTESTATION,
    )
    with pytest.raises(
        pilot.SupervisedPilotCliError, match="INVALID_POLL_INTERVAL_SECONDS"
    ):
        pilot.run_supervised_pilot(
            action="prime-review",
            state_root=tmp_path / "state",
            poll_interval_seconds=0.0,
            clock=_FakeClock([_SATURDAY_NIGHT_UTC]),
        )


def test_prime_live_refreshes_clock_after_input_refresh_avoiding_future_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Observation stamped during refresh_inputs_fn must not fail as future."""
    from datetime import timedelta

    admission, packet = _make_low_turn_packet_and_admission(
        valuation_session=_FRIDAY_VALUATION_SESSION,
        as_of_utc=_MONDAY_OPEN_UTC,
    )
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
    t_wake = _MONDAY_OPEN_UTC
    t_obs = t_wake + timedelta(seconds=18)
    t_after_refresh = t_wake + timedelta(seconds=20)
    clock = _FakeClock([t_wake, t_after_refresh])

    def _refresh(_now: datetime) -> tuple[Path, Path]:
        obs = _write_shadow_observation_json(
            tmp_path / "refreshed_future_obs.json",
            observed_at=t_obs,
            cash="100.00",
        )
        return tmp_path / "refreshed_future_packet", obs

    target_session = t_wake.astimezone(ZoneInfo("America/New_York")).date()
    phrase = pilot.expected_prime_live_phrase(
        "low_turn_dual_trend",
        max_order_notional=Decimal("50.00"),
        max_session_notional=Decimal("100.00"),
        target_session_date=target_session,
    )
    transport = FakeBrokerTransport()
    result = pilot.run_supervised_pilot(
        action="prime-live",
        state_root=tmp_path / "state",
        strategy="low_turn_dual_trend",
        allow_fractional_shares=True,
        max_order_notional=Decimal("50.00"),
        max_session_notional=Decimal("100.00"),
        max_orders_per_session=2,
        execute_live_orders=True,
        owner_live_consent=True,
        live_order_dispatch_enabled=True,
        transport=transport,
        confirm_prime_fn=lambda _req, _ctx: phrase,
        clock=clock,
        sleep_fn=lambda _s: None,
        refresh_inputs_fn=_refresh,
    )
    assert result["ok"] is True
    assert result["orders_placed"] == 2


def _make_pm_observation(
    *,
    observed_at: datetime,
    cash: Decimal,
    unleveraged_buying_power: Decimal,
    broker_equity: Decimal,
    positions: tuple[object, ...] = (),
    orders: tuple[object, ...] = (),
):
    from trading_bot.portfolio_manager.models import (
        ObservationCoverage,
        ObservationProvenance,
        OrderCoverage,
        PortfolioObservation,
    )

    return PortfolioObservation(
        account_fingerprint=_TEST_ATTESTATION.account_fingerprint,
        provenance=ObservationProvenance.ROBINHOOD_READ_ONLY,
        observed_at=observed_at,
        cash=cash,
        buying_power=unleveraged_buying_power,
        unleveraged_buying_power=unleveraged_buying_power,
        broker_reported_equity=broker_equity,
        positions=positions,  # type: ignore[arg-type]
        orders=orders,  # type: ignore[arg-type]
        coverage=ObservationCoverage(
            account_bound=True,
            portfolio_complete=True,
            positions_complete=True,
            quotes_complete=True,
            pagination_complete=True,
            order_scope=OrderCoverage.ROBINHOOD_AGENTIC_BOUNDED,
        ),
    )


def test_build_pilot_intents_sell_first_min_trade_and_dust_control() -> None:
    from uuid import uuid4

    from trading_bot.domain import Symbol
    from trading_bot.portfolio_manager.models import PositionObservation
    from trading_bot.portfolio_manager.risk import RiskDisposition, RiskEvaluation
    from trading_bot.portfolio_manager.shadow_preview import (
        ShadowPortfolioSnapshot,
        ShadowRiskPreview,
    )

    obs = _make_pm_observation(
        observed_at=_IN_WINDOW_UTC,
        cash=Decimal("50.00"),
        unleveraged_buying_power=Decimal("50.00"),
        broker_equity=Decimal("63.00"),
        positions=(
            PositionObservation(
                symbol=Symbol("QQQ"),
                quantity=Decimal("0.010000"),
                available_to_sell=Decimal("0.010000"),
                average_cost=Decimal("300.00"),
                current_price=Decimal("300.00"),
                price_observed_at=_IN_WINDOW_UTC,
            ),
            PositionObservation(
                symbol=Symbol("IEF"),
                quantity=Decimal("0.100000"),
                available_to_sell=Decimal("0.100000"),
                average_cost=Decimal("100.00"),
                current_price=Decimal("100.00"),
                price_observed_at=_IN_WINDOW_UTC,
            ),
        ),
    )
    shadow_snapshot = object.__new__(ShadowPortfolioSnapshot)
    object.__setattr__(shadow_snapshot, "observation", obs)

    evaluations = (
        # Small drift BUY ($3.00 < $5.00 min_trade_notional) -> skipped
        RiskEvaluation(
            recommendation_id=uuid4(),
            symbol=Symbol("SHY"),
            disposition=RiskDisposition.PREVIEW_APPROVED,
            codes=(),
            price=Decimal("80.00"),
            order_side="BUY",
            order_quantity=Decimal("0.0375"),
            estimated_gross_notional=Decimal("3.00"),
            estimated_slippage=Decimal("0"),
            estimated_commission=Decimal("0"),
        ),
        # Normal BUY ($20.00) -> emitted AFTER sells
        RiskEvaluation(
            recommendation_id=uuid4(),
            symbol=Symbol("SPY"),
            disposition=RiskDisposition.PREVIEW_APPROVED,
            codes=(),
            price=Decimal("500.00"),
            order_side="BUY",
            order_quantity=Decimal("0.04"),
            estimated_gross_notional=Decimal("20.00"),
            estimated_slippage=Decimal("0"),
            estimated_commission=Decimal("0"),
        ),
        # Full-exit SELL ($3.00 < $5.00 min_trade_notional) -> STILL emitted
        RiskEvaluation(
            recommendation_id=uuid4(),
            symbol=Symbol("QQQ"),
            disposition=RiskDisposition.PREVIEW_APPROVED,
            codes=(),
            price=Decimal("300.00"),
            order_side="SELL",
            order_quantity=Decimal("0.010000"),
            estimated_gross_notional=Decimal("3.00"),
            estimated_slippage=Decimal("0"),
            estimated_commission=Decimal("0"),
        ),
        # Partial SELL ($9.40 of $10.00 -> $0.60 dust < $1.00) -> bumped to $10.00
        RiskEvaluation(
            recommendation_id=uuid4(),
            symbol=Symbol("IEF"),
            disposition=RiskDisposition.PREVIEW_APPROVED,
            codes=(),
            price=Decimal("100.00"),
            order_side="SELL",
            order_quantity=Decimal("0.094000"),
            estimated_gross_notional=Decimal("9.40"),
            estimated_slippage=Decimal("0"),
            estimated_commission=Decimal("0"),
        ),
    )
    preview = object.__new__(ShadowRiskPreview)
    object.__setattr__(preview, "preview_id", str(uuid4()))
    object.__setattr__(preview, "decision_batch_id", str(uuid4()))
    object.__setattr__(preview, "shadow_snapshot", shadow_snapshot)
    object.__setattr__(preview, "evaluations", evaluations)

    intents = pilot.build_pilot_intents_from_preview(
        preview,
        account_fingerprint=_TEST_ATTESTATION.account_fingerprint,
        allow_fractional_shares=True,
        max_order_notional=Decimal("50.00"),
        min_trade_notional=Decimal("5.00"),
    )
    assert [(i.side, i.symbol.value, i.dollar_amount) for i in intents] == [
        ("SELL", "QQQ", Decimal("3.00")),
        ("SELL", "IEF", Decimal("10.00")),
        ("BUY", "SPY", Decimal("20.00")),
    ]


def _patch_two_phase_rotation_preview(
    monkeypatch: pytest.MonkeyPatch,
    *,
    sell_notional: Decimal = Decimal("45.00"),
    buy_notional: Decimal = Decimal("45.00"),
    include_sell: bool = True,
) -> None:
    from uuid import uuid4

    from trading_bot.domain import Symbol
    from trading_bot.portfolio_manager.risk import RiskDisposition, RiskEvaluation
    from trading_bot.portfolio_manager.shadow_preview import ShadowRiskPreview

    class _RotationPipeline:
        def __init__(self, *args: object, **kwargs: object) -> None:
            del args, kwargs

        def preview(self, shadow_snapshot, *, decision_at):  # noqa: ANN001, ANN202
            del decision_at
            evals: list[RiskEvaluation] = [
                RiskEvaluation(
                    recommendation_id=uuid4(),
                    symbol=Symbol("SPY"),
                    disposition=RiskDisposition.PREVIEW_APPROVED,
                    codes=(),
                    price=Decimal("500.00"),
                    order_side="BUY",
                    order_quantity=(buy_notional / Decimal("500.00")),
                    estimated_gross_notional=buy_notional,
                    estimated_slippage=Decimal("0"),
                    estimated_commission=Decimal("0"),
                ),
            ]
            if include_sell:
                evals.append(
                    RiskEvaluation(
                        recommendation_id=uuid4(),
                        symbol=Symbol("QQQ"),
                        disposition=RiskDisposition.PREVIEW_APPROVED,
                        codes=(),
                        price=Decimal("450.00"),
                        order_side="SELL",
                        order_quantity=(sell_notional / Decimal("450.00")),
                        estimated_gross_notional=sell_notional,
                        estimated_slippage=Decimal("0"),
                        estimated_commission=Decimal("0"),
                    )
                )
            preview = object.__new__(ShadowRiskPreview)
            object.__setattr__(preview, "preview_id", str(uuid4()))
            object.__setattr__(preview, "decision_batch_id", str(uuid4()))
            object.__setattr__(preview, "shadow_snapshot", shadow_snapshot)
            object.__setattr__(preview, "evaluations", tuple(evals))
            return preview, None

    monkeypatch.setattr(
        pilot, "LowTurnDualTrendShadowStrategyPipeline", _RotationPipeline
    )


def _write_invested_qqq_observation_json(
    path: Path,
    *,
    observed_at: datetime = _IN_WINDOW_UTC,
    cash: str = "0.00",
    unleveraged_bp: str = "0.00",
) -> Path:
    _write_shadow_observation_json(path, observed_at=observed_at, cash=cash)
    artifact = json.loads(path.read_text(encoding="utf-8"))
    observed_iso = observed_at.isoformat().replace("+00:00", "Z")
    artifact["portfolio_payload"]["data"]["total_value"] = "100.00"
    artifact["portfolio_payload"]["data"]["cash"] = cash
    artifact["portfolio_payload"]["data"]["equity_value"] = "100.00"
    artifact["portfolio_payload"]["data"]["buying_power"]["buying_power"] = (
        unleveraged_bp
    )
    artifact["portfolio_payload"]["data"]["buying_power"][
        "unleveraged_buying_power"
    ] = unleveraged_bp
    artifact["position_pages"] = [
        {
            "data": {
                "positions": [
                    {
                        "symbol": "QQQ",
                        "type": "long",
                        "asset_type": "etf",
                        "quantity": "0.250000",
                        "shares_available_for_sells": "0.250000",
                        "average_buy_price": "400.00",
                        "updated_at": observed_iso,
                    }
                ]
            }
        }
    ]
    artifact["quote_payloads"] = [
        {
            "data": {
                "results": [
                    {
                        "quote": {
                            "symbol": "QQQ",
                            "instrument_id": "inst-QQQ",
                            "last_trade_price": "400.00",
                            "last_trade_price_source": "consolidated",
                            "bid_price": "400.00",
                            "bid_size": 100,
                            "ask_price": "400.00",
                            "ask_size": 100,
                            "previous_close": "400.00",
                            "adjusted_previous_close": "400.00",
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
                ]
            }
        }
    ]
    path.write_text(json.dumps(artifact), encoding="utf-8")
    return path


def test_two_phase_rebalance_sells_confirm_reobserve_then_buys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two-phase rebalance: SELL -> confirm -> re-observe -> BUY."""
    from datetime import timedelta

    from trading_bot.domain import Symbol
    from trading_bot.portfolio_manager.live_order_lifecycle import (
        LiveOrderLifecyclePolicy,
    )
    from trading_bot.portfolio_manager.models import (
        OrderObservation,
        PortfolioObservation,
        PositionObservation,
    )

    _patch_packet_admission(monkeypatch)
    _patch_two_phase_rotation_preview(monkeypatch)
    obs_file = _write_invested_qqq_observation_json(tmp_path / "obs.json")
    transport = FakeBrokerTransport()
    t0 = _IN_WINDOW_UTC

    def _obs(
        *,
        at: datetime,
        cash: str,
        unlev_bp: str,
        orders: tuple[OrderObservation, ...] = (),
        qqq_qty: str = "0.122222",
        qqq_val: str = "55.00",
        spy_qty: str = "0",
        spy_val: str = "0",
    ) -> PortfolioObservation:
        positions = [
            PositionObservation(
                symbol=Symbol("QQQ"),
                quantity=Decimal(qqq_qty),
                available_to_sell=Decimal(qqq_qty),
                average_cost=Decimal("450.00"),
                current_price=Decimal("450.00"),
                price_observed_at=at,
            )
        ]
        if Decimal(spy_qty) > 0:
            positions.append(
                PositionObservation(
                    symbol=Symbol("SPY"),
                    quantity=Decimal(spy_qty),
                    available_to_sell=Decimal(spy_qty),
                    average_cost=Decimal("500.00"),
                    current_price=Decimal("500.00"),
                    price_observed_at=at,
                )
            )
        return _make_pm_observation(
            observed_at=at,
            cash=Decimal(cash),
            unleveraged_buying_power=Decimal(unlev_bp),
            broker_equity=Decimal("100.00"),
            positions=tuple(positions),
            orders=orders,
        )

    obs_iter = iter(
        [
            # Phase 1 SELL lifecycle poll -> filled
            _obs(
                at=t0 + timedelta(seconds=2),
                cash="45.00",
                unlev_bp="45.00",
                orders=(
                    OrderObservation(
                        order_id="rh-pilot-order-1",
                        symbol=Symbol("QQQ"),
                        side="SELL",
                        state="filled",
                        quantity=None,
                        filled_quantity=Decimal("0.100000"),
                        created_at=t0,
                    ),
                ),
            ),
            # Phase 1 SELL post-trade reconciliation observation
            _obs(at=t0 + timedelta(seconds=3), cash="45.00", unlev_bp="45.00"),
            # Inter-phase fresh re-observation before Phase 2 BUY
            _obs(at=t0 + timedelta(seconds=4), cash="45.00", unlev_bp="45.00"),
            # Phase 2 BUY lifecycle poll -> filled
            _obs(
                at=t0 + timedelta(seconds=6),
                cash="0.00",
                unlev_bp="0.00",
                spy_qty="0.090000",
                spy_val="45.00",
                orders=(
                    OrderObservation(
                        order_id="rh-pilot-order-2",
                        symbol=Symbol("SPY"),
                        side="BUY",
                        state="filled",
                        quantity=None,
                        filled_quantity=Decimal("0.090000"),
                        created_at=t0,
                    ),
                ),
            ),
            # Phase 2 BUY post-trade reconciliation observation
            _obs(
                at=t0 + timedelta(seconds=7),
                cash="0.00",
                unlev_bp="0.00",
                spy_qty="0.090000",
                spy_val="45.00",
            ),
        ]
    )

    result = pilot.run_supervised_pilot(
        action="execute-live",
        state_root=tmp_path / "state",
        packet_dir=tmp_path / "packet",
        observation_file=obs_file,
        execute_live_orders=True,
        owner_live_consent=True,
        live_order_dispatch_enabled=True,
        now_utc=t0,
        clock=lambda: t0 + timedelta(seconds=10),
        sleep_fn=lambda _s: None,
        transport=transport,
        confirm_order_fn=lambda intent, _rev: pilot.expected_confirmation_phrase(
            intent
        ),
        monitor_lifecycle=True,
        observe_after_dispatch_fn=lambda: next(obs_iter),
        lifecycle_policy=LiveOrderLifecyclePolicy(poll_interval_seconds=1.0),
    )

    assert result["ok"] is True
    assert result["two_phase_rebalance"] is True
    assert result["orders_placed"] == 2
    assert result["deferred_buy_count"] == 0
    assert result["kill_switch_engaged"] is False
    assert result["reconciliation_clean"] is True
    assert [(c["side"], c["symbol"]) for c in transport.place_calls] == [
        ("SELL", "QQQ"),
        ("BUY", "SPY"),
    ]
    assert result["sell_lifecycle_report"]["outcome"] == "ALL_FILLED"
    assert result["buy_lifecycle_report"]["outcome"] == "ALL_FILLED"


def test_two_phase_rebalance_defers_buys_cleanly_on_unsettled_sell_proceeds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Unsettled SELL proceeds defer Phase 2 BUYs cleanly with zero kill switch."""
    from datetime import timedelta

    from trading_bot.domain import Symbol
    from trading_bot.portfolio_manager.live_order_lifecycle import (
        LiveOrderLifecyclePolicy,
    )
    from trading_bot.portfolio_manager.models import (
        OrderObservation,
        PortfolioObservation,
        PositionObservation,
    )

    _patch_packet_admission(monkeypatch)
    _patch_two_phase_rotation_preview(monkeypatch)
    obs_file = _write_invested_qqq_observation_json(tmp_path / "obs.json")
    transport = FakeBrokerTransport()
    t0 = _IN_WINDOW_UTC

    def _unsettled_obs(
        at: datetime, orders: tuple[OrderObservation, ...] = ()
    ) -> PortfolioObservation:
        return _make_pm_observation(
            observed_at=at,
            cash=Decimal("45.00"),
            unleveraged_buying_power=Decimal("0.00"),
            broker_equity=Decimal("100.00"),
            positions=(
                PositionObservation(
                    symbol=Symbol("QQQ"),
                    quantity=Decimal("0.122222"),
                    available_to_sell=Decimal("0.122222"),
                    average_cost=Decimal("450.00"),
                    current_price=Decimal("450.00"),
                    price_observed_at=at,
                ),
            ),
            orders=orders,
        )

    obs_iter = iter(
        [
            _unsettled_obs(
                t0 + timedelta(seconds=2),
                orders=(
                    OrderObservation(
                        order_id="rh-pilot-order-1",
                        symbol=Symbol("QQQ"),
                        side="SELL",
                        state="filled",
                        quantity=None,
                        filled_quantity=Decimal("0.100000"),
                        created_at=t0,
                    ),
                ),
            ),
            _unsettled_obs(t0 + timedelta(seconds=3)),
        ]
    )

    result = pilot.run_supervised_pilot(
        action="execute-live",
        state_root=tmp_path / "state",
        packet_dir=tmp_path / "packet",
        observation_file=obs_file,
        execute_live_orders=True,
        owner_live_consent=True,
        live_order_dispatch_enabled=True,
        now_utc=t0,
        clock=lambda: t0 + timedelta(seconds=5),
        sleep_fn=lambda _s: None,
        transport=transport,
        confirm_order_fn=lambda intent, _rev: pilot.expected_confirmation_phrase(
            intent
        ),
        monitor_lifecycle=True,
        observe_after_dispatch_fn=lambda: next(obs_iter),
        lifecycle_policy=LiveOrderLifecyclePolicy(poll_interval_seconds=1.0),
    )

    assert result["ok"] is True
    assert result["orders_placed"] == 1
    assert result["deferred_buy_count"] == 1
    assert result["kill_switch_engaged"] is False
    assert [(c["side"], c["symbol"]) for c in transport.place_calls] == [
        ("SELL", "QQQ")
    ]
    deferred = [
        r
        for r in result["dispatch_results"]
        if r["status"] == "DEFERRED_UNSETTLED_PROCEEDS"
    ]
    assert len(deferred) == 1
    assert deferred[0]["symbol"] == "SPY"


def test_phase_2_defers_buy_cleanly_when_unleveraged_buying_power_insufficient(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Insufficient unleveraged buying power defers BUY with zero broker calls."""
    _patch_packet_admission(monkeypatch)
    _patch_two_phase_rotation_preview(
        monkeypatch, buy_notional=Decimal("45.00"), include_sell=False
    )
    obs_file = _write_shadow_observation_json(tmp_path / "obs.json", cash="20.00")
    transport = FakeBrokerTransport()

    result = pilot.run_supervised_pilot(
        action="execute-live",
        state_root=tmp_path / "state",
        packet_dir=tmp_path / "packet",
        observation_file=obs_file,
        execute_live_orders=True,
        owner_live_consent=True,
        live_order_dispatch_enabled=True,
        now_utc=_IN_WINDOW_UTC,
        transport=transport,
        confirm_order_fn=lambda intent, _rev: pilot.expected_confirmation_phrase(
            intent
        ),
    )

    assert result["ok"] is True
    assert result["orders_placed"] == 0
    assert result["deferred_buy_count"] == 1
    assert result["kill_switch_engaged"] is False
    assert transport.place_calls == []
    assert result["dispatch_results"][0]["status"] == (
        "DEFERRED_INSUFFICIENT_BUYING_POWER"
    )


def test_two_phase_rebalance_halts_phase_2_on_sell_reconciliation_mismatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SELL-phase reconciliation mismatch engages kill switch and halts Phase 2."""
    from datetime import timedelta

    from trading_bot.domain import Symbol
    from trading_bot.portfolio_manager.live_order_lifecycle import (
        LiveOrderLifecyclePolicy,
    )
    from trading_bot.portfolio_manager.models import (
        OrderObservation,
        PositionObservation,
    )

    _patch_packet_admission(monkeypatch)
    _patch_two_phase_rotation_preview(monkeypatch)
    obs_file = _write_invested_qqq_observation_json(tmp_path / "obs.json")
    transport = FakeBrokerTransport()
    t0 = _IN_WINDOW_UTC

    obs_iter = iter(
        [
            _make_pm_observation(
                observed_at=t0 + timedelta(seconds=2),
                cash=Decimal("45.00"),
                unleveraged_buying_power=Decimal("45.00"),
                broker_equity=Decimal("100.00"),
                positions=(
                    PositionObservation(
                        symbol=Symbol("QQQ"),
                        quantity=Decimal("0.122222"),
                        available_to_sell=Decimal("0.122222"),
                        average_cost=Decimal("450.00"),
                        current_price=Decimal("450.00"),
                        price_observed_at=t0 + timedelta(seconds=2),
                    ),
                ),
                orders=(
                    OrderObservation(
                        order_id="rh-pilot-order-1",
                        symbol=Symbol("QQQ"),
                        side="SELL",
                        state="filled",
                        quantity=None,
                        filled_quantity=Decimal("0.100000"),
                        created_at=t0,
                    ),
                ),
            ),
            _make_pm_observation(
                observed_at=t0 + timedelta(seconds=3),
                cash=Decimal("45.00"),
                unleveraged_buying_power=Decimal("45.00"),
                broker_equity=Decimal("100.00"),
                positions=(
                    PositionObservation(
                        symbol=Symbol("QQQ"),
                        quantity=Decimal("0.122222"),
                        available_to_sell=Decimal("0.122222"),
                        average_cost=Decimal("450.00"),
                        current_price=Decimal("450.00"),
                        price_observed_at=t0 + timedelta(seconds=2),
                    ),
                ),
                orders=(
                    OrderObservation(
                        order_id="unknown-manual-order-999",
                        symbol=Symbol("SPY"),
                        side="BUY",
                        state="queued",
                        quantity=Decimal("1"),
                        filled_quantity=Decimal("0"),
                        created_at=t0,
                    ),
                ),
            ),
        ]
    )

    result = pilot.run_supervised_pilot(
        action="execute-live",
        state_root=tmp_path / "state",
        packet_dir=tmp_path / "packet",
        observation_file=obs_file,
        execute_live_orders=True,
        owner_live_consent=True,
        live_order_dispatch_enabled=True,
        now_utc=t0,
        clock=lambda: t0 + timedelta(seconds=5),
        sleep_fn=lambda _s: None,
        transport=transport,
        confirm_order_fn=lambda intent, _rev: pilot.expected_confirmation_phrase(
            intent
        ),
        monitor_lifecycle=True,
        observe_after_dispatch_fn=lambda: next(obs_iter),
        lifecycle_policy=LiveOrderLifecyclePolicy(poll_interval_seconds=1.0),
    )

    assert result["ok"] is True
    assert result["orders_placed"] == 1
    assert result["kill_switch_engaged"] is True
    assert result["phase_2_halted_reason"] == "SELL_PHASE_KILL_SWITCH_OR_AMBIGUOUS_HOLD"
    assert [(c["side"], c["symbol"]) for c in transport.place_calls] == [
        ("SELL", "QQQ")
    ]


def test_supervised_pilot_coexistence_reserves_bot2_budget_and_syncs_shared_registry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from trading_bot.portfolio_manager.bot_isolation import (
        BotId,
        SharedOrderOwnershipRegistry,
    )

    _patch_packet_admission(monkeypatch)
    packet_dir = tmp_path / "packet"
    packet_dir.mkdir(parents=True, exist_ok=True)
    # $100 cash account; Bot 2 configured to 50% ($50 reserved -> Bot 1 sleeve $50)
    obs_file = _write_shadow_observation_json(
        tmp_path / "obs.json",
        observed_at=_IN_WINDOW_UTC,
        cash="100.00",
    )
    raw_obs = json.loads(obs_file.read_text(encoding="utf-8"))
    bot2_order_id = "11111111-2222-3333-4444-555555555555"
    raw_obs["order_pages"] = [
        {
            "data": {
                "orders": [
                    {
                        "agent_initiated": True,
                        "average_price": None,
                        "created_at": _IN_WINDOW_UTC.isoformat().replace("+00:00", "Z"),
                        "cumulative_quantity": "0",
                        "dollar_based_amount": None,
                        "executions": [],
                        "fees": "0.00",
                        "id": bot2_order_id,
                        "instrument_id": "inst-NVDA",
                        "last_transaction_at": None,
                        "market_hours": "regular_hours",
                        "placed_agent": "agent",
                        "price": None,
                        "quantity": "0.10",
                        "ref_id": None,
                        "reject_reason": None,
                        "side": "buy",
                        "state": "queued",
                        "stop_price": None,
                        "symbol": "NVDA",
                        "time_in_force": "gfd",
                        "trigger": "immediate",
                        "type": "market",
                    }
                ],
                "next": None,
            }
        }
    ]
    obs_file.write_text(json.dumps(raw_obs), encoding="utf-8")
    bot2_root = tmp_path / "bot2-data"
    bot2_root.mkdir(parents=True, exist_ok=True)
    (bot2_root / "bot2_preferences.json").write_text(
        json.dumps(
            {
                "schema": "bot2-path-a-preferences/v1",
                "allocation_pct": "50",
                "hard_cap_usd": None,
            }
        ),
        encoding="utf-8",
    )

    registry = SharedOrderOwnershipRegistry(tmp_path / "shared-registry")
    registry.register_order(
        account_fingerprint=_ACCOUNT_FINGERPRINT,
        broker_order_id=bot2_order_id,
        ref_id="bot2-ref-1",
        bot_id=BotId.INTRADAY_BOT2,
        symbol="NVDA",
        side="BUY",
        recorded_at=_IN_WINDOW_UTC,
    )

    transport = FakeBrokerTransport()
    result = pilot.run_supervised_pilot(
        action="execute-live",
        state_root=tmp_path / "state",
        packet_dir=packet_dir,
        observation_file=obs_file,
        max_order_notional=Decimal("100.00"),
        max_session_notional=Decimal("100.00"),
        execute_live_orders=True,
        owner_live_consent=True,
        live_order_dispatch_enabled=True,
        now_utc=_IN_WINDOW_UTC,
        transport=transport,
        confirm_order_fn=lambda intent, _rev: pilot.expected_confirmation_phrase(
            intent
        ),
        peer_bot_reserve_mode="auto_bot2",
        bot2_data_root=bot2_root,
        shared_order_registry=registry,
    )

    assert result["ok"] is True
    assert result["reconciliation_clean"] is True
    assert result["peer_bot_order_ids"] == [bot2_order_id]
    assert result["peer_bot_reserved_cash_usd"] == "50.00"
    assert result["bot1_investable_equity_usd"] == "50.00"
    # Total Bot 1 BUY notional stays within Bot 1's $50 sleeve (leaving $50 for Bot 2)
    total_buy_notional = sum(
        Decimal(str(c["dollar_amount"])) for c in transport.place_calls
    )
    assert Decimal("0") < total_buy_notional <= Decimal("50.00")
    # Bot 1 must have registered its submitted order IDs for Bot 2 to recognize
    bot1_registered = registry.known_order_ids_for_bot(
        account_fingerprint=_ACCOUNT_FINGERPRINT,
        bot_id=BotId.PORTFOLIO_MANAGER_BOT1,
    )
    assert len(bot1_registered) == result["orders_placed"]
    assert bot1_registered == {
        f"rh-pilot-order-{idx}" for idx in range(1, int(result["orders_placed"]) + 1)
    }

    # Corrupt bot2_preferences.json must fail closed
    (bot2_root / "bot2_preferences.json").write_text("{bad-json", encoding="utf-8")
    with pytest.raises(
        pilot.SupervisedPilotCliError, match="PEER_BOT_ISOLATION_FAILED"
    ):
        pilot.run_supervised_pilot(
            action="review-only",
            state_root=tmp_path / "state-corrupt",
            packet_dir=packet_dir,
            observation_file=obs_file,
            now_utc=_IN_WINDOW_UTC,
            peer_bot_reserve_mode="auto_bot2",
            bot2_data_root=bot2_root,
            shared_order_registry=registry,
        )
