"""Stage 2 explicit owner entry for one contained PM2A metadata-only attempt.

Import and --help are inert. Requires --execute-pm2a-metadata, exact HEAD/tree/
certification identity, and a fresh 32-hex attempt ID. Runs 120s read-only cold
source preparation before the 60s monotonic acceptance timer, uses a reservation-
bound WindowsMetadataNativeApi in callback-free no-listener mode (Stage 2 token-
only auth, zero refresh/OAuth/browser), and holds the foreground process alive
until every retained native resource and pending I/O operation is reconciled.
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

from trading_bot.portfolio_manager.metadata_observation import (
    MetadataObservationStatus,
)
from trading_bot.portfolio_manager.qualification_attempt import (
    PM2AMetadataAttemptReservation,
    PM2AMetadataPreparationStatus,
    PMAccountScopeAttemptReservation,
    PMAccountScopePreparationStatus,
    PMAccountScopeResultStatus,
    prepare_pm2a_metadata_cold_source,
    prepare_pm_account_scope_cold_source,
)
from trading_bot.portfolio_manager.windows_metadata_native import (
    WindowsMetadataNativeApi,
    WindowsPythonRuntimeIdentity,
    reconcile_retained_native_handles,
    stage2_metadata_trusted_import_roots,
    unresolved_native_resource_count,
)
from trading_bot.portfolio_manager.windows_metadata_supervisor import (
    PREPARATION_TOTAL_NS,
    supervise_pm2a_metadata_observation,
    supervise_pm_account_scope_observation,
)

_ACCOUNT_SCOPE_CONSENT_PHRASE = "AUTHORIZE ONE READ-ONLY PM ACCOUNT-SCOPE QUALIFICATION"


def run_operator(
    *,
    attempt_id: str,
    expected_source_head: str,
    expected_source_tree: str,
    source_certification_run_id: int,
    runtime: WindowsPythonRuntimeIdentity,
    cold_source_check: Callable[..., object] = prepare_pm2a_metadata_cold_source,
    supervisor: Callable[..., object] = supervise_pm2a_metadata_observation,
    native_api_factory: Callable[[PM2AMetadataAttemptReservation], object]
    | None = None,
    unresolved_count: Callable[[], int] = unresolved_native_resource_count,
    reconcile_unresolved: Callable[[], int] = reconcile_retained_native_handles,
    monotonic_ns: Callable[[], int] = time.monotonic_ns,
    sleep_fn: Callable[[float], None] = time.sleep,
    hold_poll_seconds: float = 0.5,
    stream: TextIO | None = None,
) -> int:
    """Preserve the Stage 2 metadata-only operator entry."""
    return _run_operator_profile(
        attempt_id=attempt_id,
        expected_source_head=expected_source_head,
        expected_source_tree=expected_source_tree,
        source_certification_run_id=source_certification_run_id,
        runtime=runtime,
        cold_source_check=cold_source_check,
        supervisor=supervisor,
        native_api_factory=native_api_factory,
        unresolved_count=unresolved_count,
        reconcile_unresolved=reconcile_unresolved,
        monotonic_ns=monotonic_ns,
        sleep_fn=sleep_fn,
        hold_poll_seconds=hold_poll_seconds,
        stream=stream,
    )


def run_account_scope_operator(
    *,
    attempt_id: str,
    expected_source_head: str,
    expected_source_tree: str,
    source_certification_run_id: int,
    selected_account_fingerprint: str,
    owner_consent: bool,
    runtime: WindowsPythonRuntimeIdentity,
    cold_source_check: Callable[..., object] = prepare_pm_account_scope_cold_source,
    supervisor: Callable[..., object] = supervise_pm_account_scope_observation,
    native_api_factory: Callable[[PMAccountScopeAttemptReservation], object]
    | None = None,
    unresolved_count: Callable[[], int] = unresolved_native_resource_count,
    reconcile_unresolved: Callable[[], int] = reconcile_retained_native_handles,
    monotonic_ns: Callable[[], int] = time.monotonic_ns,
    sleep_fn: Callable[[float], None] = time.sleep,
    hold_poll_seconds: float = 0.5,
    stream: TextIO | None = None,
) -> int:
    """Require explicit owner consent and selected identity for the new profile."""
    if owner_consent is not True:
        _safe_emit(
            sys.stdout if stream is None else stream,
            {
                "stage": "PM_ACCOUNT_SCOPE_QUALIFICATION",
                "status": "CONSENT_REQUIRED",
                "reason": "EXPLICIT_OWNER_CONSENT_REQUIRED",
                "unresolved_native_resources": _read_unresolved_count(unresolved_count),
            },
        )
        return 2
    if (
        type(selected_account_fingerprint) is not str
        or len(selected_account_fingerprint) != 64
        or any(char not in "0123456789abcdef" for char in selected_account_fingerprint)
    ):
        _safe_emit(
            sys.stdout if stream is None else stream,
            {
                "stage": "PM_ACCOUNT_SCOPE_QUALIFICATION",
                "status": "SOURCE_AUTHORITY_BLOCKED",
                "reason": "SELECTED_ACCOUNT_FINGERPRINT_REJECTED",
                "unresolved_native_resources": _read_unresolved_count(unresolved_count),
            },
        )
        return 2
    return _run_operator_profile(
        attempt_id=attempt_id,
        expected_source_head=expected_source_head,
        expected_source_tree=expected_source_tree,
        source_certification_run_id=source_certification_run_id,
        runtime=runtime,
        cold_source_check=cold_source_check,
        supervisor=supervisor,
        native_api_factory=native_api_factory,
        unresolved_count=unresolved_count,
        reconcile_unresolved=reconcile_unresolved,
        monotonic_ns=monotonic_ns,
        sleep_fn=sleep_fn,
        hold_poll_seconds=hold_poll_seconds,
        stream=stream,
        _account_scope_fingerprint=selected_account_fingerprint,
        account_scope_consent=True,
    )


def _run_operator_profile(
    *,
    attempt_id: str,
    expected_source_head: str,
    expected_source_tree: str,
    source_certification_run_id: int,
    runtime: WindowsPythonRuntimeIdentity,
    cold_source_check: Callable[..., object] = prepare_pm2a_metadata_cold_source,
    supervisor: Callable[..., object] = supervise_pm2a_metadata_observation,
    native_api_factory: Callable[[PM2AMetadataAttemptReservation], object]
    | None = None,
    unresolved_count: Callable[[], int] = unresolved_native_resource_count,
    reconcile_unresolved: Callable[[], int] = reconcile_retained_native_handles,
    monotonic_ns: Callable[[], int] = time.monotonic_ns,
    sleep_fn: Callable[[float], None] = time.sleep,
    hold_poll_seconds: float = 0.5,
    stream: TextIO | None = None,
    _account_scope_fingerprint: str | None = None,
    account_scope_consent: bool = False,
) -> int:
    """Execute one Stage 2 contained PM2A metadata attempt and hold ownership."""
    out = sys.stdout if stream is None else stream
    account_scope = _account_scope_fingerprint is not None
    profile_stage = (
        "PM_ACCOUNT_SCOPE_QUALIFICATION"
        if account_scope
        else "STAGE_2_CONTAINED_PM2A_METADATA"
    )
    if account_scope and account_scope_consent is not True:
        _safe_emit(
            out,
            {
                "stage": profile_stage,
                "status": "CONSENT_REQUIRED",
                "reason": "EXPLICIT_OWNER_CONSENT_REQUIRED",
                "unresolved_native_resources": _read_unresolved_count(unresolved_count),
            },
        )
        return 2
    prep_started = monotonic_ns()
    if type(prep_started) is not int or prep_started < 0:
        raise ValueError("monotonic clock result rejected")
    try:
        if account_scope:
            cold_source_check = (
                prepare_pm_account_scope_cold_source
                if cold_source_check is prepare_pm2a_metadata_cold_source
                else cold_source_check
            )
        elif cold_source_check is prepare_pm_account_scope_cold_source:
            raise ValueError("account-scope operator requires a selected fingerprint")
        cold_arguments: dict[str, object] = {
            "attempt_id": attempt_id,
            "expected_source_head": expected_source_head,
            "expected_source_tree": expected_source_tree,
            "source_certification_run_id": source_certification_run_id,
            "preparation_deadline_monotonic_ns": prep_started + PREPARATION_TOTAL_NS,
            "monotonic_ns": monotonic_ns,
        }
        if account_scope:
            cold_arguments["selected_account_fingerprint"] = _account_scope_fingerprint
        cold = cold_source_check(
            **cold_arguments,
        )
    except KeyboardInterrupt:
        _safe_emit(
            out,
            {
                "stage": profile_stage,
                "status": "AMBIGUOUS",
                "reason": "OPERATOR_INTERRUPT_DURING_COLD_PREPARATION",
                "unresolved_native_resources": _read_unresolved_count(unresolved_count),
            },
        )
        return 2
    except Exception:
        _safe_emit(
            out,
            {
                "stage": profile_stage,
                "status": "SOURCE_AUTHORITY_BLOCKED",
                "reason": "SOURCE_AUTHORITY_BLOCKED",
                "unresolved_native_resources": _read_unresolved_count(unresolved_count),
            },
        )
        return 2

    if (
        getattr(cold, "status", None)
        is not (
            PMAccountScopePreparationStatus.READY
            if _account_scope_fingerprint is not None
            else PM2AMetadataPreparationStatus.READY
        )
        or getattr(cold, "session", None) is None
    ):
        _safe_emit(
            out,
            {
                "stage": profile_stage,
                "status": str(
                    getattr(
                        getattr(cold, "status", None),
                        "value",
                        "SOURCE_AUTHORITY_BLOCKED",
                    )
                ),
                "reason": str(getattr(cold, "reason", "SOURCE_AUTHORITY_BLOCKED")),
                "unresolved_native_resources": _read_unresolved_count(unresolved_count),
            },
        )
        return 2

    factory = (
        (
            lambda reservation: WindowsMetadataNativeApi(
                reservation=reservation,
                runtime_identity=runtime,
                loopback_endpoint=None,
                callback_listener_expected=False,
                monotonic_ns=monotonic_ns,
                worker_mode=(
                    "account-scope"
                    if _account_scope_fingerprint is not None
                    else "metadata"
                ),
            )
        )
        if native_api_factory is None
        else native_api_factory
    )
    if _account_scope_fingerprint is not None:
        supervisor = (
            supervise_pm_account_scope_observation
            if supervisor is supervise_pm2a_metadata_observation
            else supervisor
        )
    try:
        supervisor_arguments: dict[str, object] = {
            "attempt_id": attempt_id,
            "expected_source_head": expected_source_head,
            "expected_source_tree": expected_source_tree,
            "source_certification_run_id": source_certification_run_id,
            "native_api_factory": factory,
            "monotonic_ns": monotonic_ns,
            "authority_session": cold.session,
        }
        if _account_scope_fingerprint is not None:
            supervisor_arguments["selected_account_fingerprint"] = (
                _account_scope_fingerprint
            )
        result = supervisor(**supervisor_arguments)
    except KeyboardInterrupt:
        _safe_emit(
            out,
            {
                "stage": profile_stage,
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
                "stage": profile_stage,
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
    if account_scope:
        diagnostics = getattr(result, "transport_diagnostics", None)
        _safe_emit(
            out,
            {
                "stage": profile_stage,
                "qualification": "ACCOUNT_SCOPE_OBSERVATION_ONLY",
                "status": result.status.value,
                "reason": result.reason,
                "evidence_file": str(result.evidence_file)
                if result.evidence_file is not None
                else None,
                "evidence_sha256": result.evidence_sha256,
                "receipt_file": str(result.receipt_file)
                if result.receipt_file is not None
                else None,
                "receipt_sha256": result.receipt_sha256,
                "accepted": result.verified_receipt is not None,
                "transport_diagnostics": (
                    diagnostics.to_dict()
                    if diagnostics is not None and hasattr(diagnostics, "to_dict")
                    else None
                ),
                "unresolved_native_resources": outstanding,
            },
        )
    else:
        _safe_emit(
            out,
            {
                "stage": profile_stage,
                "status": result.status.value,
                "reason": result.reason,
                "evidence_file": str(result.evidence_file)
                if getattr(result, "evidence_file", None)
                else None,
                "evidence_sha256": getattr(result, "evidence_sha256", None),
                "completion_receipt_file": str(result.completion_receipt_file)
                if getattr(result, "completion_receipt_file", None)
                else None,
                "completion_receipt_sha256": getattr(
                    result, "completion_receipt_sha256", None
                ),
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
    if account_scope:
        return (
            0
            if result.status is PMAccountScopeResultStatus.CAPTURED_FOR_REVIEW
            and getattr(result, "verified_receipt", None) is not None
            else 2
        )
    return (
        0
        if result.status is MetadataObservationStatus.CAPTURED_FOR_REVIEW
        and getattr(result, "verified_acceptance", None) is not None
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
    """Keep foreground process alive until every retained resource clears."""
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
                            "retry this consumed attempt."
                        ),
                    },
                )
                announced = True
            try:
                reconcile_unresolved()
            except (Exception, KeyboardInterrupt):
                pass
            if _read_unresolved_count(unresolved_count) == 0:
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
            except (Exception, KeyboardInterrupt):
                continue
        except KeyboardInterrupt:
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


def build_argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    execution = parser.add_mutually_exclusive_group(required=True)
    execution.add_argument("--execute-pm2a-metadata", action="store_true")
    execution.add_argument("--execute-pm-account-scope", action="store_true")
    parser.add_argument("--selected-account-fingerprint")
    parser.add_argument("--attempt-id", required=True)
    parser.add_argument("--expected-source-head", required=True)
    parser.add_argument("--expected-source-tree", required=True)
    parser.add_argument("--source-certification-run-id", type=int, required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_argument_parser()
    args = parser.parse_args(argv)
    if sys.platform != "win32":
        parser.error("explicit Windows qualification execution required")
    if args.execute_pm2a_metadata and args.selected_account_fingerprint is not None:
        parser.error("selected-account fingerprint is only valid for account-scope")
    if args.execute_pm_account_scope and (
        type(args.selected_account_fingerprint) is not str
        or len(args.selected_account_fingerprint) != 64
        or any(
            char not in "0123456789abcdef" for char in args.selected_account_fingerprint
        )
    ):
        parser.error("lowercase selected-account SHA-256 fingerprint required")
    source = Path(__file__).resolve().parents[3]
    stdlib = str(Path(sysconfig.get_path("stdlib")).resolve(strict=True))
    site_packages = str(Path(sysconfig.get_path("purelib")).resolve(strict=True))
    dlls_path = Path(sys.base_prefix, "DLLs")
    dlls = str(dlls_path.resolve(strict=True)) if dlls_path.is_dir() else None
    roots = stage2_metadata_trusted_import_roots(
        source_root=str(source),
        stdlib_dir=stdlib,
        site_packages_dir=site_packages,
        dlls_dir=dlls,
    )
    runtime = WindowsPythonRuntimeIdentity.from_current_process(
        source_root=str(source), trusted_import_roots=roots
    )
    common = {
        "attempt_id": args.attempt_id,
        "expected_source_head": args.expected_source_head,
        "expected_source_tree": args.expected_source_tree,
        "source_certification_run_id": args.source_certification_run_id,
        "runtime": runtime,
    }
    if args.execute_pm_account_scope:
        try:
            interactive_terminal = sys.stdin.isatty() is True
        except (Exception, KeyboardInterrupt):
            interactive_terminal = False
        if interactive_terminal:
            try:
                consent = input(
                    "Type "
                    + _ACCOUNT_SCOPE_CONSENT_PHRASE
                    + " to consume one create-once, read-only attempt: "
                )
            except (EOFError, KeyboardInterrupt):
                consent = ""
        else:
            consent = ""
        if consent != _ACCOUNT_SCOPE_CONSENT_PHRASE:
            _safe_emit(
                sys.stdout,
                {
                    "stage": "PM_ACCOUNT_SCOPE_QUALIFICATION",
                    "status": "CONSENT_REQUIRED",
                    "reason": "EXPLICIT_OWNER_CONSENT_REQUIRED",
                    "unresolved_native_resources": _read_unresolved_count(
                        unresolved_native_resource_count
                    ),
                },
            )
            return 2
        return run_account_scope_operator(
            **common,
            selected_account_fingerprint=args.selected_account_fingerprint,
            owner_consent=True,
        )
    return run_operator(
        **common,
    )


if __name__ == "__main__":
    raise SystemExit(main())
