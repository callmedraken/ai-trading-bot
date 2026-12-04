"""Explicit owner entry for a single synthetic native containment attempt.

Import and --help are inert. The exact-source --execute-synthetic-native flag
is required to create any native Job, process, pipe, or loopback connection.
"""

from __future__ import annotations

import argparse
import json
import sys
import sysconfig
from pathlib import Path

from trading_bot.portfolio_manager.qualification_attempt import (
    PMOperationalNativeSyntheticResultStatus,
)
from trading_bot.portfolio_manager.synthetic_native_qualification_protocol import (
    SyntheticLoopbackEndpoint,
)
from trading_bot.portfolio_manager.windows_metadata_native import (
    WindowsPythonRuntimeIdentity,
    WindowsSyntheticQualificationNativeApi,
)
from trading_bot.portfolio_manager.windows_synthetic_qualification_supervisor import (
    supervise_synthetic_native_qualification,
)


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
    result = supervise_synthetic_native_qualification(
        attempt_id=args.attempt_id,
        expected_source_head=args.expected_source_head,
        expected_source_tree=args.expected_source_tree,
        source_certification_run_id=args.source_certification_run_id,
        runtime=runtime,
        native_api_factory=lambda reservation, identity: (
            WindowsSyntheticQualificationNativeApi(
                reservation=reservation,
                runtime_identity=identity,
                loopback_endpoint=SyntheticLoopbackEndpoint(),
            )
        ),
    )
    print(
        json.dumps(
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
            },
            sort_keys=True,
        )
    )
    return (
        0
        if result.status is PMOperationalNativeSyntheticResultStatus.CLEAN_ACCEPTED
        and result.acceptance is not None
        else 2
    )


if __name__ == "__main__":
    raise SystemExit(main())
