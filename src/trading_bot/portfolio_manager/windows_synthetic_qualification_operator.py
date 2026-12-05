"""Explicit owner entry for a single synthetic native containment attempt.

Import and --help are inert. The exact-source --execute-synthetic-native flag
is required to create any native Job, process, pipe, or loopback connection.
"""

from __future__ import annotations

import argparse
import json
import sys
import sysconfig
import time
from collections.abc import Callable
from pathlib import Path
from typing import TextIO

from trading_bot.portfolio_manager.qualification_attempt import (
    PMOperationalNativeSyntheticResultStatus,
)
from trading_bot.portfolio_manager.synthetic_native_qualification_protocol import (
    SyntheticLoopbackEndpoint,
)
from trading_bot.portfolio_manager.windows_metadata_native import (
    WindowsPythonRuntimeIdentity,
    WindowsSyntheticQualificationNativeApi,
    reconcile_retained_native_handles,
    unresolved_native_resource_count,
)
from trading_bot.portfolio_manager.windows_synthetic_qualification_supervisor import (
    supervise_synthetic_native_qualification,
)


def run_operator(
    *,
    attempt_id: str,
    expected_source_head: str,
    expected_source_tree: str,
    source_certification_run_id: int,
    runtime: WindowsPythonRuntimeIdentity,
    supervisor: Callable[..., object] = supervise_synthetic_native_qualification,
    native_api_factory: Callable[..., object] | None = None,
    unresolved_count: Callable[[], int] = unresolved_native_resource_count,
    reconcile_unresolved: Callable[[], int] = reconcile_retained_native_handles,
    sleep_fn: Callable[[float], None] = time.sleep,
    hold_poll_seconds: float = 0.5,
    stream: TextIO | None = None,
) -> int:
    """Execute one synthetic native attempt and hold unresolved ownership."""
    out = sys.stdout if stream is None else stream
    factory = (
        (
            lambda reservation, identity: WindowsSyntheticQualificationNativeApi(
                reservation=reservation,
                runtime_identity=identity,
                loopback_endpoint=SyntheticLoopbackEndpoint(),
            )
        )
        if native_api_factory is None
        else native_api_factory
    )
    result = None
    try:
        result = supervisor(
            attempt_id=attempt_id,
            expected_source_head=expected_source_head,
            expected_source_tree=expected_source_tree,
            source_certification_run_id=source_certification_run_id,
            runtime=runtime,
            native_api_factory=factory,
        )
    except KeyboardInterrupt:
        _safe_emit(
            out,
            {
                "status": "AMBIGUOUS",
                "reason": "OPERATOR_INTERRUPT_DURING_SUPERVISION",
                "unresolved_native_resources": _read_unresolved_count(unresolved_count),
            },
        )
        _hold_unresolved_ownership(
            unresolved_count=unresolved_count,
            reconcile_unresolved=reconcile_unresolved,
            sleep_fn=sleep_fn,
            hold_poll_seconds=hold_poll_seconds,
            stream=out,
        )
        return 2
    except Exception:
        _safe_emit(
            out,
            {
                "status": "AMBIGUOUS",
                "reason": "OPERATOR_PUBLICATION_OR_SUPERVISION_FAILED",
                "unresolved_native_resources": _read_unresolved_count(unresolved_count),
            },
        )
        _hold_unresolved_ownership(
            unresolved_count=unresolved_count,
            reconcile_unresolved=reconcile_unresolved,
            sleep_fn=sleep_fn,
            hold_poll_seconds=hold_poll_seconds,
            stream=out,
        )
        return 2

    outstanding = _read_unresolved_count(unresolved_count)
    _safe_emit(
        out,
        {
            "status": result.status.value,
            "reason": result.reason,
            "evidence_file": str(result.evidence_file)
            if hasattr(result, "evidence_file") and result.evidence_file
            else None,
            "evidence_sha256": result.evidence_sha256
            if hasattr(result, "evidence_sha256")
            else None,
            "receipt_sha256": result.receipt_sha256
            if hasattr(result, "receipt_sha256")
            else None,
            "persistence_ms": result.persistence_ms
            if hasattr(result, "persistence_ms")
            else None,
            "unresolved_native_resources": outstanding,
        },
    )
    if outstanding is None or outstanding > 0:
        _hold_unresolved_ownership(
            unresolved_count=unresolved_count,
            reconcile_unresolved=reconcile_unresolved,
            sleep_fn=sleep_fn,
            hold_poll_seconds=hold_poll_seconds,
            stream=out,
        )
        return 2
    return (
        0
        if result.status is PMOperationalNativeSyntheticResultStatus.CLEAN_ACCEPTED
        and result.acceptance is not None
        else 2
    )


def _hold_unresolved_ownership(
    *,
    unresolved_count: Callable[[], int],
    reconcile_unresolved: Callable[[], int],
    sleep_fn: Callable[[float], None],
    hold_poll_seconds: float,
    stream: TextIO,
) -> None:
    """Keep the owner process alive until every retained resource is resolved."""
    announced = False
    while True:
        try:
            remaining = _read_unresolved_count(unresolved_count)
            if remaining == 0:
                if announced:
                    _safe_emit(
                        stream,
                        {
                            "hold": "UNRESOLVED_NATIVE_OWNERSHIP_CLEARED",
                            "unresolved_native_resources": 0,
                        },
                    )
                return
            if not announced:
                _safe_emit(
                    stream,
                    {
                        "hold": "UNRESOLVED_NATIVE_OWNERSHIP_HOLD",
                        "unresolved_native_resources": remaining,
                        "action": (
                            "Keeping this process alive until native process "
                            "resources and pending I/O are reconciled. Do not "
                            "retry this consumed attempt. Ctrl+C does not "
                            "release the hold."
                        ),
                    },
                )
                announced = True
            reconciliation_ok = False
            try:
                reconcile_unresolved()
                reconciliation_ok = True
            except KeyboardInterrupt:
                _safe_emit(
                    stream,
                    {
                        "hold": "UNRESOLVED_NATIVE_OWNERSHIP_STILL_HELD",
                        "unresolved_native_resources": _read_unresolved_count(
                            unresolved_count
                        ),
                        "reason": "INTERRUPT_DURING_RECONCILIATION",
                    },
                )
            except Exception:
                _safe_emit(
                    stream,
                    {
                        "hold": "UNRESOLVED_NATIVE_OWNERSHIP_STILL_HELD",
                        "unresolved_native_resources": _read_unresolved_count(
                            unresolved_count
                        ),
                        "reason": "RECONCILIATION_FAILED",
                    },
                )
            remaining = _read_unresolved_count(unresolved_count)
            if reconciliation_ok and remaining == 0:
                _safe_emit(
                    stream,
                    {
                        "hold": "UNRESOLVED_NATIVE_OWNERSHIP_CLEARED",
                        "unresolved_native_resources": 0,
                    },
                )
                return
            try:
                sleep_fn(hold_poll_seconds)
            except KeyboardInterrupt:
                _safe_emit(
                    stream,
                    {
                        "hold": "UNRESOLVED_NATIVE_OWNERSHIP_STILL_HELD",
                        "unresolved_native_resources": remaining,
                        "reason": "INTERRUPT_DURING_HOLD",
                    },
                )
            except Exception:
                _safe_emit(
                    stream,
                    {
                        "hold": "UNRESOLVED_NATIVE_OWNERSHIP_STILL_HELD",
                        "unresolved_native_resources": remaining,
                        "reason": "HOLD_WAIT_FAILED",
                    },
                )
                try:
                    time.sleep(max(0.05, hold_poll_seconds))
                except (Exception, KeyboardInterrupt):
                    continue
        except KeyboardInterrupt:
            _safe_emit(
                stream,
                {
                    "hold": "UNRESOLVED_NATIVE_OWNERSHIP_STILL_HELD",
                    "unresolved_native_resources": _read_unresolved_count(
                        unresolved_count
                    ),
                    "reason": "INTERRUPT_DURING_HOLD",
                },
            )
            announced = True


def _read_unresolved_count(read_count: Callable[[], int]) -> int | None:
    try:
        value = read_count()
    except (Exception, KeyboardInterrupt):
        return None
    return value if type(value) is int and value >= 0 else None


def _safe_emit(stream: TextIO, value: dict[str, object]) -> None:
    try:
        print(json.dumps(value, sort_keys=True), file=stream, flush=True)
    except (Exception, KeyboardInterrupt):
        return


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute-synthetic-native", action="store_true")
    parser.add_argument("--attempt-id", required=True)
    parser.add_argument("--expected-source-head", required=True)
    parser.add_argument("--expected-source-tree", required=True)
    parser.add_argument("--source-certification-run-id", type=int, required=True)
    args = parser.parse_args(argv)
    if not args.execute_synthetic_native or sys.platform != "win32":
        parser.error("explicit Windows synthetic native execution flag required")
    source = Path(__file__).resolve().parents[3]
    stdlib = Path(sysconfig.get_path("stdlib")).resolve(strict=True)
    dlls = Path(sys.base_prefix, "DLLs")
    roots = [str(source / "src"), str(stdlib)]
    if dlls.is_dir() and dlls.resolve(strict=True) != stdlib:
        roots.append(str(dlls.resolve(strict=True)))
    runtime = WindowsPythonRuntimeIdentity.from_current_process(
        source_root=str(source), trusted_import_roots=roots
    )
    return run_operator(
        attempt_id=args.attempt_id,
        expected_source_head=args.expected_source_head,
        expected_source_tree=args.expected_source_tree,
        source_certification_run_id=args.source_certification_run_id,
        runtime=runtime,
    )


if __name__ == "__main__":
    raise SystemExit(main())
