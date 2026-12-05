import json
from copy import deepcopy
from pathlib import Path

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
    monkeypatch.setattr(runner, "_github_ci_metadata", responses.__getitem__)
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

    def metadata(endpoint):
        if endpoint == f"repos/{REPOSITORY}/git/commits/{middle}":
            return {"sha": middle, "tree": {"sha": "2" * 40}}
        if endpoint.endswith(f"runs?head_sha={middle}&event=push&per_page=100"):
            return {"total_count": 0, "workflow_runs": []}
        return original_metadata(endpoint)

    monkeypatch.setattr(runner, "_github_ci_metadata", metadata)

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
    assert runner._arch147_current_batch_workflow_is_reviewed(text)


def _write_fake_full_lanes(
    lanes_dir: Path,
    *,
    head: str,
    tree: str,
    branch: str,
    active_modules: tuple[str, ...],
    extra_modules: tuple[str, ...] = ("tests/extra/test_non_active.py",),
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


def test_active_coverage_from_full_passes_with_exact_nine_lane_artifacts(tmp_path):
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
        output_path=out,
    )
    assert report["schema"] == ACTIVE_COVERAGE_SCHEMA
    assert report["status"] == "passed"
    assert report["totals"]["expected_active_modules"] == len(active)
    assert report["totals"]["verified_active_modules"] == len(active)
    assert report["totals"]["active_cases"] == len(active)
    assert out.is_file()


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
    ],
)
def test_active_coverage_from_full_rejects_invalid_artifacts(tmp_path, mutation):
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
    with pytest.raises(ValueError):
        verify_active_coverage_from_full(**kwargs)
