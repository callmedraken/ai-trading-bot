"""Current additive proof for reusing certified source across docs-only suffixes.

The exact-head resolver remains the historical owner in ``checkpoint_runner``.
This module only admits the newer, bounded integration composition when every
part of the source and CI lineage is independently proven.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import zipfile
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import quote

from scripts.distributed_full import (
    ACTIVE_COVERAGE_JOB_NAME,
    ACTIVE_COVERAGE_SCHEMA,
    ACTIVE_COVERAGE_STEP_NAME,
    FULL_LANE_NAMES,
    FULL_TOPOLOGY_VERSION,
    HISTORICAL_ACTIVE_COVERAGE_SCHEMA,
    HISTORICAL_FULL_TOPOLOGY_VERSION,
    checked_full_topology_for_source,
    source_requires_authenticated_active_coverage,
    source_uses_active_coverage_from_full,
)

REASON = "certified_feature_source_with_docs_only_descendant"
PM_SYNC_EVIDENCE_CLASS = "pm_feature_synchronization"
FEATURE_PREFIXES = (
    "feature/robinhood-",
    "feature/research-",
    "feature/test-suite-",
)
WORKFLOW_PATH = ".github/workflows/checkpoint-source-gates.yml"


def _require(condition: object) -> None:
    if not condition:
        raise ValueError("incomplete docs-descendant reuse proof")


def _page(value: object, field: str) -> list[dict[str, Any]]:
    _require(type(value) is dict)
    items = value.get(field)
    _require(type(items) is list and all(type(item) is dict for item in items))
    _require(type(value.get("total_count")) is int)
    _require(value["total_count"] == len(items) <= 100)
    return items


def _run_identity(
    run: Mapping[str, Any],
    *,
    repository: str,
    repository_id: int,
    workflow: Mapping[str, Any],
    head: str,
    branch: str,
    run_id: int,
) -> None:
    _require(type(run.get("id")) is int and run.get("id") == run_id)
    _require(type(run.get("run_attempt")) is int and run.get("run_attempt") == 1)
    _require(run.get("repository", {}).get("full_name") == repository)
    _require(
        type(run.get("repository", {}).get("id")) is int
        and run.get("repository", {}).get("id") == repository_id
    )
    _require(run.get("head_repository", {}).get("full_name") == repository)
    _require(
        type(run.get("head_repository", {}).get("id")) is int
        and run.get("head_repository", {}).get("id") == repository_id
    )
    _require(run.get("name") == workflow["name"])
    _require(run.get("workflow_id") == workflow["id"])
    _require(run.get("path") == WORKFLOW_PATH)
    _require(run.get("head_sha") == head and run.get("head_branch") == branch)
    _require(run.get("event") == "push")
    _require(run.get("status") == "completed")
    _require(run.get("conclusion") == "success")


def _job_success(
    jobs: Mapping[str, Mapping[str, Any]],
    name: str,
    *,
    run_id: int,
    head: str,
    steps: Sequence[str],
) -> None:
    job = jobs.get(name)
    _require(job is not None)
    _require(
        job.get("status") == "completed"
        and job.get("conclusion") == "success"
        and job.get("run_id") == run_id
        and job.get("run_attempt") == 1
        and job.get("head_sha") == head
    )
    step_list = job.get("steps")
    _require(type(step_list) is list)
    step_map = {step.get("name"): step for step in step_list}
    _require(len(step_map) == len(step_list))
    for step in steps:
        selected = step_map.get(step)
        _require(
            type(selected) is dict
            and selected.get("status") == "completed"
            and selected.get("conclusion") == "success"
        )


def _jobs_for_run(
    lookup: Callable[[str], object],
    *,
    prefix: str,
    run_id: int,
    head: str,
) -> dict[str, dict[str, Any]]:
    jobs = _page(
        lookup(f"{prefix}/actions/runs/{run_id}/attempts/1/jobs?per_page=100"),
        "jobs",
    )
    names = [job.get("name") for job in jobs]
    _require(all(type(name) is str for name in names))
    _require(len(names) == len(set(names)))
    _require(all(type(job.get("run_id")) is int for job in jobs))
    _require(all(job.get("run_id") == run_id for job in jobs))
    _require(all(type(job.get("run_attempt")) is int for job in jobs))
    _require(all(job.get("run_attempt") == 1 for job in jobs))
    _require(all(job.get("head_sha") == head for job in jobs))
    return {job["name"]: job for job in jobs}


def _hosted_artifact_record(
    artifact: Mapping[str, Any],
    *,
    name: str,
    repository_id: int,
    run_id: int,
    head: str,
    branch: str,
    run_attempt: int = 1,
) -> dict[str, Any]:
    _require(
        type(run_attempt) is int
        and run_attempt in (1, 2)
        and type(artifact.get("id")) is int
        and artifact["id"] > 0
        and artifact.get("name") == name
        and type(artifact.get("digest")) is str
        and re.fullmatch(r"sha256:[0-9a-f]{64}", artifact["digest"])
        and type(artifact.get("size_in_bytes")) is int
        and artifact["size_in_bytes"] > 0
        and artifact.get("expired") is False
    )
    workflow_run = artifact.get("workflow_run")
    _require(
        type(workflow_run) is dict
        and workflow_run.get("id") == run_id
        and workflow_run.get("repository_id") == repository_id
        and workflow_run.get("head_repository_id") == repository_id
        and workflow_run.get("head_sha") == head
        and workflow_run.get("head_branch") == branch
    )
    return {
        "id": artifact["id"],
        "name": name,
        "digest": artifact["digest"],
        "size_in_bytes": artifact["size_in_bytes"],
        "expired": False,
        "run_id": run_id,
        "run_attempt": run_attempt,
        "repository_id": repository_id,
        "head": head,
        "branch": branch,
    }


def _active_coverage_report_from_artifact(
    lookup: Callable[[str], object],
    *,
    prefix: str,
    workflow: Mapping[str, Any],
    repository: str,
    repository_id: int,
    head: str,
    tree: str,
    branch: str,
    run_id: int,
    full_lanes: Sequence[str],
    require_v2: bool,
    publication_route: Mapping[str, Any],
    jobs: Mapping[str, Mapping[str, Any]],
    run_attempt: int = 1,
) -> dict[str, Any]:
    """Authenticate and validate the v2 active-coverage artifact exactly once."""
    _require(type(run_attempt) is int and run_attempt in (1, 2))
    artifacts = _page(
        lookup(f"{prefix}/actions/runs/{run_id}/artifacts?per_page=100"),
        "artifacts",
    )
    expected_names = {
        "checkpoint-source-gate-static",
        "checkpoint-source-gate-active-coverage-from-full",
        *(f"canonical-certification-full-{lane}" for lane in full_lanes),
    }
    selected: dict[str, Mapping[str, Any]] = {}
    for name in expected_names:
        matches = [item for item in artifacts if item.get("name") == name]
        _require(len(matches) == 1)
        selected[name] = matches[0]
    records = {
        name: _hosted_artifact_record(
            item,
            name=name,
            repository_id=repository_id,
            run_id=run_id,
            head=head,
            branch=branch,
            run_attempt=run_attempt,
        )
        for name, item in selected.items()
    }
    route_artifact = publication_route.get("artifact")
    _require(type(route_artifact) is dict)
    for key in (
        "id",
        "name",
        "digest",
        "size_in_bytes",
        "expired",
        "run_id",
        "repository_id",
        "head",
        "branch",
    ):
        _require(
            route_artifact.get(key) == records["checkpoint-source-gate-static"].get(key)
        )

    proof_record = records["checkpoint-source-gate-active-coverage-from-full"]
    archive = lookup(f"{prefix}/actions/artifacts/{proof_record['id']}/zip")
    _require(
        type(archive) is bytes
        and len(archive) == proof_record["size_in_bytes"]
        and len(archive) <= 10_000_000
        and hashlib.sha256(archive).hexdigest()
        == proof_record["digest"].removeprefix("sha256:")
    )
    reports: list[tuple[bytes, dict[str, Any]]] = []
    with zipfile.ZipFile(io.BytesIO(archive)) as zipped:
        entries = zipped.infolist()
        _require(
            len(entries) <= 100
            and sum(item.file_size for item in entries) <= 10_000_000
        )
        seen: set[str] = set()
        for entry in entries:
            path = PurePosixPath(entry.filename)
            _require(
                entry.filename not in seen
                and not path.is_absolute()
                and not any(part in {"", ".", ".."} for part in path.parts)
            )
            seen.add(entry.filename)
            if entry.is_dir() or path.name != "report.json":
                continue
            _require(entry.file_size <= 5_000_000)
            raw = zipped.read(entry)
            report = json.loads(raw.decode("utf-8", errors="strict"))
            _require(type(report) is dict)
            reports.append((raw, report))
    _require(len(reports) == 1)
    raw_report, report = reports[0]
    lanes = tuple(full_lanes)
    expected_lane_jobs = {
        lane: jobs[f"certification-full ({lane})"].get("id") for lane in lanes
    }
    expected_lane_artifacts = {
        lane: records[f"canonical-certification-full-{lane}"] for lane in lanes
    }
    exact_identity = (
        report.get("status") == "passed"
        and report.get("repository") == repository
        and report.get("workflow") == workflow.get("name")
        and report.get("run_id") == run_id
        and report.get("run_attempt") == run_attempt
        and report.get("head") == head
        and report.get("tree") == tree
        and report.get("branch") == branch
        and report.get("checkpoint") == publication_route.get("checkpoint")
    )
    if require_v2:
        _require(
            report.get("schema") == ACTIVE_COVERAGE_SCHEMA
            and exact_identity
            and report.get("publication_range") == publication_route.get("range")
            and report.get("source_static_artifact")
            == records["checkpoint-source-gate-static"]
            and report.get("full_lane_jobs") == expected_lane_jobs
            and report.get("full_lane_artifacts") == expected_lane_artifacts
        )
    else:
        _require(
            report.get("schema") == HISTORICAL_ACTIVE_COVERAGE_SCHEMA
            and exact_identity
            and type(report.get("full_topology_version")) is str
        )
    active_modules = report.get("expected_active_modules")
    verified_modules = report.get("verified_active_modules")
    expected_cases = report.get("expected_testcases")
    verified_cases = report.get("verified_testcases")
    _require(
        type(active_modules) is list
        and active_modules
        and all(type(module) is str for module in active_modules)
        and len(active_modules) == len(set(active_modules))
        and type(verified_modules) is list
        and verified_modules == sorted(active_modules)
    )
    if require_v2:
        _require(
            type(expected_cases) is dict
            and type(verified_cases) is dict
            and set(expected_cases) == set(active_modules)
            and set(verified_cases) == set(active_modules)
        )
        for module in active_modules:
            expected_ids = expected_cases[module]
            observed_ids = verified_cases[module]
            _require(
                type(expected_ids) is list
                and expected_ids
                and all(type(item) is str for item in expected_ids)
                and len(expected_ids) == len(set(expected_ids))
                and type(observed_ids) is list
                and observed_ids == sorted(expected_ids)
                and len(observed_ids) == len(set(observed_ids))
            )
        if report.get("totals", {}).get("active_cases") != sum(
            len(expected_cases[module]) for module in active_modules
        ):
            raise ValueError("active-coverage proof testcase total is incomplete")
    if report.get("totals", {}).get("expected_active_modules") != len(active_modules):
        raise ValueError("active-coverage proof module total is incomplete")
    if report.get("totals", {}).get("verified_active_modules") != len(active_modules):
        raise ValueError("active-coverage proof verified module total is incomplete")
    lane_reports = report.get("lanes")
    _require(type(lane_reports) is dict and set(lane_reports) == set(lanes))
    if require_v2:
        for lane in lanes:
            lane_report = lane_reports[lane]
            _require(
                type(lane_report) is dict
                and lane_report.get("job_id") == expected_lane_jobs[lane]
                and lane_report.get("artifact") == expected_lane_artifacts[lane]
            )
    return {
        "proof_schema": report.get("schema"),
        "workflow_id": workflow.get("id"),
        "active_coverage_artifact": proof_record,
        "active_coverage_report_sha256": hashlib.sha256(raw_report).hexdigest(),
        "source_static_artifact": records["checkpoint-source-gate-static"],
        "full_lane_artifacts": expected_lane_artifacts,
        "full_lane_jobs": expected_lane_jobs,
        "publication_range": publication_route.get("range"),
        "historical_gaps": (
            []
            if require_v2
            else [
                "active proof does not bind publication range",
                "active proof does not bind hosted lane artifact identities",
                "active proof does not contain independent testcase collection",
            ]
        ),
    }


def refresh_retained_feature_full_metadata(
    lookup: Callable[[str], object],
    *,
    repository: str,
    repository_id: int,
    branch: str,
    head: str,
    tree: str,
    run_id: int,
    evidence: Mapping[str, Any],
) -> None:
    """Refresh mutable run/job/artifact authority without redownloading archives."""
    from scripts.checkpoint_runner import REVIEWED_SKIPPED_CERTIFICATION_JOB
    from scripts.distributed_full import FULL_LANE_NAMES

    prefix = f"repos/{repository}"
    run = lookup(f"{prefix}/actions/runs/{run_id}")
    _require(type(run) is dict)
    _run_identity(
        run,
        repository=repository,
        repository_id=repository_id,
        workflow={
            "id": evidence.get("workflow_id"),
            "name": "Checkpoint Source Gates",
        },
        head=head,
        branch=branch,
        run_id=run_id,
    )
    _require(run.get("head_commit", {}).get("tree_id") == tree)
    workflow_id = evidence.get("workflow_id")
    workflow = lookup(f"{prefix}/actions/workflows/{workflow_id}")
    _require(
        type(workflow) is dict
        and workflow.get("id") == workflow_id
        and workflow.get("name") == "Checkpoint Source Gates"
        and workflow.get("path") == WORKFLOW_PATH
        and workflow.get("state") == "active"
    )
    lane_names = tuple(evidence.get("full_lane_jobs", {}))
    _require(lane_names in (FULL_LANE_NAMES, tuple(f"broad-{i}" for i in range(1, 8))))
    jobs = _jobs_for_run(lookup, prefix=prefix, run_id=run_id, head=head)
    full_jobs = {f"certification-full ({lane})" for lane in lane_names}
    expected_jobs = {
        "source-static",
        "active-tests",
        *full_jobs,
        "full-tests",
        REVIEWED_SKIPPED_CERTIFICATION_JOB,
        "source-gates",
        ACTIVE_COVERAGE_JOB_NAME,
    }
    _require(set(jobs) == expected_jobs)
    _require(
        jobs["active-tests"].get("status") == "completed"
        and jobs["active-tests"].get("conclusion") == "skipped"
        and jobs["active-tests"].get("steps") == []
    )
    _job_success(
        jobs,
        "active-coverage-from-full",
        run_id=run_id,
        head=head,
        steps=(ACTIVE_COVERAGE_STEP_NAME,),
    )
    for lane in lane_names:
        _job_success(
            jobs,
            f"certification-full ({lane})",
            run_id=run_id,
            head=head,
            steps=(
                "Run canonical certification profile",
                "Enforce canonical certification hygiene budget",
            ),
        )
        _require(
            jobs[f"certification-full ({lane})"].get("id")
            == evidence["full_lane_jobs"][lane]
        )
    for skipped_name in ("full-tests", REVIEWED_SKIPPED_CERTIFICATION_JOB):
        _require(
            jobs[skipped_name].get("status") == "completed"
            and jobs[skipped_name].get("conclusion") == "skipped"
            and jobs[skipped_name].get("steps") == []
        )
    _job_success(
        jobs,
        "source-static",
        run_id=run_id,
        head=head,
        steps=(
            "Resolve source gate route",
            "Verify active checkpoint static authority",
        ),
    )
    _job_success(
        jobs,
        "source-gates",
        run_id=run_id,
        head=head,
        steps=("Require source gate success",),
    )
    artifacts = _page(
        lookup(f"{prefix}/actions/runs/{run_id}/artifacts?per_page=100"),
        "artifacts",
    )
    expected_records = {
        "checkpoint-source-gate-static": evidence.get("source_static_artifact"),
        "checkpoint-source-gate-active-coverage-from-full": evidence.get(
            "active_coverage_artifact"
        ),
        **{
            f"canonical-certification-full-{lane}": evidence.get(
                "full_lane_artifacts", {}
            ).get(lane)
            for lane in lane_names
        },
    }
    for name, expected in expected_records.items():
        matches = [item for item in artifacts if item.get("name") == name]
        _require(len(matches) == 1 and type(expected) is dict)
        current = _hosted_artifact_record(
            matches[0],
            name=name,
            repository_id=repository_id,
            run_id=run_id,
            head=head,
            branch=branch,
        )
        _require(current == expected)


def _prove_feature_full(
    lookup: Callable[[str], object],
    *,
    prefix: str,
    workflow: Mapping[str, Any],
    repository: str,
    repository_id: int,
    specs: Mapping[str, Any],
    head: str,
    tree: str,
    branch: str,
    run: Mapping[str, Any],
    current_run_id: int | None,
    runner: Any,
    repo_root: Path | None = None,
) -> dict[str, Any] | None:
    run_id = run.get("id")
    if (
        type(run_id) is not int
        or run_id <= 0
        or (
            current_run_id is not None
            and (type(current_run_id) is not int or not 0 < run_id < current_run_id)
        )
    ):
        return None
    _run_identity(
        run,
        repository=repository,
        repository_id=repository_id,
        workflow=workflow,
        head=head,
        branch=branch,
        run_id=run_id,
    )
    detail = lookup(f"{prefix}/actions/runs/{run_id}")
    _require(type(detail) is dict)
    _run_identity(
        detail,
        repository=repository,
        repository_id=repository_id,
        workflow=workflow,
        head=head,
        branch=branch,
        run_id=run_id,
    )
    publication_route = None
    if branch == runner.ARCH152_PM2D_B1_BRANCH:
        try:
            publication_route = runner.verify_source_static_publication_route(
                lookup,
                repo_root=(
                    repo_root
                    if repo_root is not None
                    else Path(runner.__file__).resolve().parents[1]
                ),
                repository=repository,
                repository_id=repository_id,
                run=detail,
            )
        except (OSError, RuntimeError, ValueError, KeyError, TypeError):
            return None
        if (
            publication_route["range"]["head"] != head
            or publication_route["range"]["tree"] != tree
            or publication_route["range"]["branch"] != branch
        ):
            return None
        checkpoint = publication_route["checkpoint"]
        profile = publication_route["profile"]
    else:
        checkpoint = runner.resolve_ci_checkpoint(specs, branch, "push")
        profile = runner.resolve_ci_certification_profile(checkpoint)
    if checkpoint is None or profile != "full":
        return None
    source_root = (
        repo_root
        if repo_root is not None
        else Path(runner.__file__).resolve().parents[1]
    )
    full_lanes = checked_full_topology_for_source(source_root, head, expected_tree=tree)
    if full_lanes is None:
        return None
    full_jobs = tuple(f"certification-full ({lane})" for lane in full_lanes)
    uses_active_coverage = source_uses_active_coverage_from_full(
        source_root, head, expected_tree=tree
    )
    jobs = _jobs_for_run(lookup, prefix=prefix, run_id=run_id, head=head)
    expected = {
        "source-static",
        "active-tests",
        *full_jobs,
        "full-tests",
        runner.REVIEWED_SKIPPED_CERTIFICATION_JOB,
        "source-gates",
    }
    if uses_active_coverage:
        expected.add(ACTIVE_COVERAGE_JOB_NAME)
    _require(set(jobs) == expected)
    lane_ids = [jobs[name].get("id") for name in full_jobs]
    _require(
        all(type(job_id) is int and job_id > 0 for job_id in lane_ids)
        and len(lane_ids) == len(set(lane_ids))
    )
    _job_success(
        jobs,
        "source-static",
        run_id=run_id,
        head=head,
        steps=(
            "Resolve source gate route",
            "Verify active checkpoint static authority",
        ),
    )
    if uses_active_coverage and checkpoint == runner.ARCH152_PM_PAR2_NAME:
        skipped_active = jobs["active-tests"]
        _require(
            skipped_active.get("status") == "completed"
            and skipped_active.get("conclusion") == "skipped"
            and skipped_active.get("steps") == []
        )
        _job_success(
            jobs,
            ACTIVE_COVERAGE_JOB_NAME,
            run_id=run_id,
            head=head,
            steps=(ACTIVE_COVERAGE_STEP_NAME,),
        )
    else:
        _job_success(
            jobs,
            "active-tests",
            run_id=run_id,
            head=head,
            steps=("Verify active checkpoint tests",),
        )
        if uses_active_coverage:
            skipped_ac = jobs[ACTIVE_COVERAGE_JOB_NAME]
            _require(
                skipped_ac.get("status") == "completed"
                and skipped_ac.get("conclusion") == "skipped"
                and skipped_ac.get("steps") == []
            )
    for lane in full_jobs:
        _job_success(
            jobs,
            lane,
            run_id=run_id,
            head=head,
            steps=(
                "Run canonical certification profile",
                "Enforce canonical certification hygiene budget",
            ),
        )
    skipped = jobs["full-tests"]
    _require(
        skipped.get("status") == "completed"
        and skipped.get("conclusion") == "skipped"
        and skipped.get("steps") == []
    )
    skipped_certification = jobs[runner.REVIEWED_SKIPPED_CERTIFICATION_JOB]
    _require(
        skipped_certification.get("status") == "completed"
        and skipped_certification.get("conclusion") == "skipped"
        and skipped_certification.get("steps") == []
    )
    _job_success(
        jobs,
        "source-gates",
        run_id=run_id,
        head=head,
        steps=("Require source gate success",),
    )
    proof = {
        "head": head,
        "tree": None,
        "branch": branch,
        "run_id": run_id,
        "run_attempt": 1,
        "checkpoint": checkpoint,
        "profile": "full",
        "full_topology_version": (
            FULL_TOPOLOGY_VERSION
            if full_lanes == FULL_LANE_NAMES
            else HISTORICAL_FULL_TOPOLOGY_VERSION
        ),
        "full_lane_jobs": list(full_jobs),
    }
    if publication_route is not None:
        proof["publication_route"] = publication_route
    if uses_active_coverage and checkpoint == runner.ARCH152_PM_PAR2_NAME:
        _require(publication_route is not None)
        requires_authenticated_active_coverage = (
            source_requires_authenticated_active_coverage(
                source_root, head, expected_tree=tree
            )
        )
        proof["active_coverage_evidence"] = _active_coverage_report_from_artifact(
            lookup,
            prefix=prefix,
            workflow=workflow,
            repository=repository,
            repository_id=repository_id,
            head=head,
            tree=tree,
            branch=branch,
            run_id=run_id,
            full_lanes=full_lanes,
            require_v2=requires_authenticated_active_coverage,
            publication_route=publication_route,
            jobs=jobs,
        )
    return proof


def verify_exact_feature_full_run(
    lookup: Callable[[str], object],
    *,
    repo_root: Path,
    repository: str,
    run_id: int,
    expected_branch: str,
    runner: Any,
) -> dict[str, Any]:
    """Verify one explicitly selected feature FULL run and its hosted range.

    The caller supplies the run identity rather than allowing this helper to
    choose among historical runs.  The source-static artifact proves the
    original nonempty push range, and the FULL jobs prove the matching
    certification.  A docs-only descendant is a separate caller proof.
    """
    prefix = f"repos/{repository}"
    try:
        _require(
            type(repository) is str
            and repository == runner.SOURCE_REPOSITORY
            and type(run_id) is int
            and run_id > 0
            and type(expected_branch) is str
            and expected_branch == runner.ARCH152_PM2D_B1_BRANCH
        )
        repository_detail = lookup(prefix)
        _require(
            type(repository_detail) is dict
            and repository_detail.get("full_name") == repository
            and type(repository_detail.get("id")) is int
            and repository_detail["id"] > 0
        )
        repository_id = repository_detail["id"]
        workflow = lookup(f"{prefix}/actions/workflows/checkpoint-source-gates.yml")
        _require(
            type(workflow) is dict
            and type(workflow.get("id")) is int
            and workflow["id"] > 0
            and workflow.get("name") == "Checkpoint Source Gates"
            and workflow.get("path") == WORKFLOW_PATH
            and workflow.get("state") == "active"
        )
        run = lookup(f"{prefix}/actions/runs/{run_id}")
        _require(type(run) is dict)
        head = run.get("head_sha")
        head_commit = run.get("head_commit")
        tree = head_commit.get("tree_id") if type(head_commit) is dict else None
        _run_identity(
            run,
            repository=repository,
            repository_id=repository_id,
            workflow=workflow,
            head=head,
            branch=expected_branch,
            run_id=run_id,
        )
        _require(
            type(head) is str
            and re.fullmatch(r"[0-9a-f]{40}", head)
            and type(tree) is str
            and re.fullmatch(r"[0-9a-f]{40}", tree)
            and head_commit.get("id") == head
        )
        proof = _prove_feature_full(
            lookup,
            prefix=prefix,
            workflow=workflow,
            repository=repository,
            repository_id=repository_id,
            specs=runner._checkpoint_specs(),
            head=head,
            tree=tree,
            branch=expected_branch,
            run=run,
            current_run_id=None,
            runner=runner,
            repo_root=repo_root,
        )
        _require(type(proof) is dict)
        route = proof.get("publication_route")
        _require(
            type(route) is dict
            and route.get("checkpoint") == runner.ARCH152_PM_PAR2_NAME
            and route.get("profile") == "full"
            and type(route.get("range")) is dict
            and route["range"].get("head") == head
            and route["range"].get("tree") == tree
            and route["range"].get("branch") == expected_branch
        )
        proof["tree"] = tree
        proof["repository"] = repository
        proof["repository_id"] = repository_id
        return proof
    except Exception:
        raise ValueError("exact feature FULL source evidence unavailable") from None


def _prove_docs_gate(
    lookup: Callable[[str], object],
    *,
    prefix: str,
    workflow: Mapping[str, Any],
    repository: str,
    repository_id: int,
    head: str,
    branch: str,
    current_run_id: int,
) -> dict[str, Any] | None:
    from scripts import checkpoint_runner as runner

    runs = _page(
        lookup(
            f"{prefix}/actions/workflows/{workflow['id']}/runs"
            f"?head_sha={head}&event=push&per_page=100"
        ),
        "workflow_runs",
    )
    matches: list[dict[str, Any]] = []
    for run in runs:
        run_id = run.get("id")
        if (
            run.get("head_branch") != branch
            or type(run_id) is not int
            or not 0 < run_id < current_run_id
        ):
            continue
        _run_identity(
            run,
            repository=repository,
            repository_id=repository_id,
            workflow=workflow,
            head=head,
            branch=branch,
            run_id=run_id,
        )
        jobs = _jobs_for_run(lookup, prefix=prefix, run_id=run_id, head=head)
        from scripts.distributed_full import SKIPPED_FULL_JOB

        expected = {
            "source-static",
            "active-tests",
            "full-tests",
            runner.REVIEWED_SKIPPED_CERTIFICATION_JOB,
            SKIPPED_FULL_JOB,
            "source-gates",
        }
        if set(jobs) != expected:
            continue
        _job_success(
            jobs,
            "source-static",
            run_id=run_id,
            head=head,
            steps=("Classify changed paths",),
        )
        _job_success(
            jobs,
            "source-gates",
            run_id=run_id,
            head=head,
            steps=("Require source gate success",),
        )
        for name in (
            "active-tests",
            "full-tests",
            runner.REVIEWED_SKIPPED_CERTIFICATION_JOB,
            SKIPPED_FULL_JOB,
        ):
            skipped = jobs[name]
            _require(
                skipped.get("status") == "completed"
                and skipped.get("conclusion") == "skipped"
            )
        matches.append({"run_id": run_id, "run_attempt": 1, "branch": branch})
    if len(matches) != 1:
        return None
    return matches[0]


def _docs_suffix(
    repo_root: Path,
    runner: Any,
    *,
    candidate: str,
    head: str,
) -> tuple[list[dict[str, Any]], str]:
    commits = runner._git_output(
        repo_root, "rev-list", "--ancestry-path", "--reverse", f"{candidate}..{head}"
    ).splitlines()
    _require(commits)
    suffix: list[dict[str, Any]] = []
    for commit in commits:
        _require(re.fullmatch(r"[0-9a-f]{40}", commit))
        parents = runner._git_output(
            repo_root, "rev-list", "--parents", "-n", "1", commit
        ).split()
        _require(len(parents) == 2 and parents[0] == commit)
        paths = runner._git_output(
            repo_root, "diff", "--name-only", parents[1], commit
        ).splitlines()
        _require(paths and runner.classify_changed_paths(paths) == "DOCS_ONLY")
        suffix.append({"commit": commit, "parent": parents[1], "paths": paths})
    digest = hashlib.sha256(
        json.dumps(suffix, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    return suffix, digest


def _strict_docs_suffix(
    repo_root: Path,
    runner: Any,
    *,
    candidate: str,
    head: str,
) -> tuple[list[dict[str, Any]], str]:
    """Prove a complete first-parent suffix has only single-parent docs commits."""
    runner._git_output(repo_root, "merge-base", "--is-ancestor", candidate, head)
    commits = runner._git_output(
        repo_root,
        "rev-list",
        "--first-parent",
        "--reverse",
        f"{candidate}..{head}",
    ).splitlines()
    all_commits = runner._git_output(
        repo_root,
        "rev-list",
        "--ancestry-path",
        "--reverse",
        f"{candidate}..{head}",
    ).splitlines()
    _require(
        bool(commits)
        and commits[-1] == head
        and len(commits) == len(set(commits))
        and commits == all_commits
        and all(re.fullmatch(r"[0-9a-f]{40}", commit) for commit in commits)
    )
    suffix: list[dict[str, Any]] = []
    parent = candidate
    for commit in commits:
        parents = runner._git_output(
            repo_root, "rev-list", "--parents", "-n", "1", commit
        ).split()
        _require(parents == [commit, parent])
        result = runner.subprocess.run(
            (
                "git",
                "diff",
                "--name-only",
                "-z",
                "--no-renames",
                parent,
                commit,
                "--",
            ),
            cwd=repo_root,
            capture_output=True,
            check=False,
            timeout=10,
        )
        _require(result.returncode == 0 and result.stdout.endswith(b"\x00"))
        try:
            raw_paths = result.stdout.decode("utf-8", errors="strict")
        except UnicodeError:
            raise ValueError("incomplete docs-descendant reuse proof") from None
        paths = raw_paths[:-1].split("\x00")
        _require(
            bool(paths)
            and all(paths)
            and len(paths) == len(set(paths))
            and runner.classify_changed_paths(paths) == "DOCS_ONLY"
        )
        suffix.append({"commit": commit, "parent": parent, "paths": paths})
        parent = commit
    digest = hashlib.sha256(
        json.dumps(suffix, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    return suffix, digest


def _source_static_report(
    lookup: Callable[[str], object],
    *,
    prefix: str,
    repository_id: int,
    run: Mapping[str, Any],
    branch: str,
    repo_root: Path,
    runner: Any,
    expected_mode: str,
    expected_checkpoint: str | None = None,
    allow_develop_full_route: bool = False,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    """Bind one run to its unique source-static classification artifact."""
    run_id = run.get("id")
    head = run.get("head_sha")
    _require(type(run_id) is int and run_id > 0)
    _require(type(head) is str and re.fullmatch(r"[0-9a-f]{40}", head))
    artifacts = _page(
        lookup(f"{prefix}/actions/runs/{run_id}/artifacts?per_page=100"),
        "artifacts",
    )
    selected = [
        artifact
        for artifact in artifacts
        if artifact.get("name") == "checkpoint-source-gate-static"
    ]
    _require(len(selected) == 1)
    artifact = selected[0]
    artifact_id = artifact.get("id")
    artifact_digest = artifact.get("digest")
    artifact_size = artifact.get("size_in_bytes")
    workflow_run = artifact.get("workflow_run")
    _require(
        type(artifact_id) is int
        and artifact_id > 0
        and artifact.get("name") == "checkpoint-source-gate-static"
        and type(artifact_digest) is str
        and re.fullmatch(r"sha256:[0-9a-f]{64}", artifact_digest)
        and type(artifact_size) is int
        and artifact_size > 0
        and artifact.get("expired") is False
        and type(workflow_run) is dict
        and workflow_run.get("id") == run_id
        and workflow_run.get("repository_id") == repository_id
        and workflow_run.get("head_repository_id") == repository_id
        and workflow_run.get("head_sha") == head
        and workflow_run.get("head_branch") == branch
    )
    archive = lookup(f"{prefix}/actions/artifacts/{artifact_id}/zip")
    _require(
        type(archive) is bytes
        and 0 < len(archive) <= 50_000_000
        and len(archive) == artifact_size
        and hashlib.sha256(archive).hexdigest()
        == artifact_digest.removeprefix("sha256:")
    )
    classifications: list[dict[str, Any]] = []
    docs_reports: list[dict[str, Any]] = []
    with io.BytesIO(archive) as stream, zipfile.ZipFile(stream) as zipped:
        entries = zipped.infolist()
        _require(
            len(entries) <= 2_000
            and sum(entry.file_size for entry in entries) <= 100_000_000
        )
        names: set[str] = set()
        for entry in entries:
            name = entry.filename
            path = PurePosixPath(name)
            _require(
                name not in names
                and not path.is_absolute()
                and not any(part in {"", ".", ".."} for part in path.parts)
            )
            names.add(name)
            if entry.is_dir() or path.name != "report.json":
                continue
            _require(entry.file_size <= 2_000_000)
            value = json.loads(zipped.read(entry).decode("utf-8", errors="strict"))
            if type(value) is dict:
                if value.get("kind") == "ci_change_classification":
                    classifications.append(value)
                elif value.get("kind") == "docs_only_gate":
                    docs_reports.append(value)
    _require(len(classifications) == 1)
    report = classifications[0]
    before = report.get("source_before")
    after = report.get("source_after")
    _require(
        report.get("schema") == runner.SCHEMA
        and report.get("status") == "PASS"
        and report.get("identity_stable") is True
        and type(before) is dict
        and before == after
        and before.get("head") == head
        and before.get("tree")
        == runner._git_output(
            repo_root, "rev-parse", "--verify", f"{head}^{{tree}}"
        ).lower()
        and before.get("branch") == branch
        and before.get("porcelain") == ""
        and type(report.get("base")) is str
        and re.fullmatch(r"[0-9a-f]{40}", report["base"])
        and type(report.get("changed_paths")) is list
        and report["changed_paths"]
        and all(type(path) is str and path for path in report["changed_paths"])
        and len(report["changed_paths"]) == len(set(report["changed_paths"]))
    )
    record = {
        "base": report["base"],
        "head": head,
        "tree": before["tree"],
        "branch": branch,
        "source": "GITHUB_PUSH",
        "changed_paths": report["changed_paths"],
    }
    verified = runner.range_from_git_objects(repo_root, record)
    mode = runner.classify_changed_paths(verified.changed_paths)
    _require(
        verified.to_record() == record and report.get("mode") == mode == expected_mode
    )
    if expected_mode == "DOCS_ONLY":
        _require(len(docs_reports) == 1)
        docs = docs_reports[0]
        _require(
            docs.get("schema") == runner.SCHEMA
            and docs.get("kind") == "docs_only_gate"
            and docs.get("status") == "PASS"
            and docs.get("identity_stable") is True
            and docs.get("source_before") == before
            and docs.get("source_after") == before
            and docs.get("base") == verified.base
            and docs.get("changed_paths") == list(verified.changed_paths)
            and runner.classify_changed_paths(docs.get("changed_paths", ()))
            == "DOCS_ONLY"
        )
    else:
        _require(not docs_reports)
        specs = runner._checkpoint_specs()
        checkpoint = runner.resolve_ci_checkpoint(
            specs,
            branch,
            "push",
            changed_paths=verified.changed_paths,
            publication_range=verified,
            repo_root=repo_root,
        )
        if allow_develop_full_route:
            _require(
                branch == "develop"
                and expected_checkpoint is None
                and checkpoint is None
                and runner.resolve_ci_certification_profile(checkpoint) is None
            )
        else:
            _require(
                checkpoint is not None
                and runner.resolve_ci_certification_profile(checkpoint) == "full"
                and (expected_checkpoint is None or checkpoint == expected_checkpoint)
            )
    return (
        report,
        verified.to_record(),
        {
            "id": artifact_id,
            "name": "checkpoint-source-gate-static",
            "digest": artifact_digest,
            "size_in_bytes": artifact_size,
        },
    )


def _integration_reuse_document(
    lookup: Callable[[str], object], *, prefix: str, artifact: Mapping[str, Any]
) -> dict[str, Any]:
    artifact_id = artifact.get("id")
    archive = lookup(f"{prefix}/actions/artifacts/{artifact_id}/zip")
    digest = artifact.get("digest")
    size = artifact.get("size_in_bytes")
    _require(
        type(artifact_id) is int
        and type(archive) is bytes
        and 0 < len(archive) <= 50_000_000
        and len(archive) == size
        and type(digest) is str
        and re.fullmatch(r"sha256:[0-9a-f]{64}", digest)
        and hashlib.sha256(archive).hexdigest() == digest.removeprefix("sha256:")
    )
    documents: list[dict[str, Any]] = []
    with io.BytesIO(archive) as stream, zipfile.ZipFile(stream) as zipped:
        entries = zipped.infolist()
        _require(
            len(entries) <= 2_000
            and sum(entry.file_size for entry in entries) <= 100_000_000
        )
        names: set[str] = set()
        for entry in entries:
            path = PurePosixPath(entry.filename)
            _require(
                entry.filename not in names
                and not path.is_absolute()
                and not any(part in {"", ".", ".."} for part in path.parts)
            )
            names.add(entry.filename)
            if path.name == "develop-integration-reuse.json":
                _require(entry.file_size <= 2_000_000)
                value = json.loads(zipped.read(entry).decode("utf-8", errors="strict"))
                _require(type(value) is dict)
                documents.append(value)
    _require(len(documents) == 1)
    return documents[0]


def _prove_docs_run(
    lookup: Callable[[str], object],
    *,
    prefix: str,
    workflow: Mapping[str, Any],
    repository: str,
    repository_id: int,
    run: Mapping[str, Any],
    branch: str,
    current_run_id: int,
    runner: Any,
    repo_root: Path,
) -> dict[str, Any]:
    run_id = run.get("id")
    head = run.get("head_sha")
    _run_identity(
        run,
        repository=repository,
        repository_id=repository_id,
        workflow=workflow,
        head=head,
        branch=branch,
        run_id=run_id,
    )
    _require(run_id < current_run_id)
    jobs = _jobs_for_run(lookup, prefix=prefix, run_id=run_id, head=head)
    from scripts.distributed_full import SKIPPED_FULL_JOB

    expected = {
        "source-static",
        "active-tests",
        "full-tests",
        runner.REVIEWED_SKIPPED_CERTIFICATION_JOB,
        SKIPPED_FULL_JOB,
        "source-gates",
    }
    _require(set(jobs) == expected)
    _job_success(
        jobs,
        "source-static",
        run_id=run_id,
        head=head,
        steps=("Classify changed paths", "Validate docs-only range"),
    )
    _job_success(
        jobs,
        "source-gates",
        run_id=run_id,
        head=head,
        steps=("Require source gate success",),
    )
    for name in expected - {"source-static", "source-gates"}:
        job = jobs[name]
        _require(
            job.get("status") == "completed"
            and job.get("conclusion") == "skipped"
            and job.get("steps") == []
        )
    report, record, artifact = _source_static_report(
        lookup,
        prefix=prefix,
        repository_id=repository_id,
        run=run,
        branch=branch,
        repo_root=repo_root,
        runner=runner,
        expected_mode="DOCS_ONLY",
    )
    suffix, digest = _strict_docs_suffix(
        repo_root, runner, candidate=record["base"], head=record["head"]
    )
    return {
        "run_id": run_id,
        "run_attempt": 1,
        "branch": branch,
        "head": head,
        "base": record["base"],
        "suffix": suffix,
        "suffix_digest": digest,
        "artifact": artifact,
        "classification": report,
    }


def _prove_docs_suffix_gates(
    lookup: Callable[[str], object],
    *,
    prefix: str,
    workflow: Mapping[str, Any],
    repository: str,
    repository_id: int,
    source_branch: str,
    suffix: Sequence[Mapping[str, Any]],
    current_run_id: int,
    runner: Any,
    repo_root: Path,
) -> list[dict[str, Any]]:
    """Require successful docs-only push ranges to cover the full suffix once."""
    commits = [item["commit"] for item in suffix]
    commit_set = set(commits)
    branches = tuple(dict.fromkeys((source_branch, "develop")))
    candidates: list[tuple[dict[str, Any], str]] = []
    for head in commits:
        page = _page(
            lookup(
                f"{prefix}/actions/workflows/{workflow['id']}/runs"
                f"?head_sha={head}&event=push&per_page=100"
            ),
            "workflow_runs",
        )
        for run in page:
            branch = run.get("head_branch")
            if branch in branches and run.get("head_sha") == head:
                candidates.append((run, branch))
    by_branch_head: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for run, branch in candidates:
        by_branch_head.setdefault((branch, run.get("head_sha")), []).append(run)
    proved: list[dict[str, Any]] = []
    covered: dict[str, set[str]] = {branch: set() for branch in branches}
    for (branch, _head), runs in by_branch_head.items():
        _require(len(runs) == 1)
        run = runs[0]
        proof = _prove_docs_run(
            lookup,
            prefix=prefix,
            workflow=workflow,
            repository=repository,
            repository_id=repository_id,
            run=run,
            branch=branch,
            current_run_id=current_run_id,
            runner=runner,
            repo_root=repo_root,
        )
        range_commits = [item["commit"] for item in proof["suffix"]]
        _require(
            set(range_commits) <= commit_set
            and not (covered[branch] & set(range_commits))
        )
        covered[branch].update(range_commits)
        proved.append(proof)
    _require(all(covered[branch] == commit_set for branch in branches) and proved)
    return proved


def _prove_develop_source_acceptance(
    lookup: Callable[[str], object],
    *,
    prefix: str,
    workflow: Mapping[str, Any],
    repository: str,
    repository_id: int,
    candidate: str,
    candidate_tree: str,
    feature_run_id: int,
    current_run_id: int,
    repo_root: Path,
    runner: Any,
) -> dict[str, Any]:
    runs = _page(
        lookup(
            f"{prefix}/actions/workflows/{workflow['id']}/runs"
            f"?head_sha={candidate}&event=push&per_page=100"
        ),
        "workflow_runs",
    )
    matches = [
        run
        for run in runs
        if run.get("head_branch") == "develop" and run.get("head_sha") == candidate
    ]
    _require(len(matches) == 1)
    run = matches[0]
    run_id = run.get("id")
    _require(type(run_id) is int and 0 < run_id < current_run_id)
    _run_identity(
        run,
        repository=repository,
        repository_id=repository_id,
        workflow=workflow,
        head=candidate,
        branch="develop",
        run_id=run_id,
    )
    detail = lookup(f"{prefix}/actions/runs/{run_id}")
    _require(type(detail) is dict)
    _run_identity(
        detail,
        repository=repository,
        repository_id=repository_id,
        workflow=workflow,
        head=candidate,
        branch="develop",
        run_id=run_id,
    )
    jobs = _jobs_for_run(lookup, prefix=prefix, run_id=run_id, head=candidate)
    from scripts.distributed_full import SKIPPED_FULL_JOB

    expected = {
        "source-static",
        "active-tests",
        "full-tests",
        runner.REVIEWED_SKIPPED_CERTIFICATION_JOB,
        SKIPPED_FULL_JOB,
        "source-gates",
    }
    _require(set(jobs) == expected)
    _job_success(
        jobs,
        "source-static",
        run_id=run_id,
        head=candidate,
        steps=(
            "Resolve source gate route",
            "Prove exact develop certification reuse",
            "Verify full batch static authority",
        ),
    )
    _job_success(
        jobs,
        "source-gates",
        run_id=run_id,
        head=candidate,
        steps=("Require source gate success",),
    )
    for name in expected - {"source-static", "source-gates"}:
        _require(
            jobs[name].get("status") == "completed"
            and jobs[name].get("conclusion") == "skipped"
            and jobs[name].get("steps") == []
        )
    report, source_range, artifact = _source_static_report(
        lookup,
        prefix=prefix,
        repository_id=repository_id,
        run=run,
        branch="develop",
        repo_root=repo_root,
        runner=runner,
        expected_mode="FULL",
        allow_develop_full_route=True,
    )
    reuse = _integration_reuse_document(lookup, prefix=prefix, artifact=artifact)
    _require(
        reuse.get("reuse") is True
        and reuse.get("reason") == "exact_feature_certification"
        and reuse.get("reuse_kind") == "mapped_certification"
        and reuse.get("repository") == repository
        and reuse.get("repository_id") == repository_id
        and reuse.get("head") == candidate
        and reuse.get("tree") == candidate_tree
        and reuse.get("run_id") == feature_run_id
        and reuse.get("run_attempt") == 1
        and reuse.get("branch")
        == runner.ARCH149_MONTHLY_DEFENSIVE_ROTATION_CONFIRMATION_BRANCH
        and reuse.get("checkpoint")
        == runner.ARCH149_MONTHLY_DEFENSIVE_ROTATION_CONFIRMATION_NAME
        and reuse.get("profile") == "full"
    )
    return {
        "run_id": run_id,
        "run_attempt": 1,
        "artifact": artifact,
        "source_range": source_range,
        "source_report": report,
        "reuse_evidence": reuse,
    }


def _pm_sync_context(repo_root: Path, mode: str, runner: Any) -> dict[str, Any] | None:
    specs = runner._checkpoint_specs()
    checkpoint = runner.ARCH152_PM_PAR2_NAME
    spec = specs.get(checkpoint)
    if spec is None:
        return None
    branch = spec.remote_branch
    repository = runner.SOURCE_REPOSITORY
    env = runner.os.environ
    if not (
        type(branch) is str
        and branch
        and mode == "FULL"
        and env.get("GITHUB_EVENT_NAME") == "push"
        and env.get("GITHUB_REF") == f"refs/heads/{branch}"
        and env.get("GITHUB_REF_NAME") == branch
        and env.get("GITHUB_REPOSITORY") == repository
        and env.get("GITHUB_SERVER_URL") == "https://github.com"
        and env.get("GITHUB_WORKFLOW") == "Checkpoint Source Gates"
        and env.get("GITHUB_WORKFLOW_REF")
        == f"{repository}/{WORKFLOW_PATH}@refs/heads/{branch}"
        and env.get("GITHUB_RUN_ATTEMPT") == "1"
    ):
        return None
    try:
        before = runner._git_state(repo_root)
        if (
            before["porcelain"]
            or before["branch"] != branch
            or before["head"] != env.get("GITHUB_SHA")
            or runner._git_output(repo_root, "remote", "get-url", "origin")
            not in runner.SOURCE_ORIGIN_URLS
            or runner._git_output(repo_root, "rev-parse", "--is-shallow-repository")
            != "false"
        ):
            return None
        event = json.loads(Path(env["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
        if type(event) is not dict:
            return None
        base = event.get("before")
        if (
            type(base) is not str
            or not re.fullmatch(r"[0-9a-f]{40}", base)
            or base == "0" * 40
            or event.get("ref") != f"refs/heads/{branch}"
            or event.get("after") != before["head"]
            or event.get("created") is not False
            or event.get("forced") is not False
            or event.get("deleted") is not False
        ):
            return None
        event_range = runner.hosted_push_range(
            repo_root,
            event=event,
            event_name="push",
            github_ref=env["GITHUB_REF"],
            github_ref_name=branch,
            github_sha=env["GITHUB_SHA"],
            allowed_origins=runner.SOURCE_ORIGIN_URLS,
        )
        commits = runner._git_output(
            repo_root, "rev-list", "--reverse", f"{base}..{before['head']}"
        ).splitlines()
        payload = event.get("commits")
        payload_ids = (
            [item.get("id") for item in payload]
            if type(payload) is list and all(type(item) is dict for item in payload)
            else []
        )
        raw_checkpoint = runner.resolve_ci_checkpoint(
            specs,
            branch,
            "push",
            changed_paths=event_range.changed_paths,
            publication_range=event_range,
            repo_root=repo_root,
        )
        if not (
            event_range.base == base
            and event_range.head == before["head"]
            and event_range.tree == before["tree"]
            and event_range.branch == branch
            and 0 < len(payload_ids) < 2048
            and all(
                type(item) is str and re.fullmatch(r"[0-9a-f]{40}", item)
                for item in payload_ids
            )
            and len(payload_ids) == len(set(payload_ids)) == len(commits)
            and set(payload_ids) == set(commits)
            and runner.classify_changed_paths(event_range.changed_paths) == "FULL"
            and raw_checkpoint is None
            and runner.resolve_ci_certification_profile(checkpoint) == "full"
        ):
            return None
        if runner._git_state(repo_root) != before:
            return None
        return {
            "repository": repository,
            "repository_id": int(env["GITHUB_REPOSITORY_ID"]),
            "branch": branch,
            "checkpoint": checkpoint,
            "before": before,
            "event": event,
            "range": event_range,
            "current_run_id": int(env["GITHUB_RUN_ID"]),
            "workflow_path": WORKFLOW_PATH,
            "raw_checkpoint": raw_checkpoint,
        }
    except (OSError, RuntimeError, ValueError, KeyError, TypeError):
        return None


def _prove_pm_feature_synchronization(
    repo_root: Path, mode: str, runner: Any
) -> dict[str, Any] | None:
    context = _pm_sync_context(repo_root, mode, runner)
    if context is None:
        return None
    try:
        repository = context["repository"]
        branch = context["branch"]
        checkpoint = context["checkpoint"]
        current_run_id = context["current_run_id"]
        prefix = f"repos/{repository}"
        lookup = runner._github_ci_source_static_lookup
        repository_detail = lookup(prefix)
        _require(
            type(repository_detail) is dict
            and repository_detail.get("full_name") == repository
            and type(repository_detail.get("id")) is int
            and repository_detail["id"] > 0
        )
        repository_id = repository_detail["id"]
        _require(repository_id == context["repository_id"])
        workflow = lookup(f"{prefix}/actions/workflows/checkpoint-source-gates.yml")
        _require(
            type(workflow) is dict
            and type(workflow.get("id")) is int
            and workflow["id"] > 0
            and workflow.get("name") == "Checkpoint Source Gates"
            and workflow.get("path") == WORKFLOW_PATH
            and workflow.get("state") == "active"
        )
        specs = runner._checkpoint_specs()
        source_checkpoint = runner.ARCH149_MONTHLY_DEFENSIVE_ROTATION_CONFIRMATION_NAME
        source_spec = specs.get(source_checkpoint)
        source_branch = runner.ARCH149_MONTHLY_DEFENSIVE_ROTATION_CONFIRMATION_BRANCH
        _require(
            source_spec is not None
            and source_branch != "develop"
            and source_spec.remote_branch == source_branch
            and runner.resolve_ci_checkpoint(specs, source_branch, "push")
            == source_checkpoint
            and runner.resolve_ci_certification_profile(source_checkpoint) == "full"
        )

        def live_ref(ref_branch: str) -> dict[str, Any]:
            value = lookup(f"{prefix}/git/ref/heads/{quote(ref_branch, safe='')}")
            _require(
                type(value) is dict
                and value.get("ref") == f"refs/heads/{ref_branch}"
                and type(value.get("object")) is dict
                and value["object"].get("type") == "commit"
                and value["object"].get("sha") == context["before"]["head"]
            )
            return value

        refs_before = {
            "develop": live_ref("develop"),
            "pm": live_ref(branch),
            "a149": live_ref(source_branch),
        }
        for ref_branch in ("develop", branch, source_branch):
            ref = f"refs/remotes/origin/{ref_branch}"
            _require(
                runner._git_output(repo_root, "rev-parse", "--verify", ref)
                == context["before"]["head"]
            )

        source_runs = _page(
            lookup(
                f"{prefix}/actions/workflows/{workflow['id']}/runs"
                f"?branch={quote(source_branch, safe='')}&event=push&per_page=100"
            ),
            "workflow_runs",
        )
        ancestors = set(
            runner._git_output(
                repo_root,
                "rev-list",
                "--first-parent",
                context["before"]["head"],
            ).splitlines()
        )
        by_head: dict[str, list[dict[str, Any]]] = {}
        for run in source_runs:
            head = run.get("head_sha")
            if (
                run.get("head_branch") == source_branch
                and type(head) is str
                and head in ancestors
                and head != context["before"]["head"]
            ):
                by_head.setdefault(head, []).append(run)
        candidates: list[dict[str, Any]] = []
        for head, runs in by_head.items():
            if len(runs) != 1:
                continue
            run = runs[0]
            try:
                candidate_tree = runner._git_output(
                    repo_root, "rev-parse", "--verify", f"{head}^{{tree}}"
                ).lower()
                _require(re.fullmatch(r"[0-9a-f]{40}", candidate_tree))
                proof = _prove_feature_full(
                    lookup,
                    prefix=prefix,
                    workflow=workflow,
                    repository=repository,
                    repository_id=repository_id,
                    specs=specs,
                    head=head,
                    tree=candidate_tree,
                    branch=source_branch,
                    run=run,
                    current_run_id=current_run_id,
                    runner=runner,
                    repo_root=repo_root,
                )
                if proof is None:
                    continue
                proof["tree"] = candidate_tree
                report, source_range, artifact = _source_static_report(
                    lookup,
                    prefix=prefix,
                    repository_id=repository_id,
                    run=run,
                    branch=source_branch,
                    repo_root=repo_root,
                    runner=runner,
                    expected_mode="FULL",
                    expected_checkpoint=source_checkpoint,
                )
                suffix, digest = _strict_docs_suffix(
                    repo_root, runner, candidate=head, head=context["before"]["head"]
                )
                develop_acceptance = _prove_develop_source_acceptance(
                    lookup,
                    prefix=prefix,
                    workflow=workflow,
                    repository=repository,
                    repository_id=repository_id,
                    candidate=head,
                    candidate_tree=candidate_tree,
                    feature_run_id=proof["run_id"],
                    current_run_id=current_run_id,
                    repo_root=repo_root,
                    runner=runner,
                )
                gates = _prove_docs_suffix_gates(
                    lookup,
                    prefix=prefix,
                    workflow=workflow,
                    repository=repository,
                    repository_id=repository_id,
                    source_branch=source_branch,
                    suffix=suffix,
                    current_run_id=current_run_id,
                    runner=runner,
                    repo_root=repo_root,
                )
            except (
                OSError,
                RuntimeError,
                ValueError,
                KeyError,
                TypeError,
                zipfile.BadZipFile,
            ):
                continue
            candidates.append(
                {
                    "head": head,
                    "tree": proof["tree"],
                    "proof": proof,
                    "source_range": source_range,
                    "source_report": report,
                    "artifact": artifact,
                    "develop_acceptance": develop_acceptance,
                    "suffix": suffix,
                    "suffix_digest": digest,
                    "docs_gates": gates,
                }
            )
        _require(len(candidates) == 1)
        accepted = candidates[0]
        refs_after = {
            "develop": live_ref("develop"),
            "pm": live_ref(branch),
            "a149": live_ref(source_branch),
        }
        _require(
            refs_after == refs_before
            and all(
                runner._git_output(
                    repo_root,
                    "rev-parse",
                    "--verify",
                    f"refs/remotes/origin/{ref_branch}",
                )
                == context["before"]["head"]
                for ref_branch in ("develop", branch, source_branch)
            )
            and runner._git_state(repo_root) == context["before"]
        )
        run_ids = {
            accepted["proof"]["run_id"],
            accepted["develop_acceptance"]["run_id"],
            *(gate["run_id"] for gate in accepted["docs_gates"]),
        }
        _require(
            len(run_ids) == 2 + len(accepted["docs_gates"])
            and current_run_id not in run_ids
        )
        return {
            "reuse": True,
            "reason": PM_SYNC_EVIDENCE_CLASS,
            "reuse_kind": PM_SYNC_EVIDENCE_CLASS,
            "reuse_evidence_class": PM_SYNC_EVIDENCE_CLASS,
            "repository": repository,
            "repository_id": repository_id,
            "current_run_id": current_run_id,
            "head": context["before"]["head"],
            "tree": context["before"]["tree"],
            "branch": branch,
            "route": "ACTIVE",
            "checkpoint": checkpoint,
            "profile": "full",
            "push_range": context["range"].to_record(),
            "raw_checkpoint": context["raw_checkpoint"],
            "accepted_source_head": accepted["head"],
            "accepted_source_tree": accepted["tree"],
            "accepted_feature_branch": source_branch,
            "accepted_checkpoint": source_checkpoint,
            "accepted_feature_run_id": accepted["proof"]["run_id"],
            "accepted_feature_run_attempt": accepted["proof"]["run_attempt"],
            "accepted_source_static_artifact": accepted["artifact"],
            "accepted_source_static_range": accepted["source_range"],
            "develop_source_acceptance": accepted["develop_acceptance"],
            "docs_only_descendants": accepted["suffix"],
            "docs_only_path_digest": accepted["suffix_digest"],
            "docs_only_gate_runs": accepted["docs_gates"],
            "live_refs": {
                name: {
                    "branch": ref["ref"].removeprefix("refs/heads/"),
                    "head": ref["object"]["sha"],
                }
                for name, ref in refs_after.items()
            },
            "live_refs_stable": True,
        }
    except Exception:
        return None


def _develop_context(repo_root: Path, mode: str, runner: Any) -> dict[str, Any] | None:
    repository = runner.SOURCE_REPOSITORY
    if not (
        mode == "FULL"
        and runner.os.environ.get("GITHUB_EVENT_NAME") == "push"
        and runner.os.environ.get("GITHUB_REF") == "refs/heads/develop"
        and runner.os.environ.get("GITHUB_REF_NAME") == "develop"
        and runner.os.environ.get("GITHUB_REPOSITORY") == repository
        and runner.os.environ.get("GITHUB_SERVER_URL") == "https://github.com"
        and runner.os.environ.get("GITHUB_WORKFLOW") == "Checkpoint Source Gates"
        and runner.os.environ.get("GITHUB_WORKFLOW_REF")
        == (
            f"{repository}/.github/workflows/"
            "checkpoint-source-gates.yml@refs/heads/develop"
        )
    ):
        return None
    before_state = runner._git_state(repo_root)
    head = before_state["head"]
    if not (
        not before_state["porcelain"]
        and before_state["branch"] == "develop"
        and head == runner.os.environ.get("GITHUB_SHA")
        and runner._git_output(repo_root, "remote", "get-url", "origin")
        in {f"https://github.com/{repository}", f"https://github.com/{repository}.git"}
    ):
        return None
    event = json.loads(
        Path(runner.os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8")
    )
    base = event.get("before")
    _require(
        type(event) is dict
        and event.get("ref") == "refs/heads/develop"
        and event.get("after") == head
        and event.get("forced") is False
        and event.get("deleted") is False
        and type(base) is str
        and re.fullmatch(r"[0-9a-f]{40}", base)
        and base != "0" * 40
    )
    runner._git_output(repo_root, "merge-base", "--is-ancestor", base, str(head))
    return {
        "repository": repository,
        "before": before_state,
        "base": base,
        "head": str(head),
        "tree": str(before_state["tree"]),
        "current_run_id": int(runner.os.environ["GITHUB_RUN_ID"]),
        "repository_id": int(runner.os.environ["GITHUB_REPOSITORY_ID"]),
    }


def resolve_develop_ci_reuse(
    repo_root: Path,
    mode: str,
    *,
    exact_resolver: Callable[[Path, str], dict[str, object]],
) -> dict[str, object]:
    """Preserve exact reuse, then prove one bounded docs-only descendant."""
    fallback = {"reuse": False, "reason": "provenance_not_proven"}
    try:
        exact = exact_resolver(repo_root, mode)
        if exact.get("reuse"):
            exact.setdefault(
                "reuse_evidence_class",
                str(exact.get("reason", "exact_feature_certification")),
            )
            return exact
        from scripts import checkpoint_runner as runner

        synchronization = _prove_pm_feature_synchronization(repo_root, mode, runner)
        if synchronization is not None:
            return synchronization
        context = _develop_context(repo_root, mode, runner)
        if context is None:
            return exact
        prefix = f"repos/{context['repository']}"
        lookup = runner._github_ci_source_static_lookup
        repository = context["repository"]
        repository_id = context["repository_id"]
        workflow = lookup(f"{prefix}/actions/workflows/checkpoint-source-gates.yml")
        _require(type(workflow) is dict)
        _require(
            type(workflow.get("id")) is int
            and workflow.get("id") > 0
            and workflow.get("name") == "Checkpoint Source Gates"
            and workflow.get("path") == WORKFLOW_PATH
            and workflow.get("state") == "active"
        )
        specs = runner._checkpoint_specs()
        ancestors = runner._git_output(
            repo_root,
            "rev-list",
            "--ancestry-path",
            "--reverse",
            f"{context['base']}..{context['head']}",
        ).splitlines()
        candidates: list[dict[str, Any]] = []
        for candidate in ancestors:
            _require(re.fullmatch(r"[0-9a-f]{40}", candidate))
            if candidate == context["head"]:
                continue
            commit = lookup(f"{prefix}/git/commits/{candidate}")
            _require(type(commit) is dict)
            _require(commit.get("sha") == candidate)
            tree = commit.get("tree", {}).get("sha")
            _require(type(tree) is str and re.fullmatch(r"[0-9a-f]{40}", tree))
            runs = _page(
                lookup(
                    f"{prefix}/actions/workflows/{workflow['id']}/runs"
                    f"?head_sha={candidate}&event=push&per_page=100"
                ),
                "workflow_runs",
            )
            for run in runs:
                branch = run.get("head_branch")
                if type(branch) is not str or not branch.startswith(FEATURE_PREFIXES):
                    continue
                if run.get("head_sha") != candidate:
                    continue
                certified = _prove_feature_full(
                    lookup,
                    prefix=prefix,
                    workflow=workflow,
                    repository=repository,
                    repository_id=repository_id,
                    specs=specs,
                    head=candidate,
                    tree=tree,
                    branch=branch,
                    run=run,
                    current_run_id=context["current_run_id"],
                    runner=runner,
                )
                if certified is not None:
                    certified["tree"] = tree
                    certified["run"] = run
                    candidates.append(certified)
        if len(candidates) != 1:
            return fallback
        certified = candidates[0]
        runner._git_output(
            repo_root,
            "merge-base",
            "--is-ancestor",
            certified["head"],
            context["head"],
        )
        suffix, suffix_digest = _docs_suffix(
            repo_root, runner, candidate=certified["head"], head=context["head"]
        )
        docs_gate = _prove_docs_gate(
            lookup,
            prefix=prefix,
            workflow=workflow,
            repository=repository,
            repository_id=repository_id,
            head=context["head"],
            branch=certified["branch"],
            current_run_id=context["current_run_id"],
        )
        if docs_gate is None:
            return fallback
        if runner._git_state(repo_root) != context["before"]:
            return {"reuse": False, "reason": "integration_source_changed"}
        result = {
            "reuse": True,
            "reason": REASON,
            "reuse_kind": REASON,
            "reuse_evidence_class": "develop_docs_successor",
            "repository": repository,
            "repository_id": repository_id,
            "current_develop_head": context["head"],
            "current_develop_tree": context["tree"],
            "head": context["head"],
            "tree": context["tree"],
            "develop_event_base": context["base"],
            "certified_source_head": certified["head"],
            "certified_source_tree": certified["tree"],
            "certified_feature_branch": certified["branch"],
            "certified_feature_run_id": certified["run_id"],
            "certified_feature_run_attempt": certified["run_attempt"],
            "checkpoint": certified["checkpoint"],
            "profile": certified["profile"],
            "docs_only_descendants": suffix,
            "docs_only_path_digest": suffix_digest,
            "current_docs_gate_run_id": docs_gate["run_id"],
            "current_docs_gate_run_attempt": docs_gate["run_attempt"],
            "current_docs_gate_branch": docs_gate["branch"],
        }
        if certified.get("publication_route") is not None:
            result["certified_publication_route"] = certified["publication_route"]
        return result
    except Exception:
        return fallback
