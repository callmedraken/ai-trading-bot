"""Fake-only, source-bound comparative measurement for PM-PAR6 SEC authority.

This module is deliberately a diagnostic boundary.  It never calls the
production SEC admission function, never performs a network request, and never
executes a source-controlled script.  The parent process freezes exact Git
identities and a sample schedule; each sample then runs in a new interpreter
against one clean source root.
"""

from __future__ import annotations

import argparse
import dataclasses
import hashlib
import json
import os
import statistics
import subprocess
import sys
import time
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

SCHEMA = "arch152-pm-par6-sec-authority-comparative/v1"
WORKER_COUNT = 3
SHARED_PYTHON = Path(r"F:\AI\ai-trading-bot\.venv\Scripts\python.exe")
EVIDENCE_PARENT = Path(r"F:\AI\temp")
_MODULE_ROOT = Path(__file__).resolve().parents[3]
BASELINE_ROOT = Path(r"F:\AI\worktrees\ai-trading-bot-portfolio-manager-current")
CANDIDATE_ROOT = Path(r"F:\AI\worktrees\ai-trading-bot-pm-par6-sec-authority")
BASELINE_BRANCH = "feature/robinhood-portfolio-manager-current"
CANDIDATE_BRANCH = "codex/pm-par6-sec-authority"
CANONICAL_ORIGIN = "https://github.com/callmedraken/ai-trading-bot.git"
BASELINE_HEAD = "651304b156099a73593d4f5b4a11452d341aa0f1"
BASELINE_TREE = "fb90e2c85bbd859d9bbde71cc633d9f973ef9727"
_FIXED_NOW = datetime(2026, 2, 15, 12, 0, tzinfo=UTC)
_CIK = "0000000001"
_ACCESSION = "0000000001-26-000001"


class ComparativeDiagnosticError(RuntimeError):
    """A fake-only comparative run could not preserve its frozen contract."""


def _git(root: Path, *args: str) -> str:
    completed = subprocess.run(
        ("git", "-C", str(root), *args),
        capture_output=True,
        check=False,
        timeout=10,
    )
    if completed.returncode:
        raise ComparativeDiagnosticError(
            f"Git command failed: {args[0] if args else 'git'}"
        )
    return completed.stdout.decode("utf-8", errors="strict").strip()


def _identity(root: Path) -> dict[str, str]:
    return {
        "head": _git(root, "rev-parse", "--verify", "HEAD").lower(),
        "tree": _git(root, "rev-parse", "--verify", "HEAD^{tree}").lower(),
        "branch": _git(root, "rev-parse", "--abbrev-ref", "HEAD"),
        "porcelain": _git(root, "status", "--porcelain=v1", "--untracked-files=all"),
    }


def _validate_source_slot(root: Path, label: str) -> dict[str, str]:
    expected_root, expected_branch = (
        (BASELINE_ROOT, BASELINE_BRANCH)
        if label == "baseline"
        else (CANDIDATE_ROOT, CANDIDATE_BRANCH)
    )
    if root.resolve() != expected_root.resolve():
        raise ComparativeDiagnosticError(f"{label} root is outside the frozen slot")
    if _git(root, "remote", "get-url", "origin") != CANONICAL_ORIGIN:
        raise ComparativeDiagnosticError(f"{label} origin is not canonical")
    identity = _identity(root)
    if identity["branch"] != expected_branch or identity["porcelain"]:
        raise ComparativeDiagnosticError(f"{label} branch or clean state is invalid")
    if label == "baseline" and (
        identity["head"] != BASELINE_HEAD or identity["tree"] != BASELINE_TREE
    ):
        raise ComparativeDiagnosticError("baseline source is not the frozen checkpoint")
    return identity


def _changed_paths(root: Path, head: str) -> tuple[str, ...]:
    parents = _git(root, "show", "-s", "--format=%P", head).split()
    if not parents:
        raise ComparativeDiagnosticError("source head has no parent for a range")
    raw = _git(root, "diff", "--name-only", "--no-renames", parents[0], head)
    paths = tuple(item for item in raw.splitlines() if item)
    if not paths or len(paths) != len(set(paths)):
        raise ComparativeDiagnosticError("source range is empty or malformed")
    return paths


def _fresh_external_root(prefix: str) -> Path:
    EVIDENCE_PARENT.mkdir(parents=True, exist_ok=True)
    root = EVIDENCE_PARENT / f"{prefix}-{uuid4().hex}"
    if root.exists() or root.resolve().is_relative_to(_MODULE_ROOT.resolve()):
        raise ComparativeDiagnosticError("fresh external diagnostic root unavailable")
    root.mkdir()
    return root


def _write_json(path: Path, value: object) -> None:
    path.write_text(
        json.dumps(value, sort_keys=True, indent=2, ensure_ascii=True) + "\n",
        encoding="utf-8",
        newline="\n",
    )


def freeze_schedule(
    baseline_root: Path, candidate_root: Path, *, evidence_root: Path | None = None
) -> Path:
    """Freeze source identities and order before any candidate timing."""

    baseline = _validate_source_slot(baseline_root, "baseline")
    candidate = _validate_source_slot(candidate_root, "candidate")
    for label, identity in (("baseline", baseline), ("candidate", candidate)):
        if identity["porcelain"]:
            raise ComparativeDiagnosticError(f"{label} source is not clean")
        if len(identity["head"]) != 40 or len(identity["tree"]) != 40:
            raise ComparativeDiagnosticError(f"{label} Git identity is malformed")
    root = evidence_root or _fresh_external_root("pm-par6-sec-authority")
    if root.exists() and any(root.iterdir()):
        raise ComparativeDiagnosticError("schedule evidence root must be fresh")
    root.mkdir(parents=True, exist_ok=True)
    schedule = {
        "schema": SCHEMA,
        "created_at_utc": _FIXED_NOW.isoformat(),
        "python": str(SHARED_PYTHON),
        "worker_count": WORKER_COUNT,
        "source_order": ["baseline", "candidate"],
        "phase_order": ["cold", "warm", "fake_acquisition"],
        "contract": {
            "shared_time_limit_seconds": 30,
            "socket_timeout_seconds": 10,
            "combined_target_seconds": 10,
            "max_gets": 2,
            "automatic_retry": False,
            "transport": "FAKE_ONLY",
        },
        "sources": {
            "baseline": {"root": str(baseline_root.resolve()), **baseline},
            "candidate": {"root": str(candidate_root.resolve()), **candidate},
        },
        "samples": [
            {
                "source": source,
                "sample": sample,
                "process_ordinal": (index + 1),
            }
            for index, (source, sample) in enumerate(
                (source, sample)
                for source in ("baseline", "candidate")
                for sample in range(1, WORKER_COUNT + 1)
            )
        ],
    }
    path = root / "schedule.json"
    _write_json(path, schedule)
    return path


def _load_schedule(path: Path) -> dict[str, Any]:
    try:
        schedule = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ComparativeDiagnosticError("schedule is unreadable") from exc
    if schedule.get("schema") != SCHEMA:
        raise ComparativeDiagnosticError("schedule schema mismatch")
    if schedule.get("worker_count") != WORKER_COUNT:
        raise ComparativeDiagnosticError("schedule worker count mismatch")
    if schedule.get("source_order") != ["baseline", "candidate"]:
        raise ComparativeDiagnosticError("schedule source order is not frozen")
    return schedule


def _assert_frozen_source(
    schedule: dict[str, Any], label: str, root: Path
) -> dict[str, str]:
    _validate_source_slot(root, label)
    source = schedule["sources"].get(label)
    if not isinstance(source, dict) or Path(str(source.get("root"))).resolve() != (
        root.resolve()
    ):
        raise ComparativeDiagnosticError("source root differs from frozen schedule")
    identity = _identity(root)
    for key in ("head", "tree", "branch", "porcelain"):
        if identity[key] != source.get(key):
            raise ComparativeDiagnosticError(f"{label} source identity changed: {key}")
    return identity


def _instrument(current: Any, runner: Any) -> tuple[dict[str, Any], Callable[[], None]]:
    """Instrument calls without replacing identity-sensitive authority inputs."""

    metrics: dict[str, Any] = {
        "current_authority_calls": [],
        "checkpoint_calls": {},
        "git_calls": [],
    }
    original_run = subprocess.run
    previous_profile = sys.getprofile()
    callback_codes = {
        spec.authority_check.__code__: name
        for name, spec in runner._checkpoint_specs().items()
    }
    current_code = current.current_authority_check.__code__
    profile_starts: dict[int, tuple[str, float]] = {}

    def profile(frame: Any, event: str, _arg: Any) -> None:
        code = frame.f_code
        if event == "call":
            name = callback_codes.get(code)
            if name is not None:
                profile_starts[id(frame)] = (name, time.perf_counter())
            elif code is current_code:
                profile_starts[id(frame)] = (
                    "__current_authority__",
                    time.perf_counter(),
                )
            return
        if event != "return":
            return
        started = profile_starts.pop(id(frame), None)
        if started is None:
            return
        name, start = started
        seconds = round(time.perf_counter() - start, 6)
        if name == "__current_authority__":
            metrics["current_authority_calls"].append(seconds)
        else:
            metrics["checkpoint_calls"].setdefault(name, []).append(seconds)

    def recorded_run(*args: Any, **kwargs: Any) -> Any:
        command = args[0] if args else kwargs.get("args", ())
        started = time.perf_counter()
        result = original_run(*args, **kwargs)
        metrics["git_calls"].append(
            {
                "command": [str(value) for value in command],
                "returncode": result.returncode,
                "seconds": round(time.perf_counter() - started, 6),
            }
        )
        return result

    sys.setprofile(profile)
    subprocess.run = recorded_run

    def restore() -> None:
        sys.setprofile(previous_profile)
        subprocess.run = original_run

    return metrics, restore


def _import_source(root: Path) -> tuple[Any, Any, Any, Any, Any]:
    sys.path.insert(0, str(root / "src"))
    sys.path.insert(1, str(root))
    from scripts.current_source_authority import PublicationContext

    from scripts import checkpoint_runner as runner
    from scripts import current_source_authority as current
    from trading_bot.portfolio_manager import sec_document_acquisition as acquisition
    from trading_bot.portfolio_manager import sec_native_observation as native

    modules = (runner, current, acquisition, native)
    for module in modules:
        module_path = Path(module.__file__).resolve()
        if not module_path.is_relative_to(root.resolve()):
            raise ComparativeDiagnosticError("source import escaped frozen root")
    return runner, current, PublicationContext, acquisition, native


def _authority_sets(
    runner: Any, current: Any, root: Path
) -> tuple[tuple[Any, ...], tuple[Any, ...]]:
    specs = runner._checkpoint_specs()
    feature_names = (
        runner.ARCH152_PM1_NAME,
        runner.ARCH152_PM2D_B1_NAME,
        runner.ARCH152_PM_PAR2_NAME,
    )
    feature = tuple(specs[name] for name in feature_names)
    prospective = tuple(
        specs[name] for name in current.develop_static_checkpoints(root)
    )
    return feature, prospective


def _evaluate_pair(
    current: Any,
    context_type: Any,
    root: Path,
    feature: tuple[Any, ...],
    prospective: tuple[Any, ...],
    changed_paths: tuple[str, ...],
    *,
    session: Any,
    label: str,
) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    for context, checks in (
        (context_type.FEATURE, feature),
        (context_type.PROSPECTIVE_DEVELOP, prospective),
    ):
        started = time.perf_counter()
        result = current.evaluate_source_authority(
            root,
            publication_context=context,
            checkpoints=checks,
            changed_paths=changed_paths,
            session=session,
        )
        rows.append(
            {
                "label": label,
                "context": context.value,
                "seconds": round(time.perf_counter() - started, 6),
                "passed": result.passed,
                "head": result.head,
                "tree": result.tree,
                "checkpoints": list(result.checkpoints),
                "failures": list(result.failures),
            }
        )
    return {
        "rows": rows,
        "session_cache_sizes": {
            "current_failures": int(session._current_failures is not None),
            "checkpoint_failures": len(session._checkpoint_failures),
            "ast_matches": len(session._ast_match_cache),
            "invalid_reason": session._invalid_reason,
        },
    }


def _instance_bytes() -> bytes:
    return b'<?xml version="1.0"?><xbrl></xbrl>'


def _index_bytes(plan: Any) -> bytes:
    accession_path = plan.accession.replace("-", "")
    viewer = (
        f"/ix?doc=/Archives/edgar/data/{int(plan.issuer_cik)}/"
        f"{accession_path}/{plan.original_document_name}"
    )
    return (
        "<!doctype html><html><body>"
        '<div id="formName"><strong>Form 10-K</strong> - Annual report: </div>'
        f'<div class="formValue">{plan.accession}</div>'
        '<div class="infoHead">Filing Date</div><div class="info">2026-02-15</div>'
        '<div class="infoHead">Period of Report</div><div class="info">2025-12-31</div>'
        '<span class="companyName">Synthetic Issuer (Filer) '
        '<acronym title="Central Index Key">CIK</acronym>: '
        f'<a href="/cgi-bin/browse-edgar?CIK={plan.issuer_cik}">'
        f"{plan.issuer_cik} (see all company filings)</a></span>"
        '<table class="tableFile" summary="Document Format Files">'
        "<tr><th>Seq</th><th>Description</th><th>Document</th><th>Type</th><th>Size</th></tr>"
        f'<tr><td>1</td><td>10-K</td><td><a href="{viewer}">'
        f"{plan.original_document_name}</a></td><td>10-K</td><td>100</td></tr></table>"
        '<table class="tableFile" summary="Data Files">'
        "<tr><th>Seq</th><th>Description</th><th>Document</th><th>Type</th><th>Size</th></tr>"
        f"<tr><td>2</td><td>EXTRACTED XBRL INSTANCE DOCUMENT</td><td>"
        f'<a href="{plan.instance_document_url}">{plan.instance_document_name}</a>'
        f"</td><td>XML</td><td>{plan.instance_document_size_bytes}</td></tr>"
        "</table></body></html>"
    ).encode()


def _make_binding(
    root: Path, acquisition: Any, native: Any, current: Any
) -> tuple[Any, Any, Any, Any]:
    state = _identity(root)
    head, tree = state["head"], state["tree"]
    prefix = "https://www.sec.gov/Archives/edgar/data/1/000000000126000001/"
    instance = _instance_bytes()
    plan = acquisition.SECDocumentAcquisitionPlan(
        expected_source_head=head,
        expected_source_tree=tree,
        issuer_cik=_CIK,
        accession=_ACCESSION,
        filing_form="10-K",
        filing_date=date(2026, 2, 15),
        period_end=date(2025, 12, 31),
        index_url=f"{prefix}{_ACCESSION}-index.htm",
        original_document_name="synthetic-issuer-20251231.htm",
        original_document_sequence="1",
        original_document_type="10-K",
        original_document_description="10-K",
        original_document_url=f"{prefix}synthetic-issuer-20251231.htm",
        instance_document_name="synthetic-issuer-20251231_htm.xml",
        instance_document_sequence="2",
        instance_document_type="XML",
        instance_document_description="EXTRACTED XBRL INSTANCE DOCUMENT",
        instance_document_url=f"{prefix}synthetic-issuer-20251231_htm.xml",
        instance_document_size_bytes=len(instance),
        user_agent="PM-PAR6 fake-only diagnostic research-contact@example.invalid",
    )
    range_record = {
        "base": _git(root, "show", "-s", "--format=%P", head).split()[0],
        "head": head,
        "tree": tree,
        # The typed SEC admission record requires the production feature
        # branch. This record is diagnostic-only and is not passed to
        # production admission for a candidate branch.
        "branch": BASELINE_BRANCH,
        "source": "LOCAL_LIVE_FEATURE",
        "changed_paths": list(_changed_paths(root, head)),
    }
    publication_range = current.range_from_git_objects(root, range_record)
    evidence = b"PM-PAR6 fake-only source authority diagnostic"
    admission = native.SECSourceAdmission(
        source_head=head,
        source_tree=tree,
        feature="PASS",
        prospective_develop="PASS",
        evidence_sha256=hashlib.sha256(evidence).hexdigest(),
        evidence_path="pm-par6-fake-only-source-admission.json",
        evidence_bytes=evidence,
        publication_range=None,
    )
    authorization_bytes = b"PM-PAR6 fake-only effect authorization"
    authorization = acquisition.SECDocumentAuthorization(
        authorization_id="pm-par6-fake-only",
        approved_plan_id=plan.plan_id,
        approved_source_head=head,
        approved_source_tree=tree,
        approved_attempt_id=plan.attempt_id,
        source_admission_sha256=admission.evidence_sha256,
        reviewed_by="synthetic-fixture",
        issued_at=_FIXED_NOW - timedelta(minutes=1),
        expires_at=_FIXED_NOW + timedelta(minutes=10),
        review_record_sha256=hashlib.sha256(authorization_bytes).hexdigest(),
        authorization_record_path="pm-par6-fake-only-authorization.json",
        authorization_record_bytes=authorization_bytes,
    )
    return plan, admission, authorization, publication_range


class _CombinedClock:
    def __init__(self) -> None:
        self.started = time.perf_counter()
        self.injected_seconds = 0.0

    def __call__(self) -> float:
        return time.perf_counter() - self.started + self.injected_seconds


def _run_fake_acquisition(
    root: Path,
    run_root: Path,
    acquisition: Any,
    native: Any,
    current: Any,
    context_type: Any,
    runner: Any,
    changed_paths: tuple[str, ...],
) -> dict[str, Any]:
    plan, admission, authorization, diagnostic_range = _make_binding(
        root, acquisition, native, current
    )
    index = _index_bytes(plan)
    instance = _instance_bytes()

    def response(url: str, body: bytes, content_type: str) -> Any:
        return acquisition.SECDocumentTransportResponse(
            status_code=200,
            content_type=content_type,
            content_encoding="identity",
            body=body,
            final_url=url,
            received_at=_FIXED_NOW,
            declared_content_length=str(len(body)),
            body_complete=True,
        )

    transport = acquisition.SECInertDocumentFakeTransport(
        plan,
        (
            response(plan.index_url, index, "text/html; charset=utf-8"),
            response(plan.instance_document_url, instance, "application/xml"),
        ),
    )
    clock = _CombinedClock()
    transport_rows: list[dict[str, Any]] = []
    original_get = transport.get

    def timed_get(url: str, **kwargs: Any) -> Any:
        started = time.perf_counter()
        result = original_get(url, **kwargs)
        elapsed = time.perf_counter() - started
        ordinal = len(transport_rows) + 1
        clock.injected_seconds += 0.05
        transport_rows.append(
            {
                "ordinal": ordinal,
                "url": url,
                "local_fake_seconds": round(elapsed, 6),
                "simulated_external_seconds": 0.05,
                "response_bytes": len(result.body),
            }
        )
        return result

    transport.get = timed_get
    store = acquisition.SECDocumentFileEvidenceStore(
        plan, root_override=run_root / "custody"
    )
    post_intent: list[dict[str, Any]] = []
    original_intent = store.write_request_intent
    feature, prospective = _authority_sets(runner, current, root)

    def intent_then_check(ordinal: int, label: str, material: Any) -> Any:
        started = time.perf_counter()
        path = original_intent(ordinal, label, material)
        row: dict[str, Any] = {
            "ordinal": ordinal,
            "durable_intent_seconds": round(time.perf_counter() - started, 6),
            "checks": [],
        }
        session = current.SourceAuthorityEvaluationSession()
        for context, checks in (
            (context_type.FEATURE, feature),
            (context_type.PROSPECTIVE_DEVELOP, prospective),
        ):
            check_started = time.perf_counter()
            result = current.evaluate_source_authority(
                root,
                publication_context=context,
                checkpoints=checks,
                changed_paths=changed_paths,
                session=session,
            )
            row["checks"].append(
                {
                    "context": context.value,
                    "seconds": round(time.perf_counter() - check_started, 6),
                    "passed": result.passed,
                    "failures": list(result.failures),
                }
            )
        post_intent.append(row)
        return path

    store.write_request_intent = intent_then_check
    result = acquisition.acquire_sec_documents_synthetically(
        plan,
        admission,
        authorization,
        transport,
        store,
        now=lambda: _FIXED_NOW,
        monotonic=clock,
    )
    counters = dataclasses.asdict(result.counters)
    protected = {
        key: value
        for key, value in counters.items()
        if key
        in {
            "credential_reads",
            "account_reads",
            "ai_calls",
            "broker_effects",
            "production_mutations",
        }
    }
    return {
        "outcome": result.outcome.value,
        "reason_code": result.reason_code,
        "mode": result.mode,
        "plan_id": plan.plan_id,
        "attempt_id": str(plan.attempt_id),
        "requests": len(result.requests),
        "counters": counters,
        "protected_counters": protected,
        "transport": transport_rows,
        "post_intent": post_intent,
        "attempt_root": result.attempt_root,
        "diagnostic_feature_range": diagnostic_range.to_record(),
    }


def run_worker(schedule_path: Path, label: str, sample: int, output: Path) -> None:
    schedule = _load_schedule(schedule_path)
    source = schedule["sources"][label]
    root = Path(str(source["root"])).resolve()
    identity = _assert_frozen_source(schedule, label, root)
    runner, current, context_type, acquisition, native = _import_source(root)
    metrics, restore = _instrument(current, runner)
    try:
        changed_paths = _changed_paths(root, identity["head"])
        feature, prospective = _authority_sets(runner, current, root)
        phases: dict[str, Any] = {}
        cold_session = current.SourceAuthorityEvaluationSession()
        phases["cold"] = _evaluate_pair(
            current,
            context_type,
            root,
            feature,
            prospective,
            changed_paths,
            session=cold_session,
            label="cold",
        )
        phases["warm"] = _evaluate_pair(
            current,
            context_type,
            root,
            feature,
            prospective,
            changed_paths,
            session=cold_session,
            label="warm",
        )
        run_root = schedule_path.parent / f"{label}-{sample}"
        run_root.mkdir()
        phases["fake_acquisition"] = _run_fake_acquisition(
            root,
            run_root,
            acquisition,
            native,
            current,
            context_type,
            runner,
            changed_paths,
        )
        ending = _assert_frozen_source(schedule, label, root)
        if ending != identity:
            raise ComparativeDiagnosticError("source identity changed during worker")
        payload = {
            "schema": SCHEMA,
            "source": label,
            "sample": sample,
            "process_pid": os.getpid(),
            "identity": identity,
            "changed_paths": list(changed_paths),
            "phases": phases,
            "instrumentation": metrics,
        }
    finally:
        restore()
    _write_json(output, payload)


def run_schedule(schedule_path: Path, *, source: str | None = None) -> Path:
    schedule = _load_schedule(schedule_path)
    labels = [source] if source is not None else ["baseline", "candidate"]
    results: list[Path] = []
    for label in labels:
        for sample in range(1, WORKER_COUNT + 1):
            output = schedule_path.parent / f"{label}-{sample}.json"
            command = (
                str(SHARED_PYTHON),
                str(Path(__file__).resolve()),
                "--worker",
                "--schedule",
                str(schedule_path),
                "--source",
                label,
                "--sample",
                str(sample),
                "--output",
                str(output),
            )
            process_record: dict[str, Any] = {
                "schema": SCHEMA,
                "source": label,
                "sample": sample,
                "command": list(command),
                "cwd": str(schedule["sources"][label]["root"]),
                "timeout_seconds": 180,
            }
            try:
                completed = subprocess.run(
                    command,
                    cwd=Path(str(schedule["sources"][label]["root"])),
                    capture_output=True,
                    check=False,
                    timeout=180,
                    env={
                        **os.environ,
                        "PYTHONDONTWRITEBYTECODE": "1",
                        "PYTEST_ADDOPTS": "-p no:cacheprovider",
                    },
                )
            except subprocess.TimeoutExpired as error:
                stdout = error.stdout or b""
                stderr = error.stderr or b""
                process_record.update(
                    {
                        "timed_out": True,
                        "exit_code": None,
                        "stdout_sha256": hashlib.sha256(stdout).hexdigest(),
                        "stderr_sha256": hashlib.sha256(stderr).hexdigest(),
                    }
                )
                _write_json(
                    schedule_path.parent / f"{label}-{sample}-process.json",
                    process_record,
                )
                (schedule_path.parent / f"{label}-{sample}-stdout.bin").write_bytes(
                    stdout
                )
                (schedule_path.parent / f"{label}-{sample}-stderr.bin").write_bytes(
                    stderr
                )
                raise ComparativeDiagnosticError(
                    f"{label} sample {sample} timed out without rerun"
                ) from error
            process_record.update(
                {
                    "timed_out": False,
                    "exit_code": completed.returncode,
                    "stdout_sha256": hashlib.sha256(completed.stdout).hexdigest(),
                    "stderr_sha256": hashlib.sha256(completed.stderr).hexdigest(),
                }
            )
            _write_json(
                schedule_path.parent / f"{label}-{sample}-process.json", process_record
            )
            (schedule_path.parent / f"{label}-{sample}-stdout.bin").write_bytes(
                completed.stdout
            )
            (schedule_path.parent / f"{label}-{sample}-stderr.bin").write_bytes(
                completed.stderr
            )
            if completed.returncode:
                raise ComparativeDiagnosticError(
                    f"{label} sample {sample} failed without rerun: "
                    f"exit {completed.returncode}"
                )
            if not output.is_file():
                raise ComparativeDiagnosticError(
                    f"{label} sample {sample} wrote no result"
                )
            results.append(output)
    summary = schedule_path.parent / "summary.json"
    payload = {
        "schema": SCHEMA,
        "schedule": str(schedule_path),
        "sources": labels,
        "samples": [json.loads(path.read_text(encoding="utf-8")) for path in results],
    }
    _write_json(summary, payload)
    return summary


def summarize(summary_path: Path) -> dict[str, Any]:
    payload = json.loads(summary_path.read_text(encoding="utf-8"))
    rows: dict[str, list[float]] = {}
    for sample in payload["samples"]:
        for row in sample["phases"]["cold"]["rows"] + sample["phases"]["warm"]["rows"]:
            key = f"{sample['source']}/{row['label']}/{row['context']}"
            rows.setdefault(key, []).append(float(row["seconds"]))
    return {
        "schema": SCHEMA,
        "summary": {
            key: {
                "samples": values,
                "median_seconds": statistics.median(values),
                "min_seconds": min(values),
                "max_seconds": max(values),
            }
            for key, values in sorted(rows.items())
        },
    }


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--schedule", type=Path)
    parser.add_argument("--baseline-root", type=Path)
    parser.add_argument("--candidate-root", type=Path)
    parser.add_argument("--source", choices=("baseline", "candidate"))
    parser.add_argument("--sample", type=int)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--worker", action="store_true")
    parser.add_argument("--run", action="store_true")
    parser.add_argument("--summarize", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.worker:
        if (
            not args.schedule
            or not args.source
            or args.sample is None
            or not args.output
        ):
            raise ComparativeDiagnosticError(
                "worker requires schedule/source/sample/output"
            )
        run_worker(args.schedule, args.source, args.sample, args.output)
        return 0
    if args.run:
        if not args.schedule:
            raise ComparativeDiagnosticError("--run requires --schedule")
        print(run_schedule(args.schedule, source=args.source))
        return 0
    if args.summarize:
        if not args.schedule:
            raise ComparativeDiagnosticError("--summarize requires --schedule")
        print(json.dumps(summarize(args.schedule), indent=2, sort_keys=True))
        return 0
    if not args.baseline_root or not args.candidate_root:
        raise ComparativeDiagnosticError("schedule requires both source roots")
    print(freeze_schedule(args.baseline_root, args.candidate_root))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except ComparativeDiagnosticError as error:
        print(f"PM-PAR6 comparative diagnostic failed: {error}", file=sys.stderr)
        raise SystemExit(2) from error
