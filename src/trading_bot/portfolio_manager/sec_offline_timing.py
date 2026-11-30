"""Fresh-process, offline timing diagnostic for the existing SEC gate.

Run this file by its explicit candidate-worktree path. The source-authority
and acquisition implementations are deliberately imported from the frozen,
canonical Portfolio Manager checkout, not from this diagnostic worktree.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import stat
import statistics
import subprocess
import sys
import time
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import MethodType
from typing import Any
from uuid import UUID, uuid4

SOURCE_ROOT = Path(r"F:\AI\worktrees\ai-trading-bot-portfolio-manager-current")
EXPECTED_HEAD = "6c8e5bbb7080f5ad4e9975a6835f8b2d02105c6d"
EXPECTED_TREE = "20c239c7569c46db36f75c18579576a49645fc53"
EXPECTED_BRANCH = "feature/robinhood-portfolio-manager-current"
EXPECTED_ORIGIN = "https://github.com/callmedraken/ai-trading-bot.git"
FEATURE_REF = "refs/heads/feature/robinhood-portfolio-manager-current"
DEVELOP_REF = "refs/heads/develop"
RUN_PARENT = Path(r"F:\AI\temp")
SHARED_PYTHON = Path(r"F:\AI\ai-trading-bot\.venv\Scripts\python.exe")
ALLOWED_CANDIDATE_PATHS = {
    "src/trading_bot/portfolio_manager/sec_offline_timing.py",
    "tests/portfolio_manager/test_sec_offline_timing.py",
    "docs/validation/arch152-pm-par5-sec-timing.md",
}
FIXED_NOW = datetime(2026, 11, 30, 20, 0, tzinfo=UTC)
SYNTHETIC_CIK = "0000000001"
SYNTHETIC_ACCESSION = "0000000001-26-000001"
WORKER_COUNT = 3


class DiagnosticError(RuntimeError):
    """The measured source or fake-only diagnostic violated its frozen bounds."""


class SimulatedClock:
    """Use real local monotonic time plus a separately reported fake GET delay."""

    def __init__(self) -> None:
        self.external_seconds = 0.0

    def __call__(self) -> float:
        return time.monotonic() + self.external_seconds

    def add_external(self, seconds: float) -> None:
        self.external_seconds += seconds


def _git(root: Path, *arguments: str) -> str:
    completed = subprocess.run(
        ("git", "-C", str(root), *arguments),
        capture_output=True,
        check=True,
        text=True,
        timeout=10,
    )
    return completed.stdout.strip()


def _tree(root: Path) -> str:
    return _git(root, "show", "-s", "--format=%T", "HEAD").lower()


def _status(root: Path) -> list[str]:
    raw = _git(root, "status", "--porcelain=v1", "--untracked-files=all")
    return [line[3:] for line in raw.splitlines() if line]


def _verify_source_checkout(root: Path) -> dict[str, object]:
    expected = {
        "head": EXPECTED_HEAD,
        "tree": EXPECTED_TREE,
        "branch": EXPECTED_BRANCH,
        "origin": EXPECTED_ORIGIN,
    }
    actual = {
        "head": _git(root, "rev-parse", "--verify", "HEAD").lower(),
        "tree": _tree(root),
        "branch": _git(root, "branch", "--show-current"),
        "origin": _git(root, "remote", "get-url", "origin"),
        "status": _status(root),
        "local_feature_ref": _git(root, "rev-parse", FEATURE_REF).lower(),
        "local_develop_ref": _git(root, "rev-parse", DEVELOP_REF).lower(),
    }
    if any(actual[key] != value for key, value in expected.items()):
        raise DiagnosticError(f"canonical source identity mismatch: {actual!r}")
    if actual["status"]:
        raise DiagnosticError(f"canonical source checkout is not clean: {actual!r}")
    if (
        actual["local_feature_ref"] != EXPECTED_HEAD
        or actual["local_develop_ref"] != EXPECTED_HEAD
    ):
        raise DiagnosticError(f"local reference binding mismatch: {actual!r}")
    return actual


def _verify_candidate_checkout(candidate_root: Path) -> dict[str, object]:
    actual = {
        "head": _git(candidate_root, "rev-parse", "--verify", "HEAD").lower(),
        "tree": _tree(candidate_root),
        "branch": _git(candidate_root, "branch", "--show-current"),
        "origin": _git(candidate_root, "remote", "get-url", "origin"),
        "status": _status(candidate_root),
    }
    if (
        actual["head"] != EXPECTED_HEAD
        or actual["tree"] != EXPECTED_TREE
        or actual["branch"] != "codex/pm-par5-sec-timing"
        or actual["origin"] != EXPECTED_ORIGIN
        or set(actual["status"]) != ALLOWED_CANDIDATE_PATHS
    ):
        raise DiagnosticError(f"candidate checkout mismatch: {actual!r}")
    return actual


def _write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(value, sort_keys=True, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


def _reject_reparse_points(path: Path) -> None:
    absolute = Path(os.path.abspath(path))
    current = Path(absolute.anchor)
    for part in absolute.parts[1:]:
        current = current / part
        if not current.exists():
            continue
        info = current.lstat()
        attributes = getattr(info, "st_file_attributes", 0)
        if stat.S_ISLNK(info.st_mode) or attributes & getattr(
            stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400
        ):
            raise DiagnosticError(f"reparse point in evidence path: {current}")


def _create_worker_root(run_dir: Path, sample_index: int) -> Path:
    if sample_index not in range(1, WORKER_COUNT + 1):
        raise DiagnosticError("worker sample ordinal is outside the fixed three runs")
    expected_parent = RUN_PARENT.resolve()
    if run_dir.parent.resolve() != expected_parent:
        raise DiagnosticError(
            "worker run directory must be directly under F:\\AI\\temp"
        )
    prefix, separator, run_uuid = run_dir.name.partition("pm-par5-sec-timing-")
    if prefix or not separator:
        raise DiagnosticError(
            "worker run directory name is outside its diagnostic namespace"
        )
    try:
        parsed_uuid = UUID(run_uuid)
    except ValueError as error:
        raise DiagnosticError("worker run directory must carry a GUID") from error
    if str(parsed_uuid) != run_uuid.lower():
        raise DiagnosticError("worker run directory GUID is not canonical")
    _reject_reparse_points(RUN_PARENT)
    if not run_dir.is_dir() or run_dir.resolve() != expected_parent / run_dir.name:
        raise DiagnosticError("worker run directory is missing or resolves elsewhere")
    manifest_path = run_dir / "run.json"
    if not manifest_path.is_file():
        raise DiagnosticError("worker run manifest is missing")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    candidate_script = str(Path(__file__).resolve())
    expected_manifest = {
        "schema": "arch152-pm-par5-sec-offline-timing-run/v1",
        "run_id": run_uuid.lower(),
        "candidate_script": candidate_script,
        "source_root": str(SOURCE_ROOT),
        "source_head": EXPECTED_HEAD,
        "source_tree": EXPECTED_TREE,
        "worker_count": WORKER_COUNT,
    }
    if manifest != expected_manifest:
        raise DiagnosticError("worker run manifest does not match the frozen run")
    expected_entries = {"run.json"} | {
        f"process-{ordinal:02d}" for ordinal in range(1, sample_index)
    }
    if {item.name for item in run_dir.iterdir()} != expected_entries:
        raise DiagnosticError("worker run directory has unexpected or reused state")
    for ordinal in range(1, sample_index):
        previous = run_dir / f"process-{ordinal:02d}"
        if not previous.is_dir():
            raise DiagnosticError("prior worker evidence directory is missing")
        _reject_reparse_points(previous)
        if not any(
            (previous / name).is_file()
            for name in ("worker.json", "worker-failure.json")
        ):
            raise DiagnosticError("prior worker did not preserve a terminal report")
    worker_dir = run_dir / f"process-{sample_index:02d}"
    if worker_dir.exists():
        raise DiagnosticError(
            "worker evidence directory already exists; refusing reuse"
        )
    worker_dir.mkdir(exist_ok=False)
    _reject_reparse_points(worker_dir)
    return worker_dir


def _median(values: list[float]) -> float | None:
    return round(statistics.median(values), 6) if values else None


def summarize_samples(samples: list[dict[str, Any]]) -> dict[str, object]:
    """Return stable median/min/max summaries without dropping any worker."""

    stages: dict[str, list[float]] = {}
    invalid_main_samples: list[int] = []
    for sample in samples:
        main = sample.get("main_synthetic_acquisition")
        if main is None:
            timings = sample.get("timings_seconds", {})
            source_checks = sample.get("source_checks_seconds", {})
        elif main.get("timing_evidence_valid"):
            timings = main["timings_seconds"]
            source_checks = main["source_checks_seconds"]
        else:
            invalid_main_samples.append(int(sample["sample_index"]))
            timings = {}
            source_checks = {}
        for name, seconds in timings.items():
            if isinstance(seconds, (int, float)) and not isinstance(seconds, bool):
                stages.setdefault(name, []).append(float(seconds))
        for name, seconds in source_checks.items():
            if isinstance(seconds, (int, float)) and not isinstance(seconds, bool):
                stages.setdefault(name, []).append(float(seconds))
        plumbing = sample.get("two_get_plumbing")
        if plumbing is not None:
            stages.setdefault("non_qualification_plumbing_local_seconds", []).append(
                float(plumbing["local_end_to_end_seconds"])
            )
            stages.setdefault(
                "non_qualification_plumbing_simulated_external_seconds", []
            ).append(float(plumbing["simulated_external_seconds"]))
    return {
        "worker_count": len(samples),
        "invalid_main_timing_samples": invalid_main_samples,
        "stages_seconds": {
            name: {
                "median": _median(values),
                "minimum": round(min(values), 6),
                "maximum": round(max(values), 6),
                "observations": len(values),
            }
            for name, values in sorted(stages.items())
            if values
        },
    }


def _import_source(source_root: Path) -> tuple[Any, Any, Any, Any]:
    source = source_root.resolve()
    sys.path.insert(0, str(source / "src"))
    sys.path.insert(1, str(source))
    from scripts.current_source_authority import PublicationRange

    from scripts import current_source_authority
    from trading_bot.portfolio_manager import sec_document_acquisition as acquisition
    from trading_bot.portfolio_manager import sec_native_observation as native

    modules = (current_source_authority, acquisition, native)
    for module in modules:
        module_path = Path(module.__file__).resolve()
        if not module_path.is_relative_to(source):
            raise DiagnosticError(
                f"source import resolved outside canonical checkout: {module_path}"
            )
    if not Path(current_source_authority.__file__).resolve().is_relative_to(source):
        raise DiagnosticError("source evaluator import provenance is invalid")
    return current_source_authority, PublicationRange, acquisition, native


def _synthetic_source_binding(
    source_root: Path,
    current_source_authority: Any,
    PublicationRange: Any,
    acquisition: Any,
    native: Any,
) -> tuple[Any, Any, Any, dict[str, object]]:
    head = _git(source_root, "rev-parse", "--verify", "HEAD").lower()
    tree = _tree(source_root)
    parents = _git(source_root, "show", "-s", "--format=%P", "HEAD").split()
    if head != EXPECTED_HEAD or tree != EXPECTED_TREE or not parents:
        raise DiagnosticError("source plan no longer matches the frozen checkpoint")
    base = parents[0]
    diff = subprocess.run(
        (
            "git",
            "-C",
            str(source_root),
            "diff",
            "--name-only",
            "-z",
            "--no-renames",
            base,
            head,
            "--",
        ),
        capture_output=True,
        check=True,
        timeout=10,
    ).stdout.decode("utf-8", errors="strict")
    changed_paths = diff[:-1].split("\x00") if diff.endswith("\x00") else []
    if not changed_paths or any(not item for item in changed_paths):
        raise DiagnosticError("actual frozen source range is empty or malformed")
    range_record = {
        "base": base,
        "head": head,
        "tree": tree,
        "branch": EXPECTED_BRANCH,
        "source": "LOCAL_LIVE_FEATURE",
        "changed_paths": changed_paths,
    }
    publication_range = current_source_authority.range_from_record(
        source_root, range_record
    )
    if type(publication_range) is not PublicationRange:
        raise DiagnosticError("source-owned range parser returned an unexpected type")

    plan = acquisition.SECDocumentAcquisitionPlan(
        expected_source_head=head,
        expected_source_tree=tree,
        issuer_cik=SYNTHETIC_CIK,
        accession=SYNTHETIC_ACCESSION,
        filing_form="10-K",
        filing_date=date(2026, 2, 15),
        period_end=date(2025, 12, 31),
        index_url=(
            "https://www.sec.gov/Archives/edgar/data/1/"
            "000000000126000001/0000000001-26-000001-index.htm"
        ),
        original_document_name="synthetic-issuer-20251231.htm",
        original_document_sequence="1",
        original_document_type="10-K",
        original_document_description="10-K",
        original_document_url=(
            "https://www.sec.gov/Archives/edgar/data/1/"
            "000000000126000001/synthetic-issuer-20251231.htm"
        ),
        instance_document_name="synthetic-issuer-20251231_htm.xml",
        instance_document_sequence="2",
        instance_document_type="XML",
        instance_document_description="EXTRACTED XBRL INSTANCE DOCUMENT",
        instance_document_url=(
            "https://www.sec.gov/Archives/edgar/data/1/"
            "000000000126000001/synthetic-issuer-20251231_htm.xml"
        ),
        instance_document_size_bytes=len(_instance_bytes()),
        user_agent="Offline timing fixture research-contact@example.invalid",
    )
    evidence = b"synthetic offline timing source admission; no hosted effects"
    admission = native.SECSourceAdmission(
        source_head=head,
        source_tree=tree,
        feature="PASS",
        prospective_develop="PASS",
        evidence_sha256=hashlib.sha256(evidence).hexdigest(),
        evidence_path="synthetic-offline-timing-admission.json",
        evidence_bytes=evidence,
        publication_range=publication_range,
    )
    effect_evidence = b"synthetic fake-only timing fixture; no provider authorization"
    authorization = acquisition.SECDocumentAuthorization(
        authorization_id="par5-offline-timing",
        approved_plan_id=plan.plan_id,
        approved_source_head=head,
        approved_source_tree=tree,
        approved_attempt_id=plan.attempt_id,
        source_admission_sha256=admission.evidence_sha256,
        reviewed_by="synthetic-fixture",
        issued_at=FIXED_NOW - timedelta(minutes=1),
        expires_at=FIXED_NOW + timedelta(minutes=10),
        review_record_sha256=hashlib.sha256(effect_evidence).hexdigest(),
        authorization_record_path="synthetic-offline-timing-authorization.json",
        authorization_record_bytes=effect_evidence,
    )
    binding = {
        "source_head": head,
        "source_tree": tree,
        "publication_base": base,
        "publication_branch": EXPECTED_BRANCH,
        "publication_changed_paths": changed_paths,
        "plan_id": plan.plan_id,
        "attempt_id": str(plan.attempt_id),
        "request_urls": list(plan.requested_endpoints),
        "mode": "FAKE",
    }
    if plan.attempt_id != acquisition.canonical_sec_document_attempt_id(plan):
        raise DiagnosticError("synthetic plan attempt identity is not canonical")
    return plan, admission, authorization, binding


def _instance_bytes() -> bytes:
    return b'<?xml version="1.0"?><xbrl></xbrl>'


def _index_bytes(plan: Any) -> bytes:
    accession_path = plan.accession.replace("-", "")
    original_viewer = (
        f"/ix?doc=/Archives/edgar/data/{int(plan.issuer_cik)}/"
        f"{accession_path}/{plan.original_document_name}"
    )
    lines = [
        "<!doctype html>",
        "<html><body>",
        '<div id="formName"><strong>Form 10-K</strong> - Annual report: </div>',
        '<div class="formLabel">Accession Number</div>',
        f'<div class="formValue">{plan.accession}</div>',
        '<div class="infoHead">Filing Date</div><div class="info">2026-02-15</div>',
        '<div class="infoHead">Period of Report</div>',
        '<div class="info">2025-12-31</div>',
        '<div class="infoHead">Accepted</div>',
        '<div class="info">2026-02-15 08:05:15</div>',
        '<span class="companyName">Synthetic Issuer (Filer) ',
        '<acronym title="Central Index Key">CIK</acronym>: ',
        f'<a href="/cgi-bin/browse-edgar?CIK={plan.issuer_cik}">',
        f"{plan.issuer_cik} (see all company filings)</a></span>",
        '<table class="tableFile" summary="Document Format Files">',
        "<tr><th>Seq</th><th>Description</th><th>Document</th>",
        "<th>Type</th><th>Size</th></tr>",
        "<tr><td>1</td><td>10-K</td>",
        f'<td><a href="{original_viewer}">',
        f"{plan.original_document_name}</a></td>",
        "<td>10-K</td><td>100</td></tr>",
        "</table>",
        '<table class="tableFile" summary="Data Files">',
        "<tr><th>Seq</th><th>Description</th><th>Document</th>",
        "<th>Type</th><th>Size</th></tr>",
        f"<tr><td>{plan.instance_document_sequence}</td>",
        "<td>EXTRACTED XBRL INSTANCE DOCUMENT</td>",
        f'<td><a href="{plan.instance_document_url}">',
        f"{plan.instance_document_name}</a></td>",
        f"<td>XML</td><td>{plan.instance_document_size_bytes}</td></tr>",
        "</table>",
        "</body></html>",
    ]
    return "\n".join(lines).encode("utf-8")


def _transport(acquisition: Any, plan: Any, *, malformed_index: bool = False) -> Any:
    index = (
        b"<!doctype html><html><body>malformed fixture</body></html>"
        if malformed_index
        else _index_bytes(plan)
    )
    instance = _instance_bytes()

    def response(url: str, body: bytes, content_type: str) -> Any:
        return acquisition.SECDocumentTransportResponse(
            status_code=200,
            content_type=content_type,
            content_encoding="identity",
            body=body,
            final_url=url,
            received_at=FIXED_NOW,
            declared_content_length=str(len(body)),
            body_complete=True,
        )

    return acquisition.SECInertDocumentFakeTransport(
        plan,
        (
            response(plan.index_url, index, "text/html; charset=utf-8"),
            response(plan.instance_document_url, instance, "application/xml"),
        ),
    )


def _install_fake_reference_adapter(native: Any, evaluator: Any) -> dict[str, object]:
    """Stub only the exact external ref lookup; every local Git call stays real."""

    subprocess_module = native.subprocess
    original_run = subprocess_module.run
    calls: list[dict[str, object]] = []
    remote_output = f"{EXPECTED_HEAD}\t{FEATURE_REF}\n{EXPECTED_HEAD}\t{DEVELOP_REF}\n"

    def run(command: Any, *arguments: Any, **keywords: Any) -> Any:
        argv = tuple(command) if isinstance(command, (tuple, list)) else ()
        if len(argv) >= 4 and argv[0] == "git" and "ls-remote" in argv:
            if (
                argv[1:4] != ("-C", str(SOURCE_ROOT), "ls-remote")
                or argv[4:6] != ("--refs", "origin")
                or set(argv[6:]) != {FEATURE_REF, DEVELOP_REF}
            ):
                raise DiagnosticError(f"unexpected remote-reference command: {argv!r}")
            calls.append(
                {"command": list(argv), "references": [FEATURE_REF, DEVELOP_REF]}
            )
            return subprocess.CompletedProcess(argv, 0, remote_output, "")
        return original_run(command, *arguments, **keywords)

    subprocess_module.run = run
    return {
        "original_run": original_run,
        "subprocess_module": subprocess_module,
        "remote_calls": calls,
        "remote_refs": {FEATURE_REF: EXPECTED_HEAD, DEVELOP_REF: EXPECTED_HEAD},
        "external_network_used": False,
    }


def _instrument_evaluator(
    current_source_authority: Any,
) -> tuple[list[dict[str, object]], Callable[..., Any]]:
    stages: list[dict[str, object]] = []
    original = current_source_authority.evaluate_source_authority

    def timed(*args: Any, **kwargs: Any) -> Any:
        started = time.perf_counter()
        result = original(*args, **kwargs)
        elapsed = time.perf_counter() - started
        context = kwargs["publication_context"]
        context_name = getattr(context, "value", str(context))
        stages.append(
            {
                "context": context_name,
                "seconds": round(elapsed, 6),
                "passed": bool(result.passed),
                "head": result.head,
                "tree": result.tree,
                "failures": list(result.failures),
            }
        )
        return result

    current_source_authority.evaluate_source_authority = timed
    return stages, original


def _run_source_check(
    native: Any, plan: Any, admission: Any, label: str
) -> tuple[bool, float]:
    started = time.perf_counter()
    passed = native.sec_source_is_currently_admitted(
        plan, require_integrated_develop=True, admission=admission
    )
    return bool(passed), round(time.perf_counter() - started, 6)


def _install_store_timing(
    store: Any,
    native: Any,
    plan: Any,
    admission: Any,
    stage_samples: dict[str, list[float]],
    source_checks: dict[str, float],
) -> None:
    method_names = (
        "reserve_attempt",
        "write_authority_evidence",
        "write_request_intent",
        "write_response",
        "write_request_terminal",
        "write_manifest_verification",
        "write_terminal",
    )
    for method_name in method_names:
        original = getattr(store, method_name)

        def timed(
            *args: Any,
            _name: str = method_name,
            _original: Callable[..., Any] = original,
            **kwargs: Any,
        ) -> Any:
            started = time.perf_counter()
            result = _original(*args, **kwargs)
            stage_samples.setdefault(f"custody_{_name}", []).append(
                round(time.perf_counter() - started, 6)
            )
            if _name == "write_request_intent":
                ordinal = int(args[0])
                check_label = f"post_intent_{ordinal}"
                passed, seconds = _run_source_check(
                    native, plan, admission, check_label
                )
                source_checks[check_label] = seconds
                source_checks[f"{check_label}_passed"] = passed  # type: ignore[assignment]
            return result

        setattr(store, method_name, timed)


def _install_transport_timing(
    transport: Any,
    clock: SimulatedClock,
    stage_samples: dict[str, list[float]],
    call_log: list[dict[str, object]],
    external_latency_seconds: float,
) -> None:
    original = transport.get

    def timed(
        self: Any,
        url: str,
        *,
        user_agent: str,
        accept_header: str,
        timeout_seconds: int,
        total_time_limit_seconds: float,
        max_bytes: int,
    ) -> Any:
        started = time.perf_counter()
        response = original(
            url,
            user_agent=user_agent,
            accept_header=accept_header,
            timeout_seconds=timeout_seconds,
            total_time_limit_seconds=total_time_limit_seconds,
            max_bytes=max_bytes,
        )
        local_elapsed = round(time.perf_counter() - started, 6)
        ordinal = len(call_log) + 1
        stage_samples.setdefault(f"fake_transport_get_{ordinal}_local", []).append(
            local_elapsed
        )
        clock.add_external(external_latency_seconds)
        call_log.append(
            {
                "ordinal": ordinal,
                "url": url,
                "accept_header": accept_header,
                "timeout_seconds": timeout_seconds,
                "remaining_shared_seconds": round(total_time_limit_seconds, 6),
                "simulated_external_seconds": external_latency_seconds,
                "local_fake_call_seconds": local_elapsed,
                "response_sha256": hashlib.sha256(response.body).hexdigest(),
                "response_bytes": len(response.body),
            }
        )
        return response

    transport.get = MethodType(timed, transport)


def _install_index_parser_timing(
    acquisition: Any, stage_samples: dict[str, list[float]], key: str
) -> Callable[..., Any]:
    original = acquisition.verify_sec_filing_index

    def timed(*args: Any, **kwargs: Any) -> Any:
        started = time.perf_counter()
        try:
            return original(*args, **kwargs)
        finally:
            stage_samples.setdefault(key, []).append(
                round(time.perf_counter() - started, 6)
            )

    acquisition.verify_sec_filing_index = timed
    return original


def _request_proof(result: Any, plan: Any) -> dict[str, object]:
    proofs: list[dict[str, object]] = []
    for request in result.requests:
        intent = json.loads(Path(request.intent_path).read_text(encoding="utf-8"))
        raw_path = Path(request.raw_path)
        receipt_path = Path(request.receipt_path)
        raw = raw_path.read_bytes() if raw_path.is_file() else b""
        receipt = (
            json.loads(receipt_path.read_text(encoding="utf-8"))
            if receipt_path.is_file()
            else {}
        )
        expected_endpoint = plan.requested_endpoints[request.ordinal - 1]
        proof = {
            "ordinal": request.ordinal,
            "label": request.label,
            "plan_id_matches": intent.get("plan_id") == plan.plan_id == result.plan_id,
            "attempt_id_matches": intent.get("attempt_id")
            == str(plan.attempt_id)
            == str(result.attempt_id),
            "mode_is_fake": intent.get("mode") == "FAKE" == result.mode,
            "endpoint_matches": intent.get("endpoint") == expected_endpoint,
            "response_custody_matches": bool(raw_path.is_file())
            and hashlib.sha256(raw).hexdigest()
            == request.response_sha256
            == receipt.get("raw_sha256"),
            "response_complete": request.complete
            and receipt.get("body_complete") is True,
            "response_bytes": len(raw),
            "response_sha256": hashlib.sha256(raw).hexdigest()
            if raw_path.is_file()
            else None,
        }
        identity_keys = (
            "plan_id_matches",
            "attempt_id_matches",
            "mode_is_fake",
            "endpoint_matches",
        )
        if not all(bool(proof[key]) for key in identity_keys):
            raise DiagnosticError(f"request identity validation failed: {proof!r}")
        proofs.append(proof)
    return {
        "plan_id_matches": result.plan_id == plan.plan_id,
        "attempt_id_matches_canonical": result.attempt_id == plan.attempt_id,
        "requests": proofs,
        "attempt_root": result.attempt_root,
        "request_count": len(result.requests),
        "all_available_response_custody_matches": all(
            item["response_custody_matches"]
            for item in proofs
            if item["response_sha256"] is not None
        ),
    }


def _run_plumbing_case(
    *,
    case_root: Path,
    label: str,
    source_root: Path,
    current_source_authority: Any,
    PublicationRange: Any,
    acquisition: Any,
    native: Any,
    latency_seconds: float,
    malformed_index: bool = False,
) -> dict[str, object]:
    plan, admission, authorization, binding = _synthetic_source_binding(
        source_root, current_source_authority, PublicationRange, acquisition, native
    )
    store = acquisition.SECDocumentFileEvidenceStore(
        plan, root_override=case_root / "custody"
    )
    transport = _transport(acquisition, plan, malformed_index=malformed_index)
    clock = SimulatedClock()
    stages: dict[str, list[float]] = {}
    calls: list[dict[str, object]] = []
    _install_transport_timing(transport, clock, stages, calls, latency_seconds)
    original_index_parser = _install_index_parser_timing(
        acquisition, stages, "index_parser_and_verification"
    )
    started = time.perf_counter()
    try:
        result = acquisition.acquire_sec_documents_synthetically(
            plan,
            admission,
            authorization,
            transport,
            store,
            now=lambda: FIXED_NOW,
            monotonic=clock,
        )
    finally:
        acquisition.verify_sec_filing_index = original_index_parser
    local_elapsed = round(time.perf_counter() - started, 6)
    return {
        "case": label,
        "qualification": False,
        "source_evaluator_checks": 0,
        "reason": "isolates synthetic transport and custody plumbing only",
        "source_binding": binding,
        "outcome": result.outcome.value,
        "reason_code": result.reason_code,
        "local_end_to_end_seconds": local_elapsed,
        "simulated_external_seconds": clock.external_seconds,
        "transport_calls": calls,
        "transport_call_count": len(calls),
        "request_intents": result.counters.request_intents,
        "provider_invocations_are_fake": result.counters.provider_invocations,
        "socket_timeout_seconds": plan.request_timeout_seconds,
        "shared_deadline_seconds": plan.total_time_limit_seconds,
        "automatic_retry": plan.automatic_retry,
        "timings_seconds": {name: sum(values) for name, values in stages.items()},
    }


def _worker(source_root: Path, run_dir: Path, sample_index: int) -> dict[str, object]:
    run_dir = _create_worker_root(run_dir, sample_index)
    if source_root.resolve() != SOURCE_ROOT.resolve():
        raise DiagnosticError(
            "worker source root must be the exact persistent checkout"
        )
    candidate_root = Path(__file__).resolve().parents[3]
    candidate_identity = _verify_candidate_checkout(candidate_root)
    identity_before = _verify_source_checkout(source_root)
    current_source_authority, PublicationRange, acquisition, native = _import_source(
        source_root
    )
    remote = _install_fake_reference_adapter(native, current_source_authority)
    evaluator_stages, original_evaluator = _instrument_evaluator(
        current_source_authority
    )
    try:
        plan, admission, authorization, binding = _synthetic_source_binding(
            source_root,
            current_source_authority,
            PublicationRange,
            acquisition,
            native,
        )
        cold_started = time.perf_counter()
        cold_passed = native.sec_source_is_currently_admitted(
            plan, require_integrated_develop=True, admission=admission
        )
        cold_seconds = round(time.perf_counter() - cold_started, 6)
        if not cold_passed:
            raise DiagnosticError("cold actual source admission evaluator rejected")

        main_root = run_dir / "main"
        store = acquisition.SECDocumentFileEvidenceStore(
            plan, root_override=main_root / "custody"
        )
        transport = _transport(acquisition, plan)
        clock = SimulatedClock()
        stage_samples: dict[str, list[float]] = {}
        source_checks: dict[str, Any] = {
            "pre_timer": cold_seconds,
            "pre_timer_passed": True,
        }
        call_log: list[dict[str, object]] = []
        _install_store_timing(
            store, native, plan, admission, stage_samples, source_checks
        )
        _install_transport_timing(
            transport, clock, stage_samples, call_log, external_latency_seconds=0.15
        )
        original_index_parser = _install_index_parser_timing(
            acquisition, stage_samples, "index_parser_and_verification"
        )
        acquisition_started = time.perf_counter()
        try:
            result = acquisition.acquire_sec_documents_synthetically(
                plan,
                admission,
                authorization,
                transport,
                store,
                now=lambda: FIXED_NOW,
                monotonic=clock,
            )
        finally:
            acquisition.verify_sec_filing_index = original_index_parser
        acquisition_local_seconds = round(time.perf_counter() - acquisition_started, 6)
        stage_samples["synthetic_acquisition_local_end_to_end"] = [
            acquisition_local_seconds
        ]
        if result.mode != "FAKE":
            raise DiagnosticError("synthetic acquisition left its exact FAKE mode")
        if result.counters.credential_reads or result.counters.account_reads:
            raise DiagnosticError("unexpected credential or account read counter")
        if result.counters.ai_calls or result.counters.broker_effects:
            raise DiagnosticError("unexpected AI or broker effect counter")
        if result.counters.production_mutations or result.counters.source_facts_created:
            raise DiagnosticError("unexpected production mutation or source fact")

        proof = _request_proof(result, plan)
        main = {
            "outcome": result.outcome.value,
            "reason_code": result.reason_code,
            "source_checks_seconds": source_checks,
            "source_evaluator_calls": evaluator_stages,
            "timings_seconds": {
                name: round(sum(values), 6) for name, values in stage_samples.items()
            },
            "simulated_external_seconds": clock.external_seconds,
            "transport_calls": call_log,
            "transport_call_count": len(call_log),
            "request_intents": result.counters.request_intents,
            "fake_transport_invocations": result.counters.provider_invocations,
            "custody_identity_proof": proof,
            "custody_files": sorted(
                item.relative_to(store.attempt_root).as_posix()
                for item in store.attempt_root.rglob("*")
                if item.is_file()
            ),
            "shared_deadline_seconds": plan.total_time_limit_seconds,
            "socket_timeout_seconds": plan.request_timeout_seconds,
            "automatic_retry": plan.automatic_retry,
            "protected_counters": {
                name: getattr(result.counters, name)
                for name in (
                    "credential_reads",
                    "account_reads",
                    "ai_calls",
                    "broker_effects",
                    "production_mutations",
                    "source_facts_created",
                )
            },
        }
        evaluator_phases = {
            "cold_pre_timer": evaluator_stages[0:2],
            "warm_post_intent_1": evaluator_stages[2:4],
            "warm_post_intent_2": evaluator_stages[4:6],
        }
        for phase, records in evaluator_phases.items():
            for record in records:
                context = str(record["context"]).lower()
                main["timings_seconds"][f"{phase}_{context}_evaluator"] = record[
                    "seconds"
                ]
        main["post_intent_authority_passed"] = all(
            source_checks.get(f"post_intent_{ordinal}_passed") is True
            for ordinal in (1, 2)
        )
        deadline_expired = (
            result.outcome.value == "PROVIDER_FAILED"
            and "TOTAL_TIME_LIMIT" in result.reason_code
        )
        complete_pair = (
            result.outcome.value == "DOCUMENTS_ACQUIRED_FOR_REVIEW"
            and len(call_log) == 2
            and len(result.requests) == 2
            and all(
                request["response_custody_matches"] and request["response_complete"]
                for request in proof["requests"]
            )
        )
        main["performance_deadline_expired"] = deadline_expired
        main["classification"] = (
            "AUTHORITY_REJECTION_AND_PERFORMANCE_TIMEOUT"
            if not main["post_intent_authority_passed"] and deadline_expired
            else "AUTHORITY_REJECTION"
            if not main["post_intent_authority_passed"]
            else "PERFORMANCE_TIMEOUT"
            if deadline_expired
            else "COMPLETE_SYNTHETIC_PATH"
            if complete_pair
            else "FIXTURE_OR_ACQUISITION_REJECTION"
        )
        main["timing_evidence_valid"] = (
            main["post_intent_authority_passed"] and complete_pair
        )
    finally:
        current_source_authority.evaluate_source_authority = original_evaluator
        remote["subprocess_module"].run = remote["original_run"]

    # Independent fake-only plumbing case: no authority checks; each fake GET
    # advances only the virtual external component of the shared deadline.
    two_get_plumbing = _run_plumbing_case(
        case_root=run_dir / "two-get-plumbing",
        label="two fake GETs at 9.9 seconds each; no source evaluator",
        source_root=source_root,
        current_source_authority=current_source_authority,
        PublicationRange=PublicationRange,
        acquisition=acquisition,
        native=native,
        latency_seconds=9.9,
    )
    malformed = _run_plumbing_case(
        case_root=run_dir / "malformed-index",
        label="malformed synthetic index rejection; no source evaluator",
        source_root=source_root,
        current_source_authority=current_source_authority,
        PublicationRange=PublicationRange,
        acquisition=acquisition,
        native=native,
        latency_seconds=0,
        malformed_index=True,
    )
    deadline = _run_plumbing_case(
        case_root=run_dir / "deadline-rejection",
        label="first fake response arrives after 30 second shared deadline",
        source_root=source_root,
        current_source_authority=current_source_authority,
        PublicationRange=PublicationRange,
        acquisition=acquisition,
        native=native,
        latency_seconds=30.1,
    )
    identity_after = _verify_source_checkout(source_root)
    if identity_before != identity_after:
        raise DiagnosticError("canonical source checkout changed during measurement")
    report = {
        "sample_index": sample_index,
        "process_id": os.getpid(),
        "fresh_process": True,
        "source_identity": identity_before,
        "candidate_identity": candidate_identity,
        "source_binding": binding,
        "source_import_paths": {
            "authority": str(Path(current_source_authority.__file__).resolve()),
            "acquisition": str(Path(acquisition.__file__).resolve()),
            "native_observation": str(Path(native.__file__).resolve()),
        },
        "reference_adapter": {
            "method": (
                "in-memory subprocess.run adapter for exact git ls-remote calls only"
            ),
            "fake_refs": remote["remote_refs"],
            "fake_remote_call_count": len(remote["remote_calls"]),
            "external_network_used": False,
        },
        "cold_source_check_seconds": cold_seconds,
        "main_synthetic_acquisition": main,
        "two_get_plumbing": two_get_plumbing,
        "malformed_index_case": malformed,
        "deadline_case": deadline,
    }
    _write_json(run_dir / "worker.json", report)
    return report


def _orchestrate(candidate_root: Path) -> dict[str, object]:
    candidate_identity = _verify_candidate_checkout(candidate_root)
    source_before = _verify_source_checkout(SOURCE_ROOT)
    if not RUN_PARENT.is_dir():
        raise DiagnosticError(f"external evidence root is unavailable: {RUN_PARENT}")
    _reject_reparse_points(RUN_PARENT)
    run_id = str(uuid4())
    run_dir = RUN_PARENT / f"pm-par5-sec-timing-{run_id}"
    if run_dir.exists():
        raise DiagnosticError(
            f"refusing to reuse an existing evidence directory: {run_dir}"
        )
    run_dir.mkdir(parents=True, exist_ok=False)
    script_path = Path(__file__).resolve()
    _write_json(
        run_dir / "run.json",
        {
            "schema": "arch152-pm-par5-sec-offline-timing-run/v1",
            "run_id": run_id,
            "candidate_script": str(script_path),
            "source_root": str(SOURCE_ROOT),
            "source_head": EXPECTED_HEAD,
            "source_tree": EXPECTED_TREE,
            "worker_count": WORKER_COUNT,
        },
    )
    _reject_reparse_points(run_dir)
    samples: list[dict[str, Any]] = []
    for sample_index in range(1, WORKER_COUNT + 1):
        worker_dir = run_dir / f"process-{sample_index:02d}"
        command = [
            str(SHARED_PYTHON),
            "-B",
            str(script_path),
            "--worker",
            "--source-root",
            str(SOURCE_ROOT),
            "--run-dir",
            str(run_dir),
            "--sample-index",
            str(sample_index),
        ]
        child_environment = os.environ.copy()
        child_environment.pop("PYTHONPATH", None)
        child_environment["PYTHONDONTWRITEBYTECODE"] = "1"
        completed = subprocess.run(
            command,
            cwd=SOURCE_ROOT,
            env=child_environment,
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )
        report_path = worker_dir / "worker.json"
        if completed.returncode or not report_path.is_file():
            failure = {
                "sample_index": sample_index,
                "fresh_process": True,
                "exit_code": completed.returncode,
                "stdout": completed.stdout[-4000:],
                "stderr": completed.stderr[-4000:],
                "evidence_directory": str(worker_dir),
            }
            if worker_dir.is_dir():
                _reject_reparse_points(worker_dir)
                _write_json(worker_dir / "worker-failure.json", failure)
            samples.append(failure)
            continue
        _reject_reparse_points(worker_dir)
        samples.append(json.loads(report_path.read_text(encoding="utf-8")))
    source_after = _verify_source_checkout(SOURCE_ROOT)
    candidate_after = _verify_candidate_checkout(candidate_root)
    summary = {
        "run_id": run_id,
        "run_directory": str(run_dir),
        "candidate_worktree": str(candidate_root),
        "candidate_identity_before": candidate_identity,
        "candidate_identity_after": candidate_after,
        "canonical_source_worktree": str(SOURCE_ROOT),
        "canonical_source_identity_before": source_before,
        "canonical_source_identity_after": source_after,
        "measurement_binding": {
            "head": EXPECTED_HEAD,
            "tree": EXPECTED_TREE,
            "branch": EXPECTED_BRANCH,
            "fake_feature_ref": EXPECTED_HEAD,
            "fake_develop_ref": EXPECTED_HEAD,
            "external_remote_lookup": False,
        },
        "fresh_process_samples": samples,
        "summary": summarize_samples(samples),
    }
    _write_json(run_dir / "summary.json", summary)
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument(
        "--source-root", type=Path, default=SOURCE_ROOT, help=argparse.SUPPRESS
    )
    parser.add_argument("--run-dir", type=Path, help=argparse.SUPPRESS)
    parser.add_argument("--sample-index", type=int, default=0, help=argparse.SUPPRESS)
    options = parser.parse_args(argv)
    try:
        if options.worker:
            if options.run_dir is None:
                raise DiagnosticError("worker requires a unique run directory")
            _worker(
                options.source_root.resolve(),
                options.run_dir.resolve(),
                options.sample_index,
            )
            return 0
        candidate_root = Path(__file__).resolve().parents[3]
        summary = _orchestrate(candidate_root)
        print(
            json.dumps(
                {
                    "run_directory": summary["run_directory"],
                    "worker_count": summary["summary"]["worker_count"],
                    "summary_file": str(
                        Path(summary["run_directory"]) / "summary.json"
                    ),
                },
                sort_keys=True,
            )
        )
        return 0
    except (DiagnosticError, OSError, subprocess.SubprocessError, ValueError) as error:
        print(f"offline SEC timing diagnostic stopped: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
