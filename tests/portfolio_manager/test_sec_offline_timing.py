from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from trading_bot.portfolio_manager import sec_offline_timing
from trading_bot.portfolio_manager.sec_offline_timing import (
    SimulatedClock,
    summarize_samples,
)


def test_diagnostic_import_resolves_from_candidate_checkout() -> None:
    candidate_root = Path(__file__).resolve().parents[2]
    assert Path(sec_offline_timing.__file__).resolve() == (
        candidate_root
        / "src"
        / "trading_bot"
        / "portfolio_manager"
        / "sec_offline_timing.py"
    )


def test_simulated_clock_separates_virtual_external_time(monkeypatch) -> None:
    ticks = iter((100.0, 101.5))
    monkeypatch.setattr(
        sec_offline_timing, "time", SimpleNamespace(monotonic=lambda: next(ticks))
    )
    clock = SimulatedClock()
    assert clock() == 100.0
    clock.add_external(9.9)
    assert clock.external_seconds == 9.9
    assert clock() == 111.4


def test_summary_aggregates_all_samples_and_ignores_boolean_flags() -> None:
    summary = summarize_samples(
        [
            {
                "timings_seconds": {"cold": 20.0, "warm": 12.0},
                "source_checks_seconds": {"pre_timer": 20.0, "passed": True},
            },
            {
                "timings_seconds": {"cold": 22.0, "warm": 14.0},
                "source_checks_seconds": {"pre_timer": 22.0, "passed": False},
            },
            {
                "timings_seconds": {"cold": 24.0, "warm": 16.0},
                "source_checks_seconds": {"pre_timer": 24.0, "passed": True},
            },
        ]
    )

    assert summary["worker_count"] == 3
    stages = summary["stages_seconds"]
    assert stages["cold"] == {
        "median": 22.0,
        "minimum": 20.0,
        "maximum": 24.0,
        "observations": 3,
    }
    assert stages["warm"]["median"] == 14.0
    assert stages["pre_timer"]["observations"] == 3
    assert "passed" not in stages


def test_summary_preserves_but_excludes_incomplete_main_timing_samples() -> None:
    summary = summarize_samples(
        [
            {
                "sample_index": 1,
                "main_synthetic_acquisition": {
                    "timing_evidence_valid": False,
                    "timings_seconds": {"combined": 42.0},
                    "source_checks_seconds": {"post_intent": 21.0},
                },
                "two_get_plumbing": {
                    "local_end_to_end_seconds": 0.05,
                    "simulated_external_seconds": 19.8,
                },
            },
            {
                "sample_index": 2,
                "main_synthetic_acquisition": {
                    "timing_evidence_valid": True,
                    "timings_seconds": {"combined": 20.0},
                    "source_checks_seconds": {"post_intent": 10.0},
                },
                "two_get_plumbing": {
                    "local_end_to_end_seconds": 0.06,
                    "simulated_external_seconds": 19.8,
                },
            },
        ]
    )

    stages = summary["stages_seconds"]
    assert summary["invalid_main_timing_samples"] == [1]
    assert stages["combined"]["observations"] == 1
    assert stages["combined"]["median"] == 20.0
    assert stages["post_intent"]["observations"] == 1
    assert (
        stages["non_qualification_plumbing_simulated_external_seconds"]["observations"]
        == 2
    )
