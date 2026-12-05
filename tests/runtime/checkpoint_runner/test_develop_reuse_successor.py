import hashlib
import io
import json
import zipfile
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace

import pytest
from scripts.distributed_full import (
    FULL_JOB_NAMES,
    HISTORICAL_FULL_JOB_NAMES,
    SKIPPED_FULL_JOB,
)

from scripts import checkpoint_runner as runner
from scripts import develop_reuse_successor as successor

REPOSITORY = "callmedraken/ai-trading-bot"
BASE = "bae1dcd1837e4ffb3a6e6dfc599597869f1f72c4"
CERTIFIED = "235118f70b7c7039055e9fea45ccf27df46671a0"
CERTIFIED_TREE = "972004101036afe52642ed93c38fed21ea479956"
CURRENT = "068bd28036bfe3ab1252f484ad967eb0f9fca8f0"
CURRENT_TREE = "7bf0e3a9c1fd97db981f539510b716d2f212d7c1"
FEATURE = "feature/robinhood-live-prototype-current"
WORKFLOW_ID = 101
FEATURE_RUN = 42358983502
DOCS_RUN = 42359762236
CURRENT_RUN = 42359807677
SECOND_CERTIFIED = "01b837b6646d443a4bab118d47133be29c2aa5a8"
SECOND_TREE = "321a25e2279cb5b22e1d7634fe0f76990df12644"
SECOND_FEATURE_RUN = 42358983501


def test_pm_operational_c1_metadata_reader_uses_remaining_timeout(monkeypatch):
    calls = []

    def run(command, **kwargs):
        calls.append((command, kwargs))
        return SimpleNamespace(stdout='{"total_count": 0}')

    monkeypatch.setattr(runner.subprocess, "run", run)

    result = runner._pm_operational_c1_github_ci_metadata(
        f"repos/{REPOSITORY}/actions/runs?per_page=100", timeout_seconds=2.5
    )

    assert result == {"total_count": 0}
    assert calls == [
        (
            (
                "gh",
                "api",
                "--hostname",
                "github.com",
                f"repos/{REPOSITORY}/actions/runs?per_page=100",
            ),
            {
                "capture_output": True,
                "text": True,
                "timeout": 2.5,
                "check": True,
            },
        )
    ]


def _step(name: str, conclusion: str = "success") -> dict:
    return {"name": name, "status": "completed", "conclusion": conclusion}


def _job(
    name: str,
    *,
    head: str,
    run_id: int,
    steps: list[dict] | None = None,
    conclusion: str = "success",
) -> dict:
    return {
        "name": name,
        "id": run_id,
        "run_id": run_id,
        "run_attempt": 1,
        "head_sha": head,
        "status": "completed",
        "conclusion": conclusion,
        "steps": [] if steps is None else steps,
    }


def _run(run_id: int, head: str, branch: str, *, conclusion: str = "success") -> dict:
    repo = {"full_name": REPOSITORY, "id": 7}
    return {
        "id": run_id,
        "run_attempt": 1,
        "repository": repo,
        "head_repository": repo,
        "name": "Checkpoint Source Gates",
        "workflow_id": WORKFLOW_ID,
        "path": ".github/workflows/checkpoint-source-gates.yml",
        "head_sha": head,
        "head_branch": branch,
        "event": "push",
        "status": "completed",
        "conclusion": conclusion,
    }


def _feature_jobs(
    *, head: str = CERTIFIED, job_names: tuple[str, ...] = HISTORICAL_FULL_JOB_NAMES
) -> list[dict]:
    jobs = [
        _job(
            "source-static",
            head=head,
            run_id=FEATURE_RUN,
            steps=[
                _step("Resolve source gate route"),
                _step("Verify active checkpoint static authority"),
            ],
        ),
        _job(
            "active-tests",
            head=head,
            run_id=FEATURE_RUN,
            steps=[_step("Verify active checkpoint tests")],
        ),
        _job(
            runner.REVIEWED_SKIPPED_CERTIFICATION_JOB,
            head=head,
            run_id=FEATURE_RUN,
            steps=[],
            conclusion="skipped",
        ),
    ]
    jobs.extend(
        _job(
            name,
            head=head,
            run_id=FEATURE_RUN,
            steps=[
                _step("Run canonical certification profile"),
                _step("Enforce canonical certification hygiene budget"),
            ],
        )
        for name in job_names
    )
    jobs.extend(
        [
            _job(
                "full-tests",
                head=head,
                run_id=FEATURE_RUN,
                steps=[],
                conclusion="skipped",
            ),
            _job(
                "source-gates",
                head=head,
                run_id=FEATURE_RUN,
                steps=[_step("Require source gate success")],
            ),
        ]
    )
    for index, job in enumerate(jobs, start=1):
        job["id"] = FEATURE_RUN * 100 + index
    return jobs


def _mutate_feature_jobs(
    jobs: list[dict],
    mutation: str,
    *,
    job_names: tuple[str, ...] = HISTORICAL_FULL_JOB_NAMES,
) -> list[dict]:
    mutated = deepcopy(jobs)
    first_lane = job_names[0]
    if mutation == "missing_lane":
        mutated = [job for job in mutated if job["name"] != first_lane]
    elif mutation == "failed_lane":
        job = next(job for job in mutated if job["name"] == first_lane)
        job["conclusion"] = "failure"
    elif mutation == "missing_execution":
        job = next(job for job in mutated if job["name"] == first_lane)
        job["steps"] = [
            step
            for step in job["steps"]
            if step["name"] != "Run canonical certification profile"
        ]
    elif mutation == "missing_hygiene":
        job = next(job for job in mutated if job["name"] == first_lane)
        job["steps"] = [
            step
            for step in job["steps"]
            if step["name"] != "Enforce canonical certification hygiene budget"
        ]
    elif mutation == "certification_executes":
        job = next(
            job
            for job in mutated
            if job["name"] == runner.REVIEWED_SKIPPED_CERTIFICATION_JOB
        )
        job["conclusion"] = "success"
        job["steps"] = [_step("Run canonical certification profile")]
    elif mutation == "full_tests_executes":
        job = next(job for job in mutated if job["name"] == "full-tests")
        job["conclusion"] = "success"
        job["steps"] = [_step("Run full test suite")]
    elif mutation == "extra_certification":
        mutated.append(
            _job(
                f"certification-full (broad-{len(job_names) + 1})",
                head=jobs[0]["head_sha"],
                run_id=FEATURE_RUN,
                steps=[
                    _step("Run canonical certification profile"),
                    _step("Enforce canonical certification hygiene budget"),
                ],
            )
        )
    elif mutation == "duplicate_job":
        mutated.append(deepcopy(mutated[0]))
    elif mutation == "duplicate_lane":
        lane = next(job for job in mutated if job["name"] == first_lane)
        mutated.append(deepcopy(lane))
    elif mutation == "wrong_job_identity":
        next(job for job in mutated if job["name"] == first_lane)["head_sha"] = "f" * 40
    elif mutation == "duplicate_lane_job_id":
        lane_jobs = [
            job for job in mutated if job["name"].startswith("certification-full")
        ]
        lane_jobs[-1]["id"] = lane_jobs[0]["id"]
    else:
        raise AssertionError(mutation)
    return mutated


def _docs_jobs() -> list[dict]:
    jobs = [
        _job(
            "source-static",
            head=CURRENT,
            run_id=DOCS_RUN,
            steps=[_step("Classify changed paths")],
        ),
        _job(
            "source-gates",
            head=CURRENT,
            run_id=DOCS_RUN,
            steps=[_step("Require source gate success")],
        ),
        _job(
            "active-tests",
            head=CURRENT,
            run_id=DOCS_RUN,
            steps=[],
            conclusion="skipped",
        ),
        _job(
            "full-tests", head=CURRENT, run_id=DOCS_RUN, steps=[], conclusion="skipped"
        ),
        _job(
            runner.REVIEWED_SKIPPED_CERTIFICATION_JOB,
            head=CURRENT,
            run_id=DOCS_RUN,
            steps=[],
            conclusion="skipped",
        ),
        _job(
            SKIPPED_FULL_JOB,
            head=CURRENT,
            run_id=DOCS_RUN,
            steps=[],
            conclusion="skipped",
        ),
    ]
    return jobs


def _context(
    tmp_path: Path,
    monkeypatch,
    *,
    changed_paths=None,
    run_mutation=None,
    job_mutation=None,
    topology="historical",
    source_mutation=None,
):
    if topology == "historical":
        certified_head = CERTIFIED
        certified_tree = CERTIFIED_TREE
        job_names = HISTORICAL_FULL_JOB_NAMES
        source_runner = None
        source_workflow = None
    elif topology == "current":
        certified_head = "e" * 40
        certified_tree = "f" * 40
        job_names = FULL_JOB_NAMES
        source_runner = (
            "FULL_TOPOLOGY_VERSION = 'distributed-full-v2'\n"
            "FULL_LANE_COUNT = 9\n"
            "FULL_LANE_NAMES = tuple(\n"
            "    f'broad-{index}' for index in range(1, FULL_LANE_COUNT + 1)\n"
            ")\n"
        )
        source_workflow = (
            Path(runner.__file__).resolve().parents[1]
            / ".github/workflows/checkpoint-source-gates.yml"
        ).read_text(encoding="utf-8")
        if source_mutation == "wrong_version":
            source_runner = source_runner.replace(
                "distributed-full-v2", "distributed-full-v3"
            )
        elif source_mutation == "wrong_count":
            source_runner = source_runner.replace(
                "FULL_LANE_COUNT = 9", "FULL_LANE_COUNT = 7"
            )
        elif source_mutation == "wrong_names":
            source_runner = source_runner.replace("FULL_LANE_COUNT + 1", "8")
        elif source_mutation == "wrong_matrix":
            source_workflow = source_workflow.replace(
                "lane: [1, 2, 3, 4, 5, 6, 7, 8, 9]",
                "lane: [1, 2, 3, 4, 5, 6, 7]",
            )
        elif source_mutation not in (None, "wrong_tree"):
            raise AssertionError(source_mutation)
        if source_mutation == "wrong_tree":
            certified_tree = "0" * 40
    else:
        raise AssertionError(topology)
    event_path = tmp_path / "event.json"
    event_path.write_text(
        json.dumps(
            {
                "before": BASE,
                "after": CURRENT,
                "ref": "refs/heads/develop",
                "forced": False,
                "deleted": False,
            }
        ),
        encoding="utf-8",
    )
    for name, value in {
        "GITHUB_EVENT_NAME": "push",
        "GITHUB_REF": "refs/heads/develop",
        "GITHUB_REF_NAME": "develop",
        "GITHUB_REPOSITORY": REPOSITORY,
        "GITHUB_SERVER_URL": "https://github.com",
        "GITHUB_WORKFLOW": "Checkpoint Source Gates",
        "GITHUB_WORKFLOW_REF": (
            f"{REPOSITORY}/.github/workflows/"
            "checkpoint-source-gates.yml@refs/heads/develop"
        ),
        "GITHUB_SHA": CURRENT,
        "GITHUB_RUN_ID": str(CURRENT_RUN),
        "GITHUB_REPOSITORY_ID": "7",
        "GITHUB_EVENT_PATH": str(event_path),
    }.items():
        monkeypatch.setenv(name, value)
    if run_mutation is None:
        states = iter(
            [
                {
                    "head": CURRENT,
                    "tree": CURRENT_TREE,
                    "branch": "develop",
                    "porcelain": "",
                },
                {
                    "head": CURRENT,
                    "tree": CURRENT_TREE,
                    "branch": "develop",
                    "porcelain": "",
                },
            ]
        )
    else:
        states = iter(
            [
                {
                    "head": CURRENT,
                    "tree": CURRENT_TREE,
                    "branch": "develop",
                    "porcelain": "",
                },
                {
                    "head": "f" * 40,
                    "tree": CURRENT_TREE,
                    "branch": "develop",
                    "porcelain": "",
                },
            ]
        )
    monkeypatch.setattr(runner, "_git_state", lambda _root: next(states))

    original_git = runner._git_output

    def git(_root, *args):
        if args[:3] == ("remote", "get-url", "origin"):
            return f"https://github.com/{REPOSITORY}.git"
        if args[:2] == ("merge-base", "--is-ancestor"):
            return ""
        if args[:3] == ("rev-list", "--ancestry-path", "--reverse"):
            return f"{certified_head}\n{CURRENT}"
        if args[:3] == ("rev-list", "--parents", "-n"):
            commit = args[4]
            return f"{commit} {BASE if commit == certified_head else certified_head}"
        if args[:2] == ("diff", "--name-only"):
            return (
                "docs/PROJECT_STATUS.md"
                if changed_paths is None
                else "\n".join(changed_paths)
            )
        if topology == "current" and args == (
            "show",
            "-s",
            "--format=%T",
            certified_head,
        ):
            return "f" * 40
        if topology == "current" and args == (
            "show",
            f"{certified_head}:scripts/run_test_certification.py",
        ):
            return source_runner
        if topology == "current" and args == (
            "show",
            f"{certified_head}:.github/workflows/checkpoint-source-gates.yml",
        ):
            return source_workflow
        return original_git(_root, *args)

    monkeypatch.setattr(runner, "_git_output", git)
    workflow = {
        "id": WORKFLOW_ID,
        "name": "Checkpoint Source Gates",
        "path": ".github/workflows/checkpoint-source-gates.yml",
        "state": "active",
    }
    feature_run = _run(FEATURE_RUN, certified_head, FEATURE, conclusion="success")
    docs_run = _run(DOCS_RUN, CURRENT, FEATURE, conclusion="success")
    if run_mutation == "attempt2":
        feature_run["run_attempt"] = 2
    if run_mutation == "failed":
        feature_run["conclusion"] = "failure"
    if run_mutation == "docs_failed":
        docs_run["conclusion"] = "failure"
    feature_jobs = _feature_jobs(head=certified_head, job_names=job_names)
    if topology == "current":
        feature_jobs.append(
            _job(
                "active-coverage-from-full",
                head=certified_head,
                run_id=FEATURE_RUN,
                steps=[],
                conclusion="skipped",
            )
        )
    if job_mutation is not None:
        feature_jobs = _mutate_feature_jobs(
            feature_jobs, job_mutation, job_names=job_names
        )
    responses = {
        f"repos/{REPOSITORY}": {"full_name": REPOSITORY, "id": 7},
        f"repos/{REPOSITORY}/actions/workflows/checkpoint-source-gates.yml": workflow,
        f"repos/{REPOSITORY}/git/commits/{certified_head}": {
            "sha": certified_head,
            "tree": {"sha": certified_tree},
        },
        (
            f"repos/{REPOSITORY}/actions/workflows/{WORKFLOW_ID}/runs?"
            f"head_sha={certified_head}&event=push&per_page=100"
        ): {
            "total_count": 1,
            "workflow_runs": [feature_run],
        },
        f"repos/{REPOSITORY}/actions/runs/{FEATURE_RUN}": feature_run,
        (
            f"repos/{REPOSITORY}/actions/runs/{FEATURE_RUN}/attempts/1/"
            "jobs?per_page=100"
        ): {
            "total_count": len(feature_jobs),
            "jobs": feature_jobs,
        },
        (
            f"repos/{REPOSITORY}/actions/workflows/{WORKFLOW_ID}/runs?"
            f"head_sha={CURRENT}&event=push&per_page=100"
        ): {
            "total_count": 1,
            "workflow_runs": [docs_run],
        },
        f"repos/{REPOSITORY}/actions/runs/{DOCS_RUN}": docs_run,
        f"repos/{REPOSITORY}/actions/runs/{DOCS_RUN}/attempts/1/jobs?per_page=100": {
            "total_count": len(_docs_jobs()),
            "jobs": _docs_jobs(),
        },
    }

    def metadata_lookup(endpoint, *, timeout_seconds=30.0):
        del timeout_seconds
        return responses[endpoint]

    def source_static_lookup(endpoint):
        return runner._github_ci_metadata(endpoint)

    monkeypatch.setattr(runner, "_github_ci_metadata", metadata_lookup)
    monkeypatch.setattr(runner, "_github_ci_source_static_lookup", source_static_lookup)
    return tmp_path


def _resolve(tmp_path, monkeypatch, **kwargs):
    return successor.resolve_develop_ci_reuse(
        tmp_path,
        "FULL",
        exact_resolver=lambda _root, _mode: {
            "reuse": False,
            "reason": "no_unique_certification",
        },
    )


def test_exact_head_reuse_preserves_proof_and_reports_classification(
    tmp_path, monkeypatch
):
    result = successor.resolve_develop_ci_reuse(
        tmp_path,
        "FULL",
        exact_resolver=lambda _root, _mode: {
            "reuse": True,
            "reason": "exact_feature_certification",
            "run_id": 12,
        },
    )
    assert result == {
        "reuse": True,
        "reason": "exact_feature_certification",
        "reuse_evidence_class": "exact_feature_certification",
        "run_id": 12,
    }


@pytest.mark.parametrize(
    "selected_checkpoint",
    [runner.ARCH152_PM1_NAME, runner.ARCH152_PM2D_B1_NAME],
)
def test_b1_feature_full_uses_exact_source_static_route_proof(
    monkeypatch, selected_checkpoint
):
    run = _run(FEATURE_RUN, CERTIFIED, runner.ARCH152_PM2D_B1_BRANCH)
    range_record = {
        "base": BASE,
        "head": CERTIFIED,
        "tree": CERTIFIED_TREE,
        "branch": runner.ARCH152_PM2D_B1_BRANCH,
        "source": "GITHUB_PUSH",
        "changed_paths": ["src/selected-route.py"],
    }
    publication_route = {
        "artifact_id": 7001,
        "range": range_record,
        "checkpoint": selected_checkpoint,
        "profile": "full",
    }
    route_calls = []

    def prove_route(lookup, **kwargs):
        route_calls.append((lookup, kwargs))
        return publication_route

    monkeypatch.setattr(runner, "verify_source_static_publication_route", prove_route)
    job_page = _feature_jobs()

    def lookup(endpoint):
        if endpoint == f"repos/{REPOSITORY}/actions/runs/{FEATURE_RUN}":
            return run
        if endpoint == (
            f"repos/{REPOSITORY}/actions/runs/{FEATURE_RUN}/attempts/1/"
            "jobs?per_page=100"
        ):
            return {"total_count": len(job_page), "jobs": job_page}
        raise AssertionError(endpoint)

    result = successor._prove_feature_full(
        lookup,
        prefix=f"repos/{REPOSITORY}",
        workflow={"id": WORKFLOW_ID, "name": "Checkpoint Source Gates"},
        repository=REPOSITORY,
        repository_id=7,
        specs=runner._checkpoint_specs(),
        head=CERTIFIED,
        tree=CERTIFIED_TREE,
        branch=runner.ARCH152_PM2D_B1_BRANCH,
        run=run,
        current_run_id=CURRENT_RUN,
        runner=runner,
    )

    assert result is not None
    assert result["checkpoint"] == selected_checkpoint
    assert result["publication_route"] == publication_route
    assert route_calls and route_calls[0][1]["run"]["run_attempt"] == 1


def test_b1_feature_full_missing_source_static_route_is_ineligible(monkeypatch):
    run = _run(FEATURE_RUN, CERTIFIED, runner.ARCH152_PM2D_B1_BRANCH)
    monkeypatch.setattr(
        runner,
        "verify_source_static_publication_route",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            ValueError("source-static route unavailable")
        ),
    )

    def lookup(endpoint):
        if endpoint == f"repos/{REPOSITORY}/actions/runs/{FEATURE_RUN}":
            return run
        raise AssertionError(endpoint)

    result = successor._prove_feature_full(
        lookup,
        prefix=f"repos/{REPOSITORY}",
        workflow={"id": WORKFLOW_ID, "name": "Checkpoint Source Gates"},
        repository=REPOSITORY,
        repository_id=7,
        specs=runner._checkpoint_specs(),
        head=CERTIFIED,
        tree=CERTIFIED_TREE,
        branch=runner.ARCH152_PM2D_B1_BRANCH,
        run=run,
        current_run_id=CURRENT_RUN,
        runner=runner,
    )
    assert result is None


def test_run_42358983502_reuses_real_distributed_full_with_docs_only_descendant(
    tmp_path, monkeypatch
):
    """Historical source proves its own seven concrete FULL lane jobs."""
    _context(tmp_path, monkeypatch)
    result = _resolve(tmp_path, monkeypatch)
    assert result["reuse"] is True, result
    assert result["reason"] == successor.REASON
    assert result["reuse_kind"] == successor.REASON
    assert result["certified_source_head"] == CERTIFIED
    assert result["current_develop_head"] == CURRENT
    assert result["certified_feature_run_id"] == FEATURE_RUN
    assert result["current_docs_gate_run_id"] == DOCS_RUN
    assert result["docs_only_descendants"][0]["paths"] == ["docs/PROJECT_STATUS.md"]


@pytest.mark.parametrize(
    "mutation",
    [
        "missing_lane",
        "failed_lane",
        "missing_execution",
        "missing_hygiene",
        "certification_executes",
        "full_tests_executes",
        "extra_certification",
        "duplicate_job",
        "duplicate_lane",
        "wrong_job_identity",
        "duplicate_lane_job_id",
    ],
)
def test_real_distributed_full_topology_rejects_adversarial_mutations(
    tmp_path, monkeypatch, mutation
):
    _context(tmp_path, monkeypatch, job_mutation=mutation)
    assert _resolve(tmp_path, monkeypatch)["reuse"] is False


@pytest.mark.parametrize(
    "paths",
    [
        ["src/example.py"],
        ["tests/example.py"],
        ["scripts/example.py"],
        [".github/workflows/checkpoint-source-gates.yml"],
        ["pyproject.toml"],
        ["registry.json"],
        ["unknown/path.bin"],
    ],
)
def test_non_docs_suffix_blocks_reuse(tmp_path, monkeypatch, paths):
    _context(tmp_path, monkeypatch, changed_paths=paths)
    assert _resolve(tmp_path, monkeypatch)["reuse"] is False


@pytest.mark.parametrize("mutation", ["attempt2", "failed", "docs_failed"])
def test_failed_or_non_original_gate_blocks_reuse(tmp_path, monkeypatch, mutation):
    _context(tmp_path, monkeypatch, run_mutation=mutation)
    assert _resolve(tmp_path, monkeypatch)["reuse"] is False


def test_current_nine_lane_feature_full_is_reused_without_reexecution(
    tmp_path, monkeypatch
):
    from scripts.distributed_full import FULL_LANE_NAMES, FULL_TOPOLOGY_VERSION

    _context(tmp_path, monkeypatch, topology="current")
    checked = []
    original = successor.checked_full_topology_for_source

    def check_source(*args, **kwargs):
        result = original(*args, **kwargs)
        checked.append(result)
        return result

    monkeypatch.setattr(successor, "checked_full_topology_for_source", check_source)
    result = _resolve(tmp_path, monkeypatch)
    assert result["reuse"] is True, (result, checked)
    assert checked == [FULL_LANE_NAMES]
    assert FULL_TOPOLOGY_VERSION == "distributed-full-v2"
    jobs = _feature_jobs(head="e" * 40, job_names=FULL_JOB_NAMES)
    assert {
        job["name"] for job in jobs if job["name"].startswith("certification-full")
    } == set(FULL_JOB_NAMES)
    assert all(
        job["conclusion"] == "success"
        for job in jobs
        if job["name"].startswith("certification-full")
    )
    assert (
        next(job for job in jobs if job["name"] == "full-tests")["conclusion"]
        == "skipped"
    )


@pytest.mark.parametrize(
    "source_mutation",
    ["wrong_version", "wrong_count", "wrong_names", "wrong_matrix", "wrong_tree"],
)
def test_current_nine_lane_reuse_rejects_unproven_source_topology(
    tmp_path, monkeypatch, source_mutation
):
    _context(
        tmp_path,
        monkeypatch,
        topology="current",
        source_mutation=source_mutation,
    )
    assert _resolve(tmp_path, monkeypatch)["reuse"] is False


def test_source_mutation_during_proof_fails_closed(tmp_path, monkeypatch):
    _context(tmp_path, monkeypatch, run_mutation="source_changed")
    result = _resolve(tmp_path, monkeypatch)
    assert result == {"reuse": False, "reason": "integration_source_changed"}


@pytest.mark.parametrize("field", ["forced", "deleted"])
def test_forced_or_deleted_push_blocks_reuse(tmp_path, monkeypatch, field):
    _context(tmp_path, monkeypatch)
    event_path = tmp_path / "event.json"
    event = json.loads(event_path.read_text(encoding="utf-8"))
    event[field] = True
    event_path.write_text(json.dumps(event), encoding="utf-8")
    assert _resolve(tmp_path, monkeypatch)["reuse"] is False


def test_non_fast_forward_push_blocks_reuse(tmp_path, monkeypatch):
    _context(tmp_path, monkeypatch)
    original = runner._git_output

    def non_fast_forward(root, *args):
        if args[:2] == ("merge-base", "--is-ancestor"):
            raise RuntimeError("not an ancestor")
        return original(root, *args)

    monkeypatch.setattr(runner, "_git_output", non_fast_forward)
    assert _resolve(tmp_path, monkeypatch)["reuse"] is False


def test_candidate_outside_current_push_range_blocks_reuse(tmp_path, monkeypatch):
    _context(tmp_path, monkeypatch)
    original = runner._git_output

    def outside_range(root, *args):
        if args[:3] == ("rev-list", "--ancestry-path", "--reverse"):
            return CURRENT
        return original(root, *args)

    monkeypatch.setattr(runner, "_git_output", outside_range)
    assert _resolve(tmp_path, monkeypatch)["reuse"] is False


def test_nonancestor_certified_candidate_blocks_reuse(tmp_path, monkeypatch):
    _context(tmp_path, monkeypatch)
    original = runner._git_output

    def nonancestor(root, *args):
        if args[:2] == ("merge-base", "--is-ancestor") and args[2:] == (
            CERTIFIED,
            CURRENT,
        ):
            raise RuntimeError("certified source is not an ancestor")
        return original(root, *args)

    monkeypatch.setattr(runner, "_git_output", nonancestor)
    assert _resolve(tmp_path, monkeypatch)["reuse"] is False


def test_incomplete_metadata_blocks_reuse(tmp_path, monkeypatch):
    _context(tmp_path, monkeypatch)
    original = runner._github_ci_metadata

    def incomplete(endpoint):
        value = original(endpoint)
        if endpoint.endswith(f"runs?head_sha={CERTIFIED}&event=push&per_page=100"):
            return {**value, "total_count": 2}
        return value

    monkeypatch.setattr(runner, "_github_ci_metadata", incomplete)
    assert _resolve(tmp_path, monkeypatch)["reuse"] is False


def test_ambiguous_multiple_feature_certifications_block_reuse(tmp_path, monkeypatch):
    _context(tmp_path, monkeypatch)
    original = runner._github_ci_metadata

    def ambiguous(endpoint):
        value = original(endpoint)
        if endpoint.endswith(f"runs?head_sha={CERTIFIED}&event=push&per_page=100"):
            return {"total_count": 2, "workflow_runs": value["workflow_runs"] * 2}
        return value

    monkeypatch.setattr(runner, "_github_ci_metadata", ambiguous)
    assert _resolve(tmp_path, monkeypatch)["reuse"] is False


def test_multiple_qualifying_certified_ancestors_block_reuse(tmp_path, monkeypatch):
    _context(tmp_path, monkeypatch)
    original_metadata = runner._github_ci_metadata
    original = runner._git_output
    second_run = _run(SECOND_FEATURE_RUN, SECOND_CERTIFIED, FEATURE)
    second_jobs = deepcopy(_feature_jobs())
    for job in second_jobs:
        job["run_id"] = SECOND_FEATURE_RUN
        job["head_sha"] = SECOND_CERTIFIED

    def metadata(endpoint):
        if endpoint == f"repos/{REPOSITORY}/git/commits/{SECOND_CERTIFIED}":
            return {"sha": SECOND_CERTIFIED, "tree": {"sha": SECOND_TREE}}
        if endpoint.endswith(
            f"runs?head_sha={SECOND_CERTIFIED}&event=push&per_page=100"
        ):
            return {"total_count": 1, "workflow_runs": [second_run]}
        if endpoint == f"repos/{REPOSITORY}/actions/runs/{SECOND_FEATURE_RUN}":
            return second_run
        if endpoint == (
            f"repos/{REPOSITORY}/actions/runs/{SECOND_FEATURE_RUN}/attempts/1/"
            "jobs?per_page=100"
        ):
            return {"total_count": len(second_jobs), "jobs": second_jobs}
        return original_metadata(endpoint)

    monkeypatch.setattr(runner, "_github_ci_metadata", metadata)

    def multiple_candidates(root, *args):
        if args[:3] == ("rev-list", "--ancestry-path", "--reverse"):
            return f"{CERTIFIED}\n{SECOND_CERTIFIED}\n{CURRENT}"
        if args[:3] == ("rev-list", "--parents", "-n"):
            commit = args[4]
            parent = {
                CERTIFIED: BASE,
                SECOND_CERTIFIED: CERTIFIED,
                CURRENT: SECOND_CERTIFIED,
            }[commit]
            return f"{commit} {parent}"
        if args[:2] == ("diff", "--name-only"):
            return "docs/PROJECT_STATUS.md"
        return original(root, *args)

    monkeypatch.setattr(runner, "_git_output", multiple_candidates)
    assert _resolve(tmp_path, monkeypatch)["reuse"] is False


def test_missing_docs_descendant_gate_blocks_reuse(tmp_path, monkeypatch):
    _context(tmp_path, monkeypatch)
    original = runner._github_ci_metadata

    def missing_gate(endpoint):
        if endpoint.endswith(f"runs?head_sha={CURRENT}&event=push&per_page=100"):
            return {"total_count": 0, "workflow_runs": []}
        return original(endpoint)

    monkeypatch.setattr(runner, "_github_ci_metadata", missing_gate)
    assert _resolve(tmp_path, monkeypatch)["reuse"] is False


def test_multiple_docs_only_descendants_are_proven_as_a_bounded_suffix(
    tmp_path, monkeypatch
):
    _context(tmp_path, monkeypatch)
    original_metadata = runner._github_ci_metadata
    original = runner._git_output
    middle = "1" * 40

    metadata_calls = []

    def metadata(endpoint):
        metadata_calls.append(endpoint)
        if endpoint == f"repos/{REPOSITORY}/git/commits/{middle}":
            return {"sha": middle, "tree": {"sha": "2" * 40}}
        if endpoint.endswith(f"runs?head_sha={middle}&event=push&per_page=100"):
            return {"total_count": 0, "workflow_runs": []}
        return original_metadata(endpoint)

    monkeypatch.setattr(runner, "_github_ci_source_static_lookup", metadata)

    def multiple_suffix(root, *args):
        if args[:3] == ("rev-list", "--ancestry-path", "--reverse"):
            return (
                f"{CERTIFIED}\n{CURRENT}"
                if args[3] == f"{BASE}..{CURRENT}"
                else f"{middle}\n{CURRENT}"
            )
        if args[:3] == ("rev-list", "--parents", "-n"):
            commit = args[4]
            parent = BASE if commit == CERTIFIED else CERTIFIED
            if commit == CURRENT:
                parent = middle
            return f"{commit} {parent}"
        if args[:2] == ("diff", "--name-only"):
            return "docs/PROJECT_STATUS.md"
        return original(root, *args)

    monkeypatch.setattr(runner, "_git_output", multiple_suffix)
    result = _resolve(tmp_path, monkeypatch)
    assert result["reuse"] is True
    assert metadata_calls
    assert [item["commit"] for item in result["docs_only_descendants"]] == [
        middle,
        CURRENT,
    ]


def test_workflow_projection_skips_canonical_and_fallback_routes():
    workflow = (
        Path(runner.__file__).resolve().parents[1]
        / ".github/workflows/checkpoint-source-gates.yml"
    )
    text = workflow.read_text(encoding="utf-8")
    assert "needs.source-static.outputs.reuse_certification != 'true'" in text
    assert (
        "needs.source-static.outputs.mode != 'DOCS_ONLY' && "
        "needs.source-static.outputs.certification_profile == 'full'"
    ) in text
    assert "needs.source-static.outputs.certification_profile == 'robinhood'" in text
    assert "needs.source-static.outputs.certification_profile == 'full'" in text
    assert "  active-coverage-from-full:\n" in text
    coverage_job = text.split("  active-coverage-from-full:\n", 1)[1].split(
        "\n  source-gates:\n", 1
    )[0]
    assert "      actions: read" in coverage_job
    assert "GH_TOKEN: ${{ github.token }}" in coverage_job
    assert "verify-active-coverage" in coverage_job
    assert runner._arch147_current_batch_workflow_is_reviewed(text)


def test_active_coverage_workflow_projection_preserves_pre_token_source():
    from scripts.distributed_full import project_active_coverage_workflow_to_predecessor

    workflow = (
        Path(runner.__file__).resolve().parents[1]
        / ".github/workflows/checkpoint-source-gates.yml"
    ).read_text(encoding="utf-8")
    token_bound_projection = project_active_coverage_workflow_to_predecessor(workflow)
    job_marker = "  active-coverage-from-full:\n"
    prefix, remainder = workflow.split(job_marker, 1)
    job, suffix = remainder.split("\n  source-gates:\n", 1)
    historical_workflow = (
        prefix
        + job_marker
        + job.replace("          GH_TOKEN: ${{ github.token }}\n", "", 1)
        + "\n  source-gates:\n"
        + suffix
    )

    assert historical_workflow != workflow
    assert (
        project_active_coverage_workflow_to_predecessor(historical_workflow)
        == token_bound_projection
    )


def _write_fake_full_lanes(
    lanes_dir: Path,
    *,
    head: str,
    tree: str,
    branch: str,
    active_modules: tuple[str, ...],
    extra_modules: tuple[str, ...] = ("tests/extra/test_non_active.py",),
    repository: str = REPOSITORY,
    workflow: str = "Checkpoint Source Gates",
    run_id: int = 101,
    run_attempt: int = 1,
) -> None:
    from scripts.distributed_full import FULL_LANE_NAMES, FULL_TOPOLOGY_VERSION

    lanes_dir.mkdir(parents=True, exist_ok=True)
    buckets: dict[str, list[str]] = {lane: [] for lane in FULL_LANE_NAMES}
    for idx, mod in enumerate(active_modules):
        buckets[FULL_LANE_NAMES[idx % len(FULL_LANE_NAMES)]].append(mod)
    for idx, mod in enumerate(extra_modules):
        buckets[FULL_LANE_NAMES[idx % len(FULL_LANE_NAMES)]].append(mod)
    for idx, lane in enumerate(FULL_LANE_NAMES, start=1):
        if not buckets[lane]:
            buckets[lane].append(f"tests/extra/test_filler_{idx}.py")
        lane_dir = lanes_dir / f"canonical-certification-full-{lane}"
        lane_dir.mkdir(parents=True, exist_ok=True)
        mods = buckets[lane]
        summary = {
            "profile": "full",
            "status": "passed",
            "full_topology_version": FULL_TOPOLOGY_VERSION,
            "executed_lanes": [lane],
            "executed_modules": mods,
            "hygiene_passed": True,
            "wall_seconds": 12.5 + idx,
            "final_source": {"head": head, "tree": tree, "branch": branch},
            "hosted_run": {
                "repository": repository,
                "workflow": workflow,
                "run_id": run_id,
                "run_attempt": run_attempt,
                "head": head,
                "tree": tree,
                "branch": branch,
                "job": "certification-full",
                "lane": lane,
            },
            "children": {lane: {"exit_code": 0}},
        }
        (lane_dir / "results.json").write_text(
            json.dumps(summary, indent=2) + "\n", encoding="utf-8"
        )
        cases = []
        for mod in mods:
            classname = mod[:-3].replace("/", ".")
            cases.append(
                f'  <testcase classname="{classname}" '
                f'name="test_ok_{idx}" time="0.01" />'
            )
        xml = (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            f'<testsuite name="{lane}" tests="{len(cases)}">\n'
            + "\n".join(cases)
            + "\n</testsuite>\n"
        )
        (lane_dir / f"{lane}.xml").write_text(xml, encoding="utf-8")


def _fake_active_coverage_lookup(
    monkeypatch,
    lanes_dir: Path,
    *,
    head: str,
    tree: str,
    branch: str,
    repository: str = REPOSITORY,
    workflow: str = "Checkpoint Source Gates",
    run_id: int = 101,
    run_attempt: int = 1,
    route_mutation: str | None = None,
    artifact_mutation: str | None = None,
):
    from scripts.distributed_full import FULL_LANE_NAMES

    repository_id = 700
    static_id = 900
    static_archive = b"source-static-authenticated-fixture"
    range_record = {
        "base": "c" * 40,
        "head": head,
        "tree": tree,
        "branch": branch,
        "source": "GITHUB_PUSH",
        "changed_paths": ["src/trading_bot/portfolio_manager/example.py"],
    }
    if route_mutation == "tree":
        range_record["tree"] = "d" * 40
    elif route_mutation == "branch":
        range_record["branch"] = "feature/wrong-branch"
    static_record = {
        "id": static_id,
        "name": "checkpoint-source-gate-static",
        "digest": "sha256:" + hashlib.sha256(static_archive).hexdigest(),
        "size_in_bytes": len(static_archive),
        "expired": False,
        "run_id": run_id,
        "run_attempt": run_attempt,
        "repository_id": repository_id,
        "head": head,
        "branch": branch,
    }
    route = {
        "artifact_id": static_id,
        "artifact": static_record,
        "range": range_record,
        "checkpoint": runner.ARCH152_PM_PAR2_NAME,
        "profile": "full",
    }

    def route_verifier(_lookup, *, repo_root, repository, repository_id, run):
        if route_mutation == "unavailable":
            raise ValueError("route reconstruction failed")
        assert repository == REPOSITORY
        assert repository_id == 700
        assert run["id"] == run_id
        return route

    monkeypatch.setattr(
        runner, "verify_source_static_publication_route", route_verifier
    )
    run = {
        "id": run_id,
        "run_attempt": run_attempt,
        "repository": {"id": repository_id, "full_name": repository},
        "head_repository": {"id": repository_id, "full_name": repository},
        "head_sha": head,
        "head_branch": branch,
        "event": "push",
        "name": workflow,
        "path": ".github/workflows/checkpoint-source-gates.yml",
        "workflow_id": WORKFLOW_ID,
        "status": "in_progress",
    }
    jobs = []
    static_steps = [
        {"name": "Resolve source gate route", "conclusion": "success"},
        {"name": "Verify active checkpoint static authority", "conclusion": "success"},
    ]
    jobs.append(
        {
            "id": 1000,
            "name": "source-static",
            "run_id": run_id,
            "run_attempt": run_attempt,
            "head_sha": head,
            "status": "completed",
            "conclusion": "success",
            "steps": static_steps,
        }
    )
    artifacts = [
        {
            "id": static_id,
            "name": static_record["name"],
            "digest": static_record["digest"],
            "size_in_bytes": static_record["size_in_bytes"],
            "expired": False,
            "workflow_run": {
                "id": run_id,
                "repository_id": repository_id,
                "head_repository_id": repository_id,
                "head_sha": head,
                "head_branch": branch,
            },
        }
    ]
    archives = {static_id: static_archive}
    lane_inventories = {}
    for idx, lane in enumerate(FULL_LANE_NAMES, start=1):
        job_name = f"certification-full ({lane})"
        jobs.append(
            {
                "id": 1000 + idx,
                "name": job_name,
                "run_id": run_id,
                "run_attempt": run_attempt,
                "head_sha": head,
                "status": "completed",
                "conclusion": "success",
                "steps": [
                    {
                        "name": "Run canonical certification profile",
                        "conclusion": "success",
                    },
                    {
                        "name": "Enforce canonical certification hygiene budget",
                        "conclusion": "success",
                    },
                ],
            }
        )
        lane_dir = lanes_dir / f"canonical-certification-full-{lane}"
        if lane_dir.is_dir():
            result_bytes = (lane_dir / "results.json").read_bytes()
            junit_bytes = (lane_dir / f"{lane}.xml").read_bytes()
            try:
                summary = json.loads(result_bytes)
            except json.JSONDecodeError:
                lane_inventories[lane] = ()
            else:
                lane_inventories[lane] = tuple(summary["executed_modules"])
        else:
            result_bytes = b"{}"
            junit_bytes = b"<testsuite />"
            lane_inventories[lane] = ()
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as zipped:
            zipped.writestr("results.json", result_bytes)
            zipped.writestr(f"{lane}.xml", junit_bytes)
        archive = buffer.getvalue()
        artifact_id = 1000 + idx
        artifacts.append(
            {
                "id": artifact_id,
                "name": f"canonical-certification-full-{lane}",
                "digest": "sha256:" + hashlib.sha256(archive).hexdigest(),
                "size_in_bytes": len(archive),
                "expired": False,
                "workflow_run": {
                    "id": run_id,
                    "repository_id": repository_id,
                    "head_repository_id": repository_id,
                    "head_sha": head,
                    "head_branch": branch,
                },
            }
        )
        archives[artifact_id] = archive
    if artifact_mutation == "digest":
        artifacts[-1]["digest"] = "sha256:" + "0" * 64
    elif artifact_mutation == "expired":
        artifacts[-1]["expired"] = True
    elif artifact_mutation == "identity":
        artifacts[-1]["workflow_run"]["head_sha"] = "e" * 40
    elif artifact_mutation == "missing-static":
        artifacts.pop(0)

    prefix = f"repos/{repository}"

    def lookup(endpoint: str):
        if endpoint == f"{prefix}/actions/runs/{run_id}":
            return run
        if endpoint == (
            f"{prefix}/actions/runs/{run_id}/attempts/{run_attempt}/jobs?per_page=100"
        ):
            return {"total_count": len(jobs), "jobs": jobs}
        if endpoint == f"{prefix}/actions/runs/{run_id}/artifacts?per_page=100":
            return {"total_count": len(artifacts), "artifacts": artifacts}
        if endpoint.startswith(f"{prefix}/actions/artifacts/") and endpoint.endswith(
            "/zip"
        ):
            return archives[int(endpoint.rsplit("/", 2)[1])]
        raise AssertionError(f"unexpected GitHub endpoint: {endpoint}")

    return lookup, lane_inventories


def test_active_coverage_from_full_passes_with_exact_nine_lane_artifacts(
    tmp_path, monkeypatch
):
    from scripts.distributed_full import (
        ACTIVE_COVERAGE_SCHEMA,
        verify_active_coverage_from_full,
    )

    head = "a" * 40
    tree = "b" * 40
    branch = runner.ARCH152_PM_PAR2_BRANCH
    active = (
        "tests/portfolio_manager/test_window.py",
        "tests/portfolio_manager/test_brokerage.py",
        "tests/runtime/checkpoint_runner/test_ci.py",
    )
    lanes_dir = tmp_path / "lanes"
    _write_fake_full_lanes(
        lanes_dir, head=head, tree=tree, branch=branch, active_modules=active
    )
    lookup, lane_inventories = _fake_active_coverage_lookup(
        monkeypatch, lanes_dir, head=head, tree=tree, branch=branch
    )
    expected_cases = {
        module: [f"{module}::test_ok_{index % 9 + 1}"]
        for index, module in enumerate(active)
    }
    out = tmp_path / "out" / "report.json"
    report = verify_active_coverage_from_full(
        repo_root=tmp_path,
        lanes_dir=lanes_dir,
        expected_repository=REPOSITORY,
        expected_workflow="Checkpoint Source Gates",
        expected_run_id=101,
        expected_run_attempt=1,
        expected_head=head,
        expected_branch=branch,
        expected_checkpoint=runner.ARCH152_PM_PAR2_NAME,
        source_static_result="success",
        expected_active_modules=active,
        expected_tree=tree,
        lookup=lookup,
        expected_lane_inventories=lane_inventories,
        expected_testcases=expected_cases,
        output_path=out,
    )
    assert report["schema"] == ACTIVE_COVERAGE_SCHEMA
    assert report["status"] == "passed"
    assert report["totals"]["expected_active_modules"] == len(active)
    assert report["totals"]["verified_active_modules"] == len(active)
    assert report["totals"]["active_cases"] == len(active)
    assert report["expected_testcases"] == report["verified_testcases"]
    assert out.is_file()


def test_active_coverage_collection_is_independent_of_junit(tmp_path):
    from scripts.distributed_full import _collect_expected_testcases

    module = "tests/portfolio_manager/test_collection_contract.py"
    path = tmp_path / module
    path.parent.mkdir(parents=True)
    path.write_text(
        "def test_first():\n    assert True\n\n"
        "class TestGrouped:\n"
        "    def test_second(self):\n        assert True\n",
        encoding="utf-8",
    )
    collected = _collect_expected_testcases(tmp_path, (module,))
    assert collected[module] == (
        f"{module}::test_first",
        f"{module}::TestGrouped::test_second",
    )


def test_required_active_inventory_refuses_missing_publication_range(tmp_path):
    from scripts.checkpoint_runner import _active_checkpoint_tests, _checkpoint_specs

    spec = _checkpoint_specs()[runner.ARCH152_PM_PAR2_NAME]
    with pytest.raises(ValueError, match="publication range"):
        _active_checkpoint_tests(
            spec,
            repo_root=tmp_path,
            phase="tests",
            require_publication_range=True,
        )


def _active_proof_fixture(*, mutation: str | None = None):
    from scripts.distributed_full import ACTIVE_COVERAGE_SCHEMA, FULL_LANE_NAMES

    repository_id = 700
    run_id = 777
    run_attempt = 1
    head = "a" * 40
    tree = "b" * 40
    branch = runner.ARCH152_PM2D_B1_BRANCH
    publication_range = {
        "base": "c" * 40,
        "head": head,
        "tree": tree,
        "branch": branch,
        "source": "GITHUB_PUSH",
        "changed_paths": ["tests/portfolio_manager/test_case.py"],
    }

    def metadata(name: str, artifact_id: int) -> dict:
        return {
            "id": artifact_id,
            "name": name,
            "digest": "sha256:" + f"{artifact_id:064x}",
            "size_in_bytes": 100 + artifact_id,
            "expired": False,
            "run_id": run_id,
            "run_attempt": run_attempt,
            "repository_id": repository_id,
            "head": head,
            "branch": branch,
        }

    source_static = metadata("checkpoint-source-gate-static", 10)
    lane_artifacts = {
        lane: metadata(f"canonical-certification-full-{lane}", 20 + index)
        for index, lane in enumerate(FULL_LANE_NAMES)
    }
    lane_jobs = {lane: 200 + index for index, lane in enumerate(FULL_LANE_NAMES)}
    proof_artifact = metadata("checkpoint-source-gate-active-coverage-from-full", 50)
    active_module = "tests/portfolio_manager/test_case.py"
    case_id = f"{active_module}::test_required_case"
    report = {
        "schema": ACTIVE_COVERAGE_SCHEMA,
        "status": "passed",
        "repository": REPOSITORY,
        "workflow": "Checkpoint Source Gates",
        "run_id": run_id,
        "run_attempt": run_attempt,
        "head": head,
        "tree": tree,
        "branch": branch,
        "checkpoint": runner.ARCH152_PM_PAR2_NAME,
        "publication_range": publication_range,
        "source_static_artifact": source_static,
        "full_lane_jobs": lane_jobs,
        "full_lane_artifacts": lane_artifacts,
        "expected_active_modules": [active_module],
        "verified_active_modules": [active_module],
        "expected_testcases": {active_module: [case_id]},
        "verified_testcases": {active_module: [case_id]},
        "active_module_lanes": {active_module: "broad-1"},
        "totals": {
            "expected_active_modules": 1,
            "verified_active_modules": 1,
            "active_cases": 1,
        },
        "lanes": {
            lane: {
                "job_id": lane_jobs[lane],
                "artifact": lane_artifacts[lane],
            }
            for lane in FULL_LANE_NAMES
        },
    }
    if mutation == "attempt":
        report["run_attempt"] = 2
    elif mutation == "range":
        report["publication_range"] = {**publication_range, "base": "d" * 40}
    elif mutation == "lane_artifact":
        report["full_lane_artifacts"]["broad-1"] = {
            **lane_artifacts["broad-1"],
            "digest": "sha256:" + "0" * 64,
        }
    elif mutation == "missing_case":
        report["verified_testcases"][active_module] = []
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as zipped:
        zipped.writestr("report.json", json.dumps(report, sort_keys=True))
    archive = buffer.getvalue()
    proof_artifact["digest"] = "sha256:" + hashlib.sha256(archive).hexdigest()
    proof_artifact["size_in_bytes"] = len(archive)
    if mutation == "digest":
        proof_artifact["digest"] = "sha256:" + "0" * 64
    elif mutation == "expired":
        proof_artifact["expired"] = True
    elif mutation == "malformed_zip":
        archive = b"not-a-zip"
    route = {
        "artifact": source_static,
        "range": publication_range,
        "checkpoint": runner.ARCH152_PM_PAR2_NAME,
        "profile": "full",
    }
    artifacts = [source_static, *lane_artifacts.values(), proof_artifact]
    items = [
        {
            "id": record["id"],
            "name": record["name"],
            "digest": record["digest"],
            "size_in_bytes": record["size_in_bytes"],
            "expired": record["expired"],
            "workflow_run": {
                "id": run_id,
                "repository_id": repository_id,
                "head_repository_id": repository_id,
                "head_sha": head,
                "head_branch": branch,
            },
        }
        for record in artifacts
    ]
    jobs = {
        f"certification-full ({lane})": {"id": lane_jobs[lane]}
        for lane in FULL_LANE_NAMES
    }
    prefix = f"repos/{REPOSITORY}"

    def lookup(endpoint: str):
        if endpoint == f"{prefix}/actions/runs/{run_id}/artifacts?per_page=100":
            return {"total_count": len(items), "artifacts": items}
        if endpoint == f"{prefix}/actions/artifacts/{proof_artifact['id']}/zip":
            return archive
        raise AssertionError(f"unexpected proof endpoint: {endpoint}")

    return {
        "lookup": lookup,
        "prefix": prefix,
        "workflow": {"id": WORKFLOW_ID, "name": "Checkpoint Source Gates"},
        "repository": REPOSITORY,
        "repository_id": repository_id,
        "head": head,
        "tree": tree,
        "branch": branch,
        "run_id": run_id,
        "full_lanes": FULL_LANE_NAMES,
        "publication_route": route,
        "jobs": jobs,
        "proof_artifact": proof_artifact,
        "source_static_artifact": source_static,
        "full_lane_artifacts": lane_artifacts,
        "full_lane_jobs": lane_jobs,
        "artifact_items": items,
        "publication_range": publication_range,
    }


@pytest.mark.parametrize(
    "mutation",
    [
        "valid",
        "digest",
        "expired",
        "malformed_zip",
        "attempt",
        "range",
        "lane_artifact",
        "missing_case",
    ],
)
def test_retained_active_coverage_proof_authenticates_exact_artifact(mutation):
    from scripts.develop_reuse_successor import _active_coverage_report_from_artifact

    fixture = _active_proof_fixture(mutation=None if mutation == "valid" else mutation)

    def call():
        return _active_coverage_report_from_artifact(
            fixture["lookup"],
            prefix=fixture["prefix"],
            workflow=fixture["workflow"],
            repository=fixture["repository"],
            repository_id=fixture["repository_id"],
            head=fixture["head"],
            tree=fixture["tree"],
            branch=fixture["branch"],
            run_id=fixture["run_id"],
            full_lanes=fixture["full_lanes"],
            require_v2=True,
            publication_route=fixture["publication_route"],
            jobs=fixture["jobs"],
        )

    if mutation == "valid":
        proof = call()
        assert proof["active_coverage_artifact"]["id"] == 50
        assert proof["proof_schema"] == "arch152-active-coverage-from-full/v2"
        assert proof["active_coverage_report_sha256"]
    else:
        with pytest.raises((ValueError, KeyError, TypeError, zipfile.BadZipFile)):
            call()


@pytest.mark.parametrize(
    "mutation",
    [
        "valid",
        "attempt",
        "run_failure",
        "workflow_disabled",
        "lane_failure",
        "artifact_expired",
        "artifact_replaced",
        "artifact_missing",
    ],
)
def test_retained_full_metadata_refresh_rechecks_run_jobs_and_artifacts(mutation):
    from scripts.develop_reuse_successor import (
        _active_coverage_report_from_artifact,
        refresh_retained_feature_full_metadata,
    )
    from scripts.distributed_full import ACTIVE_COVERAGE_STEP_NAME

    fixture = _active_proof_fixture()
    evidence = _active_coverage_report_from_artifact(
        fixture["lookup"],
        prefix=fixture["prefix"],
        workflow=fixture["workflow"],
        repository=fixture["repository"],
        repository_id=fixture["repository_id"],
        head=fixture["head"],
        tree=fixture["tree"],
        branch=fixture["branch"],
        run_id=fixture["run_id"],
        full_lanes=fixture["full_lanes"],
        require_v2=True,
        publication_route=fixture["publication_route"],
        jobs=fixture["jobs"],
    )
    repository_identity = {
        "full_name": fixture["repository"],
        "id": fixture["repository_id"],
    }
    run = {
        "id": fixture["run_id"],
        "run_attempt": 1,
        "repository": repository_identity,
        "head_repository": repository_identity,
        "name": fixture["workflow"]["name"],
        "workflow_id": fixture["workflow"]["id"],
        "path": ".github/workflows/checkpoint-source-gates.yml",
        "head_sha": fixture["head"],
        "head_branch": fixture["branch"],
        "event": "push",
        "status": "completed",
        "conclusion": "success",
        "head_commit": {"tree_id": fixture["tree"]},
    }
    workflow = {
        **fixture["workflow"],
        "path": ".github/workflows/checkpoint-source-gates.yml",
        "state": "active",
    }
    run_id = fixture["run_id"]
    head = fixture["head"]
    jobs = [
        _job(
            "source-static",
            head=head,
            run_id=run_id,
            steps=[
                _step("Resolve source gate route"),
                _step("Verify active checkpoint static authority"),
            ],
        ),
        _job("active-tests", head=head, run_id=run_id, conclusion="skipped"),
        *[
            _job(
                f"certification-full ({lane})",
                head=head,
                run_id=run_id,
                steps=[
                    _step("Run canonical certification profile"),
                    _step("Enforce canonical certification hygiene budget"),
                ],
            )
            for lane in fixture["full_lanes"]
        ],
        _job(
            "active-coverage-from-full",
            head=head,
            run_id=run_id,
            steps=[_step(ACTIVE_COVERAGE_STEP_NAME)],
        ),
        _job("full-tests", head=head, run_id=run_id, conclusion="skipped"),
        _job(
            runner.REVIEWED_SKIPPED_CERTIFICATION_JOB,
            head=head,
            run_id=run_id,
            conclusion="skipped",
        ),
        _job(
            "source-gates",
            head=head,
            run_id=run_id,
            steps=[_step("Require source gate success")],
        ),
    ]
    for job in jobs:
        lane = next(
            (
                name
                for name in fixture["full_lanes"]
                if job["name"] == f"certification-full ({name})"
            ),
            None,
        )
        if lane is not None:
            job["id"] = fixture["full_lane_jobs"][lane]
    artifacts = deepcopy(fixture["artifact_items"])
    if mutation == "attempt":
        run["run_attempt"] = 2
    elif mutation == "run_failure":
        run["conclusion"] = "failure"
    elif mutation == "workflow_disabled":
        workflow["state"] = "disabled"
    elif mutation == "lane_failure":
        next(job for job in jobs if job["name"].startswith("certification-full"))[
            "conclusion"
        ] = "failure"
    elif mutation == "artifact_expired":
        next(
            item
            for item in artifacts
            if item["name"] == "checkpoint-source-gate-active-coverage-from-full"
        )["expired"] = True
    elif mutation == "artifact_replaced":
        next(
            item
            for item in artifacts
            if item["name"] == "checkpoint-source-gate-active-coverage-from-full"
        )["digest"] = "sha256:" + "0" * 64
    elif mutation == "artifact_missing":
        artifacts = [
            item
            for item in artifacts
            if item["name"] != "checkpoint-source-gate-static"
        ]

    prefix = fixture["prefix"]
    endpoints: list[str] = []

    def lookup(endpoint: str):
        endpoints.append(endpoint)
        if endpoint == f"{prefix}/actions/runs/{run_id}":
            return run
        if endpoint == f"{prefix}/actions/workflows/{fixture['workflow']['id']}":
            return workflow
        if endpoint == f"{prefix}/actions/runs/{run_id}/attempts/1/jobs?per_page=100":
            return {"total_count": len(jobs), "jobs": jobs}
        if endpoint == f"{prefix}/actions/runs/{run_id}/artifacts?per_page=100":
            return {"total_count": len(artifacts), "artifacts": artifacts}
        raise AssertionError(f"unexpected warm metadata lookup: {endpoint}")

    def call():
        return refresh_retained_feature_full_metadata(
            lookup,
            repository=fixture["repository"],
            repository_id=fixture["repository_id"],
            branch=fixture["branch"],
            head=head,
            tree=fixture["tree"],
            run_id=run_id,
            evidence=evidence,
        )

    if mutation == "valid":
        call()
        assert len(endpoints) == 4
        assert all(not endpoint.endswith("/zip") for endpoint in endpoints)
    else:
        with pytest.raises((ValueError, KeyError, TypeError)):
            call()


@pytest.mark.parametrize(
    "mutation",
    [
        "missing_lane",
        "duplicate_active_module",
        "zero_case_active_module",
        "digest_duplicate",
        "head_mismatch",
        "source_static_failed",
        "wrong_checkpoint",
        "skipped_active_case",
        "failed_active_case",
        "partial_required_cases",
        "duplicate_testcase_identity",
        "wrong_lane_inventory",
        "mismatched_publication_range",
        "wrong_run_attempt",
        "artifact_digest_mismatch",
        "expired_artifact",
        "artifact_identity_mismatch",
        "missing_source_static_artifact",
        "failed_route_reconstruction",
        "malformed_summary",
        "detached_source_mismatch",
    ],
)
def test_active_coverage_from_full_rejects_invalid_artifacts(
    tmp_path, mutation, monkeypatch
):
    import shutil

    from scripts.distributed_full import verify_active_coverage_from_full

    head = "a" * 40
    tree = "b" * 40
    branch = runner.ARCH152_PM_PAR2_BRANCH
    active = (
        "tests/portfolio_manager/test_window.py",
        "tests/portfolio_manager/test_brokerage.py",
    )
    lanes_dir = tmp_path / "lanes"
    _write_fake_full_lanes(
        lanes_dir, head=head, tree=tree, branch=branch, active_modules=active
    )
    kwargs = dict(
        repo_root=tmp_path,
        lanes_dir=lanes_dir,
        expected_repository=REPOSITORY,
        expected_workflow="Checkpoint Source Gates",
        expected_run_id=101,
        expected_run_attempt=1,
        expected_head=head,
        expected_branch=branch,
        expected_checkpoint=runner.ARCH152_PM_PAR2_NAME,
        source_static_result="success",
        expected_active_modules=active,
        expected_tree=tree,
    )
    if mutation == "missing_lane":
        shutil.rmtree(lanes_dir / "canonical-certification-full-broad-9")
    elif mutation == "duplicate_active_module":
        r2 = lanes_dir / "canonical-certification-full-broad-2" / "results.json"
        data = json.loads(r2.read_text(encoding="utf-8"))
        data["executed_modules"].append(active[0])
        r2.write_text(json.dumps(data), encoding="utf-8")
        x2 = lanes_dir / "canonical-certification-full-broad-2" / "broad-2.xml"
        x2.write_text(
            x2.read_text(encoding="utf-8").replace(
                "</testsuite>",
                '  <testcase classname="tests.portfolio_manager.test_window" '
                'name="test_dup" />\n</testsuite>',
            ),
            encoding="utf-8",
        )
    elif mutation == "zero_case_active_module":
        x1 = lanes_dir / "canonical-certification-full-broad-1" / "broad-1.xml"
        x1.write_text(
            '<?xml version="1.0" encoding="utf-8"?>\n'
            '<testsuite name="broad-1" tests="1">\n'
            '  <testcase classname="tests.extra.test_non_active" name="test_ok" />\n'
            "</testsuite>\n",
            encoding="utf-8",
        )
    elif mutation == "digest_duplicate":
        src = lanes_dir / "canonical-certification-full-broad-1" / "broad-1.xml"
        dst = lanes_dir / "canonical-certification-full-broad-2" / "broad-2.xml"
        dst.write_bytes(src.read_bytes())
    elif mutation == "head_mismatch":
        r1 = lanes_dir / "canonical-certification-full-broad-1" / "results.json"
        data = json.loads(r1.read_text(encoding="utf-8"))
        data["final_source"]["head"] = "c" * 40
        r1.write_text(json.dumps(data), encoding="utf-8")
    elif mutation == "source_static_failed":
        kwargs["source_static_result"] = "failure"
    elif mutation == "wrong_checkpoint":
        kwargs["expected_checkpoint"] = "arch152-portfolio-manager-foundation"
    elif mutation == "skipped_active_case":
        x1 = lanes_dir / "canonical-certification-full-broad-1" / "broad-1.xml"
        x1.write_text(
            x1.read_text(encoding="utf-8").replace(
                'name="test_ok_1" time="0.01" />',
                'name="test_ok_1" time="0.01"><skipped message="skip" /></testcase>',
            ),
            encoding="utf-8",
        )
    elif mutation == "failed_active_case":
        x1 = lanes_dir / "canonical-certification-full-broad-1" / "broad-1.xml"
        x1.write_text(
            x1.read_text(encoding="utf-8").replace(
                'name="test_ok_1" time="0.01" />',
                'name="test_ok_1" time="0.01"><failure message="boom" /></testcase>',
            ),
            encoding="utf-8",
        )
    elif mutation == "partial_required_cases":
        pass
    elif mutation == "duplicate_testcase_identity":
        x1 = lanes_dir / "canonical-certification-full-broad-1" / "broad-1.xml"
        raw = x1.read_text(encoding="utf-8")
        one = raw.split("</testsuite>")[0].splitlines()[-1]
        x1.write_text(
            raw.replace("</testsuite>", one + "\n</testsuite>"), encoding="utf-8"
        )
    elif mutation == "wrong_lane_inventory":
        pass
    elif mutation == "mismatched_publication_range":
        pass
    elif mutation == "wrong_run_attempt":
        kwargs["expected_run_attempt"] = 2
    elif mutation in {
        "artifact_digest_mismatch",
        "expired_artifact",
        "artifact_identity_mismatch",
        "missing_source_static_artifact",
    }:
        pass
    elif mutation in {
        "failed_route_reconstruction",
        "malformed_summary",
        "detached_source_mismatch",
    }:
        pass
    expected_cases = {
        module: [f"{module}::test_ok_{index % 9 + 1}"]
        for index, module in enumerate(active)
    }
    if mutation == "partial_required_cases":
        expected_cases[active[0]].append(f"{active[0]}::test_required_but_missing")
    kwargs["expected_testcases"] = expected_cases
    lookup, lane_inventories = _fake_active_coverage_lookup(
        monkeypatch,
        lanes_dir,
        head=head,
        tree=tree,
        branch=branch,
        route_mutation=(
            "tree"
            if mutation == "mismatched_publication_range"
            else "unavailable"
            if mutation == "failed_route_reconstruction"
            else None
        ),
        artifact_mutation={
            "artifact_digest_mismatch": "digest",
            "expired_artifact": "expired",
            "artifact_identity_mismatch": "identity",
            "missing_source_static_artifact": "missing-static",
        }.get(mutation),
    )
    if mutation == "wrong_lane_inventory":
        lane_inventories["broad-1"] = ("tests/wrong/test_expected.py",)
    kwargs["lookup"] = lookup
    kwargs["expected_lane_inventories"] = lane_inventories
    kwargs["expected_tree"] = tree
    if mutation == "malformed_summary":
        (
            lanes_dir / "canonical-certification-full-broad-1" / "results.json"
        ).write_text("{", encoding="utf-8")
        lookup, lane_inventories = _fake_active_coverage_lookup(
            monkeypatch, lanes_dir, head=head, tree=tree, branch=branch
        )
        kwargs["lookup"] = lookup
    if mutation == "detached_source_mismatch":
        path = lanes_dir / "canonical-certification-full-broad-1" / "results.json"
        summary = json.loads(path.read_text(encoding="utf-8"))
        summary["final_source"]["branch"] = "feature/wrong-branch"
        path.write_text(json.dumps(summary), encoding="utf-8")
        lookup, lane_inventories = _fake_active_coverage_lookup(
            monkeypatch, lanes_dir, head=head, tree=tree, branch=branch
        )
        kwargs["lookup"] = lookup
        kwargs["expected_lane_inventories"] = lane_inventories
    with pytest.raises(ValueError):
        verify_active_coverage_from_full(**kwargs)


def _exact_reuse_active_coverage_fixture(
    monkeypatch,
    *,
    attempt: int = 1,
    proof_mutation: str | None = None,
    source_schema: str = "v2",
):
    from scripts.distributed_full import (
        ACTIVE_COVERAGE_JOB_NAME,
        ACTIVE_COVERAGE_SCHEMA,
        ACTIVE_COVERAGE_STEP_NAME,
        FULL_LANE_NAMES,
        HISTORICAL_ACTIVE_COVERAGE_SCHEMA,
    )

    repository_id = 700
    run_id = 777
    current_run_id = 999
    head = "a" * 40
    tree = "b" * 40
    branch = runner.ARCH152_PM2D_B1_BRANCH
    publication_range = {
        "base": "c" * 40,
        "head": head,
        "tree": tree,
        "branch": branch,
        "source": "GITHUB_PUSH",
        "changed_paths": ["tests/portfolio_manager/test_case.py"],
    }

    def metadata(name: str, artifact_id: int) -> dict:
        return {
            "id": artifact_id,
            "name": name,
            "digest": "sha256:" + f"{artifact_id:064x}",
            "size_in_bytes": 100 + artifact_id,
            "expired": False,
            "run_id": run_id,
            "run_attempt": attempt,
            "repository_id": repository_id,
            "head": head,
            "branch": branch,
        }

    source_static = metadata("checkpoint-source-gate-static", 10)
    lane_artifacts = {
        lane: metadata(f"canonical-certification-full-{lane}", 20 + index)
        for index, lane in enumerate(FULL_LANE_NAMES)
    }
    lane_jobs = {lane: 200 + index for index, lane in enumerate(FULL_LANE_NAMES)}
    proof_artifact = metadata("checkpoint-source-gate-active-coverage-from-full", 50)
    active_module = "tests/portfolio_manager/test_case.py"
    case_id = f"{active_module}::test_required_case"
    report_schema = (
        HISTORICAL_ACTIVE_COVERAGE_SCHEMA
        if source_schema == "v1" or proof_mutation == "downgrade_v1"
        else ACTIVE_COVERAGE_SCHEMA
    )
    report: dict = {
        "schema": report_schema,
        "status": "passed",
        "repository": REPOSITORY,
        "workflow": "Checkpoint Source Gates",
        "run_id": run_id,
        "run_attempt": attempt,
        "head": head,
        "tree": tree,
        "branch": branch,
        "checkpoint": runner.ARCH152_PM_PAR2_NAME,
        "full_topology_version": "distributed-full-v2",
        "expected_active_modules": [active_module],
        "verified_active_modules": [active_module],
        "totals": {
            "expected_active_modules": 1,
            "verified_active_modules": 1,
            "active_cases": 1,
        },
        "lanes": {
            lane: {
                "job_id": lane_jobs[lane],
                "artifact": lane_artifacts[lane],
            }
            for lane in FULL_LANE_NAMES
        },
    }
    if report_schema == ACTIVE_COVERAGE_SCHEMA:
        report.update(
            {
                "publication_range": publication_range,
                "source_static_artifact": source_static,
                "full_lane_jobs": lane_jobs,
                "full_lane_artifacts": lane_artifacts,
                "expected_testcases": {active_module: [case_id]},
                "verified_testcases": {active_module: [case_id]},
                "active_module_lanes": {active_module: "broad-1"},
            }
        )
    if proof_mutation == "attempt":
        report["run_attempt"] = 2 if attempt == 1 else 1
    elif proof_mutation == "range":
        report["publication_range"] = {**publication_range, "base": "d" * 40}
    elif proof_mutation == "lane_artifact":
        report["full_lane_artifacts"]["broad-1"] = {
            **lane_artifacts["broad-1"],
            "digest": "sha256:" + "0" * 64,
        }
    elif proof_mutation == "missing_case":
        report["verified_testcases"][active_module] = []

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as zipped:
        zipped.writestr("report.json", json.dumps(report, sort_keys=True))
    archive = buffer.getvalue()
    proof_artifact["digest"] = "sha256:" + hashlib.sha256(archive).hexdigest()
    proof_artifact["size_in_bytes"] = len(archive)
    if proof_mutation == "digest":
        proof_artifact["digest"] = "sha256:" + "0" * 64
    elif proof_mutation == "expired":
        proof_artifact["expired"] = True
    elif proof_mutation == "malformed_zip":
        archive = b"not-a-zip"
        proof_artifact["digest"] = "sha256:" + hashlib.sha256(archive).hexdigest()
        proof_artifact["size_in_bytes"] = len(archive)

    route = {
        "artifact": source_static,
        "range": publication_range,
        "checkpoint": runner.ARCH152_PM_PAR2_NAME,
        "profile": "full",
    }
    artifacts = [source_static, *lane_artifacts.values()]
    if proof_mutation != "missing_artifact":
        artifacts.append(proof_artifact)
    artifact_items = [
        {
            "id": record["id"],
            "name": record["name"],
            "digest": record["digest"],
            "size_in_bytes": record["size_in_bytes"],
            "expired": record["expired"],
            "workflow_run": {
                "id": run_id,
                "repository_id": repository_id,
                "head_repository_id": repository_id,
                "head_sha": head,
                "head_branch": branch,
            },
        }
        for record in artifacts
    ]
    repository_identity = {"full_name": REPOSITORY, "id": repository_id}
    run = {
        "id": run_id,
        "run_attempt": attempt,
        "repository": repository_identity,
        "head_repository": repository_identity,
        "name": "Checkpoint Source Gates",
        "workflow_id": WORKFLOW_ID,
        "path": ".github/workflows/checkpoint-source-gates.yml",
        "head_sha": head,
        "head_branch": branch,
        "event": "push",
        "status": "completed",
        "conclusion": "success",
    }
    jobs = [
        {
            "id": 100,
            "name": "source-static",
            "status": "completed",
            "conclusion": "success",
            "run_id": run_id,
            "run_attempt": attempt,
            "head_sha": head,
            "steps": [
                _step("Resolve source gate route"),
                _step("Verify active checkpoint static authority"),
            ],
        },
        {
            "id": 101,
            "name": "active-tests",
            "status": "completed",
            "conclusion": "skipped",
            "run_id": run_id,
            "run_attempt": attempt,
            "head_sha": head,
            "steps": [],
        },
        {
            "id": 102,
            "name": ACTIVE_COVERAGE_JOB_NAME,
            "status": "completed",
            "conclusion": "success",
            "run_id": run_id,
            "run_attempt": attempt,
            "head_sha": head,
            "steps": [_step(ACTIVE_COVERAGE_STEP_NAME)],
        },
        *[
            {
                "id": lane_jobs[lane],
                "name": f"certification-full ({lane})",
                "status": "completed",
                "conclusion": "success",
                "run_id": run_id,
                "run_attempt": attempt,
                "head_sha": head,
                "steps": [
                    _step("Run canonical certification profile"),
                    _step("Enforce canonical certification hygiene budget"),
                ],
            }
            for lane in FULL_LANE_NAMES
        ],
        {
            "id": 103,
            "name": "full-tests",
            "status": "completed",
            "conclusion": "skipped",
            "run_id": run_id,
            "run_attempt": attempt,
            "head_sha": head,
            "steps": [],
        },
        {
            "id": 104,
            "name": runner.REVIEWED_SKIPPED_CERTIFICATION_JOB,
            "status": "completed",
            "conclusion": "skipped",
            "run_id": run_id,
            "run_attempt": attempt,
            "head_sha": head,
            "steps": [],
        },
        {
            "id": 105,
            "name": "source-gates",
            "status": "completed",
            "conclusion": "success",
            "run_id": run_id,
            "run_attempt": attempt,
            "head_sha": head,
            "steps": [_step("Require source gate success")],
        },
    ]
    workflow = {
        "id": WORKFLOW_ID,
        "name": "Checkpoint Source Gates",
        "path": ".github/workflows/checkpoint-source-gates.yml",
        "state": "active",
    }
    prefix = f"repos/{REPOSITORY}"
    responses = {
        prefix: {"id": repository_id, "full_name": REPOSITORY},
        f"{prefix}/git/ref/heads/develop": {
            "ref": "refs/heads/develop",
            "object": {"type": "commit", "sha": head},
        },
        f"{prefix}/actions/workflows/checkpoint-source-gates.yml": workflow,
        (
            f"{prefix}/actions/workflows/{WORKFLOW_ID}/runs"
            f"?head_sha={head}&event=push&per_page=100"
        ): {
            "total_count": 1,
            "workflow_runs": [run],
        },
        f"{prefix}/actions/runs/{run_id}": run,
        f"{prefix}/actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100": {
            "total_count": len(jobs),
            "jobs": jobs,
        },
        f"{prefix}/git/commits/{head}": {"sha": head, "tree": {"sha": tree}},
        f"{prefix}/actions/runs/{run_id}/artifacts?per_page=100": {
            "total_count": len(artifact_items),
            "artifacts": artifact_items,
        },
        f"{prefix}/actions/artifacts/{proof_artifact['id']}/zip": archive,
    }

    def lookup(endpoint: str):
        if endpoint in responses:
            return responses[endpoint]
        raise AssertionError(f"unexpected exact-reuse endpoint: {endpoint}")

    repo_root = Path(runner.__file__).resolve().parents[1]
    workflow_text = (
        repo_root / ".github/workflows/checkpoint-source-gates.yml"
    ).read_text(encoding="utf-8")
    cert_source = (repo_root / "scripts/run_test_certification.py").read_text(
        encoding="utf-8"
    )
    if source_schema == "v1":
        dist_source = (
            f'ACTIVE_COVERAGE_SCHEMA = "{HISTORICAL_ACTIVE_COVERAGE_SCHEMA}"\n'
            f'ACTIVE_COVERAGE_JOB_NAME = "{ACTIVE_COVERAGE_JOB_NAME}"\n'
        )
    elif source_schema == "v2":
        dist_source = (
            f'ACTIVE_COVERAGE_SCHEMA = "{ACTIVE_COVERAGE_SCHEMA}"\n'
            f'ACTIVE_COVERAGE_JOB_NAME = "{ACTIVE_COVERAGE_JOB_NAME}"\n'
        )
    elif source_schema == "unrecognized":
        dist_source = (
            'ACTIVE_COVERAGE_SCHEMA = "arch152-active-coverage-from-full/v99"\n'
        )
    else:
        dist_source = None

    def fake_git(_repo, *args):
        if args == ("show", "-s", "--format=%T", head):
            return tree
        if args == ("show", f"{head}:scripts/run_test_certification.py"):
            return cert_source
        if args == ("show", f"{head}:.github/workflows/checkpoint-source-gates.yml"):
            return workflow_text
        if args == ("show", f"{head}:scripts/distributed_full.py"):
            if source_schema == "lookup_error":
                raise RuntimeError("git show distributed_full.py failed")
            assert dist_source is not None
            return dist_source
        raise AssertionError(f"unexpected git args: {args}")

    monkeypatch.setattr(runner, "_git_output", fake_git)
    monkeypatch.setattr(
        runner,
        "verify_source_static_publication_route",
        lambda *_args, **_kwargs: route,
    )
    return {
        "head": head,
        "tree": tree,
        "repository": REPOSITORY,
        "repository_id": repository_id,
        "current_run_id": current_run_id,
        "lookup": lookup,
        "repo_root": repo_root,
    }


@pytest.mark.parametrize(
    ("attempt", "source_schema", "expected_schema"),
    [
        (1, "v2", "arch152-active-coverage-from-full/v2"),
        (2, "v2", "arch152-active-coverage-from-full/v2"),
        (1, "v1", "arch152-active-coverage-from-full/v1"),
    ],
)
def test_exact_develop_reuse_authenticates_active_coverage_proof(
    monkeypatch, attempt, source_schema, expected_schema
):
    fixture = _exact_reuse_active_coverage_fixture(
        monkeypatch, attempt=attempt, source_schema=source_schema
    )
    result = runner.find_reusable_ci_certification(
        runner._checkpoint_specs(),
        head=fixture["head"],
        tree=fixture["tree"],
        repository_id=fixture["repository_id"],
        current_run_id=fixture["current_run_id"],
        lookup=fixture["lookup"],
        repo_root=fixture["repo_root"],
    )
    assert result["reuse"] is True
    assert result["run_attempt"] == attempt
    assert result["checkpoint"] == runner.ARCH152_PM_PAR2_NAME
    assert result["active_coverage_evidence"]["proof_schema"] == expected_schema
    assert result["active_coverage_evidence"]["active_coverage_artifact"]["id"] == 50
    if source_schema == "v1":
        assert result["active_coverage_evidence"]["historical_gaps"]
    else:
        assert result["active_coverage_evidence"]["historical_gaps"] == []


@pytest.mark.parametrize(
    ("proof_mutation", "source_schema"),
    [
        ("missing_artifact", "v2"),
        ("expired", "v2"),
        ("digest", "v2"),
        ("malformed_zip", "v2"),
        ("attempt", "v2"),
        ("range", "v2"),
        ("lane_artifact", "v2"),
        ("missing_case", "v2"),
        ("downgrade_v1", "v2"),
        (None, "lookup_error"),
        (None, "unrecognized"),
    ],
)
def test_exact_develop_reuse_rejects_unauthenticated_or_invalid_active_coverage(
    monkeypatch, proof_mutation, source_schema
):
    fixture = _exact_reuse_active_coverage_fixture(
        monkeypatch,
        proof_mutation=proof_mutation,
        source_schema=source_schema,
    )
    result = runner.find_reusable_ci_certification(
        runner._checkpoint_specs(),
        head=fixture["head"],
        tree=fixture["tree"],
        repository_id=fixture["repository_id"],
        current_run_id=fixture["current_run_id"],
        lookup=fixture["lookup"],
        repo_root=fixture["repo_root"],
    )
    assert result["reuse"] is False
    assert result["reason"] == "provenance_not_proven"


def test_resolve_develop_ci_reuse_exact_short_circuit_blocks_missing_active_proof(
    tmp_path, monkeypatch
):
    fixture = _exact_reuse_active_coverage_fixture(
        monkeypatch, proof_mutation="missing_artifact", source_schema="v2"
    )
    result = successor.resolve_develop_ci_reuse(
        tmp_path,
        "FULL",
        exact_resolver=lambda _root, _mode: runner.find_reusable_ci_certification(
            runner._checkpoint_specs(),
            head=fixture["head"],
            tree=fixture["tree"],
            repository_id=fixture["repository_id"],
            current_run_id=fixture["current_run_id"],
            lookup=fixture["lookup"],
            repo_root=fixture["repo_root"],
        ),
    )
    assert result["reuse"] is False


def test_source_requires_authenticated_active_coverage_fails_closed_on_lookup_error():
    from scripts.distributed_full import source_requires_authenticated_active_coverage

    head = "a" * 40
    tree = "b" * 40
    repo_root = Path(runner.__file__).resolve().parents[1]
    workflow_text = (
        repo_root / ".github/workflows/checkpoint-source-gates.yml"
    ).read_text(encoding="utf-8")

    def failing_git(_repo, *args):
        if args == ("show", "-s", "--format=%T", head):
            return tree
        if args == ("show", f"{head}:.github/workflows/checkpoint-source-gates.yml"):
            return workflow_text
        if args == ("show", f"{head}:scripts/distributed_full.py"):
            raise RuntimeError("blob unavailable")
        raise AssertionError(args)

    with pytest.raises(ValueError, match="unavailable"):
        source_requires_authenticated_active_coverage(
            repo_root, head, expected_tree=tree, git_output=failing_git
        )
