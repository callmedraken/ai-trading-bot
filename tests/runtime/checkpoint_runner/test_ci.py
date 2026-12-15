from __future__ import annotations

import ast
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import zipfile
from dataclasses import replace
from pathlib import Path
from urllib.parse import unquote

import pytest
from scripts.current_source_authority import PublicationRange
from scripts.distributed_full import (
    FULL_JOB_NAMES,
    FULL_LANE_NAMES,
    FULL_TOPOLOGY_VERSION,
    HISTORICAL_FULL_JOB_NAMES,
)

from scripts import checkpoint_runner as runner
from scripts import current_source_authority
from scripts import source_authority as ownership

from .helpers import (
    _EXPECTED_RETAINED_CHECKPOINTS,
    _clean_source,
    _event,
    _historical_workflow_view,
    _outcome,
)


@pytest.fixture(autouse=True)
def _isolate_inherited_github_branch(monkeypatch):
    """Keep generic route tests independent of the runner's branch env."""
    monkeypatch.delenv("GITHUB_REF_NAME", raising=False)


def test_ci_test_module_clears_inherited_hosted_branch():
    # GitHub Actions normally supplies the feature branch here. Route-specific
    # tests set their own exact branch explicitly.
    assert os.environ.get("GITHUB_REF_NAME") is None


@pytest.mark.parametrize(
    "paths,expected",
    [
        (["docs/example.md"], "DOCS_ONLY"),
        (["docs/foo.md"], "DOCS_ONLY"),
        (["docs/foo.md", "docs/nested/bar.md"], "DOCS_ONLY"),
        (["docs/foo.md", "src/foo.py"], "FULL"),
        (["docs/foo.md", "tests/foo.py"], "FULL"),
        ([".github/workflows/checkpoint-source-gates.yml"], "FULL"),
        (["scripts/checkpoint_runner.py"], "FULL"),
        (["pyproject.toml"], "FULL"),
        (["unknown"], "FULL"),
        ([], "FULL"),
        ([""], "FULL"),
        (["docs/../src/foo.py"], "FULL"),
        (["docs/"], "FULL"),
        (["docs//foo.md"], "FULL"),
        (["docs/./foo.md"], "FULL"),
        (["/docs/foo.md"], "FULL"),
        (["docs/foo\x00.md"], "FULL"),
        ([" docs/foo.md"], "FULL"),
        (["docs\\foo.md"], "FULL"),
    ],
)
def test_docs_changed_path_classification(paths, expected):
    assert runner.classify_changed_paths(paths) == expected


@pytest.mark.parametrize("name", ["push", "pull_request"])
def test_ci_classification_uses_exact_event_base_and_nul_paths(
    tmp_path, monkeypatch, name
):
    base, head = "a" * 40, "b" * 40
    _event(monkeypatch, tmp_path, base, name)
    calls = []

    def git(repo, *args):
        calls.append(args)
        return "commit" if args[0] == "cat-file" else ""

    monkeypatch.setattr(runner, "_git_output", git)

    def run(argv, **kwargs):
        calls.append(argv)
        return subprocess.CompletedProcess(
            argv, 0, b"docs/a file.md\x00docs/nested.md\x00", b""
        )

    monkeypatch.setattr(runner.subprocess, "run", run)
    result = runner._ci_changes(tmp_path, head)
    assert result["mode"] == "DOCS_ONLY"
    assert result["changed_paths"] == ["docs/a file.md", "docs/nested.md"]
    assert calls == [
        ("cat-file", "-t", base),
        ("merge-base", "--is-ancestor", base, head),
        ("git", "diff", "--name-only", "-z", "--no-renames", base, head, "--"),
    ]


def test_hosted_b1_route_uses_reported_full_push_range_and_fails_closed(
    tmp_path, monkeypatch
):
    repo = tmp_path / "hosted-route"
    repo.mkdir()

    def git(*args):
        return subprocess.run(
            ("git", *args),
            cwd=repo,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()

    git("init")
    git("config", "user.name", "Routing Test")
    git("config", "user.email", "routing@example.invalid")
    git("checkout", "-b", runner.ARCH152_PM2D_B1_BRANCH)
    git("remote", "add", "origin", "https://github.com/example/untrusted.git")
    (repo / "README.md").write_text("base\n", encoding="utf-8")
    git("add", "README.md")
    git("commit", "-m", "base")
    base = git("rev-parse", "HEAD")
    source_path = runner.ARCH152_PM2D_B1_SOURCE_PATHS[0]
    source = repo / source_path
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text("source\n", encoding="utf-8")
    git("add", "--", source_path)
    git("commit", "-m", "B1 source")
    (repo / "docs" / "later-fixture.md").parent.mkdir(parents=True)
    (repo / "docs" / "later-fixture.md").write_text("fixture\n", encoding="utf-8")
    git("add", "--", "docs/later-fixture.md")
    git("commit", "-m", "later fixture")
    head = git("rev-parse", "HEAD")
    tree = git("rev-parse", "HEAD^{tree}")
    ref = f"refs/heads/{runner.ARCH152_PM2D_B1_BRANCH}"
    event = {
        "before": base,
        "after": head,
        "ref": ref,
        "created": False,
        "deleted": False,
        "forced": False,
        "head_commit": {"id": head, "tree_id": tree},
    }
    event_path = tmp_path / "hosted-event.json"
    event_path.write_text(json.dumps(event), encoding="utf-8")
    output_path = tmp_path / "github-output.txt"
    for key, value in {
        "GITHUB_EVENT_PATH": str(event_path),
        "GITHUB_EVENT_NAME": "push",
        "GITHUB_REF": ref,
        "GITHUB_REF_NAME": runner.ARCH152_PM2D_B1_BRANCH,
        "GITHUB_SHA": head,
        "GITHUB_REPOSITORY": runner.SOURCE_REPOSITORY,
        "GITHUB_REPOSITORY_ID": "7",
        "GITHUB_SERVER_URL": "https://github.com",
        "GITHUB_RUN_ID": "42360000001",
        "GITHUB_RUN_ATTEMPT": "1",
        "GITHUB_OUTPUT": str(output_path),
    }.items():
        monkeypatch.setenv(key, value)

    original = current_source_authority._run

    def canonical_origin(repo_root, *arguments, **kwargs):
        if arguments == ("remote", "get-url", "origin"):
            return "https://github.com/callmedraken/ai-trading-bot.git"
        return original(repo_root, *arguments, **kwargs)

    monkeypatch.setattr(current_source_authority, "_run", canonical_origin)
    passed, report_path = runner.verify_ci_changes(
        repo_root=repo, evidence_root=tmp_path / "evidence"
    )
    assert passed
    output = output_path.read_text(encoding="utf-8")
    assert f"evidence={report_path}" in output
    report = json.loads(report_path.read_text(encoding="utf-8"))
    route = report["publication_route"]
    assert route["checkpoint"] == runner.ARCH152_PM2D_B1_NAME
    assert route["profile"] == "full"
    assert route["range"]["head"] == head
    assert route["range"]["tree"] == tree
    assert route["range"]["changed_paths"] == [
        "docs/later-fixture.md",
        source_path,
    ]
    decision = runner.resolve_hosted_source_gate_route(repo, report_path)
    assert decision == {
        "route": "ACTIVE",
        "checkpoint": runner.ARCH152_PM2D_B1_NAME,
        "profile": "full",
    }

    from copy import deepcopy

    for field, substituted in (
        ("base", "f" * 40),
        ("changed_paths", ["docs/substituted.md"]),
        ("mode", "DOCS_ONLY"),
    ):
        tampered = deepcopy(report)
        tampered[field] = substituted
        tampered_path = tmp_path / f"tampered-{field}.json"
        tampered_path.write_text(json.dumps(tampered), encoding="utf-8")
        assert runner.resolve_hosted_source_gate_route(repo, tampered_path) == {
            "route": "FULL",
            "checkpoint": None,
            "profile": None,
        }

    missing_route_path = tmp_path / "missing-route-report.json"
    report.pop("publication_route")
    missing_route_path.write_text(json.dumps(report), encoding="utf-8")
    assert runner.resolve_hosted_source_gate_route(repo, missing_route_path) == {
        "route": "FULL",
        "checkpoint": None,
        "profile": None,
    }


_PAR2_OCTOPUS_TEMPLATES: dict[bool, tuple[Path, str, str, object, dict]] = {}
_PM_SYNC_TEMPLATES: dict[tuple[bool, str], tuple[Path, dict[str, object]]] = {}
_CI_TEMPLATE_ROOT: Path | None = None


def _ci_template_root() -> Path:
    global _CI_TEMPLATE_ROOT
    if _CI_TEMPLATE_ROOT is None:
        import atexit
        import shutil
        import tempfile

        root = Path(tempfile.mkdtemp(prefix="wsA-ci-templates-"))
        atexit.register(shutil.rmtree, root, True)
        _CI_TEMPLATE_ROOT = root
    return _CI_TEMPLATE_ROOT


def _par2_octopus_repo(tmp_path, *, with_full_topology=False):
    import shutil

    cached = _PAR2_OCTOPUS_TEMPLATES.get(with_full_topology)
    if cached is None:
        template = _ci_template_root() / f"par2-octopus-{int(with_full_topology)}"
        template.mkdir(parents=True, exist_ok=True)

        def git(*args):
            return subprocess.run(
                ("git", *args),
                cwd=template,
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()

        git("init", "--quiet")
        git("config", "user.name", "PAR2 routing test")
        git("config", "user.email", "par2-routing@example.invalid")
        git(
            "remote",
            "add",
            "origin",
            "https://github.com/callmedraken/ai-trading-bot.git",
        )
        git("checkout", "-b", runner.ARCH152_PM_PAR2_BRANCH)
        (template / "README.md").write_text("accepted base\n", encoding="utf-8")
        base_paths = ["README.md"]
        if with_full_topology:
            historical_head = "01b837b6646d443a4bab118d47133be29c2aa5a8"
            source_root = Path(runner.__file__).resolve().parents[1]
            for relative in (
                ".github/workflows/checkpoint-source-gates.yml",
                "scripts/run_test_certification.py",
            ):
                path = template / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(
                    runner._git_output(
                        source_root, "show", f"{historical_head}:{relative}"
                    ),
                    encoding="utf-8",
                )
                base_paths.append(relative)
        git("add", "--", *base_paths)
        git("commit", "--quiet", "-m", "accepted PM base")
        base = git("rev-parse", "HEAD")

        stream_paths = (
            (
                runner.ARCH152_PM_PAR2_WORKSTREAM_SOURCE_PATHS[0],
                runner.ARCH152_PM_PAR2_WORKSTREAM_TEST_PATHS[0],
            ),
            (
                runner.ARCH152_PM_PAR2_WORKSTREAM_SOURCE_PATHS[1],
                runner.ARCH152_PM_PAR2_WORKSTREAM_TEST_PATHS[1],
            ),
            (
                runner.ARCH152_PM_PAR2_WORKSTREAM_SOURCE_PATHS[2],
                runner.ARCH152_PM_PAR2_WORKSTREAM_TEST_PATHS[2],
            ),
            (
                runner.ARCH152_PM_PAR2_WORKSTREAM_SOURCE_PATHS[3],
                runner.ARCH152_PM_PAR2_WORKSTREAM_TEST_PATHS[3],
            ),
            (
                runner.ARCH152_PM_PAR2_WORKSTREAM_SOURCE_PATHS[4],
                runner.ARCH152_PM_PAR2_WORKSTREAM_TEST_PATHS[4],
            ),
            (
                *runner.ARCH152_PM_PAR2_WORKSTREAM_SOURCE_PATHS[5:],
                *runner.ARCH152_PM_PAR2_WORKSTREAM_TEST_PATHS[5:],
            ),
        )
        tips = []
        for index, paths in enumerate(stream_paths):
            branch = f"par2-workstream-{index}"
            git("checkout", "-b", branch, base)
            for relative in paths:
                target = template / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(f"workstream {index}\n", encoding="utf-8")
            git("add", "--", *paths)
            git("commit", "--quiet", "-m", branch)
            tips.append(git("rev-parse", "HEAD"))
            git("checkout", runner.ARCH152_PM_PAR2_BRANCH)

        git("merge", "--no-ff", "--no-edit", *tips)
        octopus = git("rev-parse", "HEAD")
        assert len(git("rev-list", "--parents", "-n", "1", octopus).split()) == 8

        application = template / "src/trading_bot/portfolio_manager/application.py"
        application.write_text(
            application.read_text(encoding="utf-8") + "completion wiring\n",
            encoding="utf-8",
        )
        campaign = template / "src/trading_bot/portfolio_manager/campaign_simulation.py"
        campaign.write_text("campaign wiring\n", encoding="utf-8")
        campaign_test = template / "tests/portfolio_manager/test_campaign_simulation.py"
        campaign_test.parent.mkdir(parents=True, exist_ok=True)
        campaign_test.write_text("def test_campaign_wiring(): pass\n", encoding="utf-8")
        git("add", "--", *runner.ARCH152_PM_PAR2_CAMPAIGN_PATHS)
        git("commit", "--quiet", "-m", "descendant completion wiring")
        head = git("rev-parse", "HEAD")
        tree = git("rev-parse", "HEAD^{tree}")
        ref = f"refs/heads/{runner.ARCH152_PM_PAR2_BRANCH}"
        event = {
            "before": base,
            "after": head,
            "ref": ref,
            "created": False,
            "deleted": False,
            "forced": False,
            "head_commit": {"id": head, "tree_id": tree},
        }
        route_range = current_source_authority.hosted_push_range(
            template,
            event=event,
            event_name="push",
            github_ref=ref,
            github_ref_name=runner.ARCH152_PM_PAR2_BRANCH,
            github_sha=head,
            allowed_origins={"https://github.com/callmedraken/ai-trading-bot.git"},
        )
        source_state = runner._git_state(template)
        git("checkout", "-b", "develop", head)
        cached = (template, base, head, route_range, source_state)
        _PAR2_OCTOPUS_TEMPLATES[with_full_topology] = cached
    template, base, head, route_range, source_state = cached
    repo = tmp_path / "par2-octopus"
    shutil.copytree(template, repo)
    return repo, base, head, route_range, dict(source_state)


def _par2_source_static_archive(
    route_range, source_state, run_id, run_attempt, repository_id
):
    report = {
        "schema": runner.SCHEMA,
        "kind": "ci_change_classification",
        "status": "PASS",
        "identity_stable": True,
        "base": route_range.base,
        "changed_paths": list(route_range.changed_paths),
        "mode": runner.classify_changed_paths(route_range.changed_paths),
        "source_before": source_state,
        "source_after": source_state,
        "publication_route": {
            "schema": runner._PUBLICATION_ROUTE_SCHEMA,
            "checkpoint": runner.ARCH152_PM_PAR2_NAME,
            "profile": "full",
            "range": route_range.to_record(),
            "hosted_run": {
                "run_id": run_id,
                "run_attempt": run_attempt,
                "repository_id": repository_id,
                "repository": runner.SOURCE_REPOSITORY,
                "event": "push",
                "head": route_range.head,
                "tree": route_range.tree,
                "branch": route_range.branch,
            },
        },
    }
    archive_bytes = io.BytesIO()
    with zipfile.ZipFile(
        archive_bytes, "w", compression=zipfile.ZIP_DEFLATED
    ) as zipped:
        zipped.writestr(
            "ai-trading-bot-checkpoints/ci-changes/report.json",
            json.dumps(report),
        )
    return archive_bytes.getvalue()


def test_hosted_par2_route_reproduces_octopus_range_and_descendant_wiring(
    tmp_path, monkeypatch
):
    repo, base, head, route_range, source_state = _par2_octopus_repo(tmp_path)
    event_path = tmp_path / "par2-event.json"
    event_path.write_text(
        json.dumps(
            {
                "before": base,
                "after": head,
                "ref": f"refs/heads/{runner.ARCH152_PM_PAR2_BRANCH}",
                "created": False,
                "deleted": False,
                "forced": False,
                "head_commit": {"id": head, "tree_id": route_range.tree},
            }
        ),
        encoding="utf-8",
    )
    output_path = tmp_path / "par2-github-output.txt"
    for key, value in {
        "GITHUB_EVENT_PATH": str(event_path),
        "GITHUB_EVENT_NAME": "push",
        "GITHUB_REF": f"refs/heads/{runner.ARCH152_PM_PAR2_BRANCH}",
        "GITHUB_REF_NAME": runner.ARCH152_PM_PAR2_BRANCH,
        "GITHUB_SHA": head,
        "GITHUB_REPOSITORY": runner.SOURCE_REPOSITORY,
        "GITHUB_REPOSITORY_ID": "123",
        "GITHUB_SERVER_URL": "https://github.com",
        "GITHUB_RUN_ID": "42360000003",
        "GITHUB_RUN_ATTEMPT": "1",
        "GITHUB_OUTPUT": str(output_path),
    }.items():
        monkeypatch.setenv(key, value)

    passed, report_path = runner.verify_ci_changes(
        repo_root=repo, evidence_root=tmp_path / "evidence"
    )
    assert passed
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["publication_route"]["checkpoint"] == runner.ARCH152_PM_PAR2_NAME
    assert report["publication_route"]["range"] == route_range.to_record()
    assert report["changed_paths"] == list(route_range.changed_paths)
    assert runner.resolve_hosted_source_gate_route(repo, report_path) == {
        "route": "ACTIVE",
        "checkpoint": runner.ARCH152_PM_PAR2_NAME,
        "profile": "full",
    }

    archive = _par2_source_static_archive(
        route_range, source_state, run_id=100, run_attempt=1, repository_id=123
    )
    artifact = {
        "id": 7003,
        "name": "checkpoint-source-gate-static",
        "digest": "sha256:" + hashlib.sha256(archive).hexdigest(),
        "size_in_bytes": len(archive),
        "expired": False,
        "workflow_run": {
            "id": 100,
            "repository_id": 123,
            "head_repository_id": 123,
            "head_sha": head,
            "head_branch": runner.ARCH152_PM_PAR2_BRANCH,
        },
    }
    run = {
        "id": 100,
        "run_attempt": 1,
        "head_sha": head,
        "head_branch": runner.ARCH152_PM_PAR2_BRANCH,
        "event": "push",
    }

    def lookup(endpoint):
        if endpoint == (
            f"repos/{runner.SOURCE_REPOSITORY}/actions/runs/100/artifacts?per_page=100"
        ):
            return {"total_count": 1, "artifacts": [artifact]}
        if endpoint == (f"repos/{runner.SOURCE_REPOSITORY}/actions/artifacts/7003/zip"):
            return archive
        raise AssertionError(f"unexpected artifact lookup: {endpoint}")

    proof = runner.verify_source_static_publication_route(
        lookup,
        repo_root=repo,
        repository=runner.SOURCE_REPOSITORY,
        repository_id=123,
        run=run,
    )
    assert proof["checkpoint"] == runner.ARCH152_PM_PAR2_NAME
    assert proof["range"] == route_range.to_record()
    assert (
        proof["artifact"]["digest"] == "sha256:" + hashlib.sha256(archive).hexdigest()
    )
    assert proof["artifact"]["size_in_bytes"] == len(archive)
    assert runner.range_from_git_objects(repo, route_range.to_record()).to_record() == (
        route_range.to_record()
    )

    stale = route_range.to_record()
    stale["base"] = "f" * 40
    with pytest.raises(ValueError):
        runner.range_from_git_objects(repo, stale)


def test_par2_local_and_hosted_routes_agree_on_octopus_range(tmp_path, monkeypatch):
    repo, base, head, hosted_range, _source_state = _par2_octopus_repo(tmp_path)
    subprocess.run(
        ("git", "checkout", runner.ARCH152_PM_PAR2_BRANCH),
        cwd=repo,
        check=True,
        capture_output=True,
    )
    original_run = current_source_authority._run
    ref = f"refs/heads/{runner.ARCH152_PM_PAR2_BRANCH}"

    def fake_run(repo_root, *args, check=True):
        if args == ("remote", "get-url", "origin"):
            return "https://github.com/callmedraken/ai-trading-bot.git"
        if args == ("ls-remote", "--refs", "origin", ref):
            return f"{base}\t{ref}"
        return original_run(repo_root, *args, check=check)

    monkeypatch.setattr(current_source_authority, "_run", fake_run)
    local_range = current_source_authority.local_feature_range(
        repo,
        expected_branch=runner.ARCH152_PM_PAR2_BRANCH,
        allowed_origins=runner.SOURCE_ORIGIN_URLS,
    )
    event = {
        "before": base,
        "after": head,
        "ref": ref,
        "created": False,
        "deleted": False,
        "forced": False,
        "head_commit": {"id": head, "tree_id": hosted_range.tree},
    }
    hosted = current_source_authority.hosted_push_range(
        repo,
        event=event,
        event_name="push",
        github_ref=ref,
        github_ref_name=runner.ARCH152_PM_PAR2_BRANCH,
        github_sha=head,
        allowed_origins=runner.SOURCE_ORIGIN_URLS,
    )
    assert local_range.base == hosted.base == hosted_range.base
    assert local_range.head == hosted.head == hosted_range.head
    assert local_range.tree == hosted.tree == hosted_range.tree
    assert local_range.branch == hosted.branch == hosted_range.branch
    assert (
        local_range.changed_paths == hosted.changed_paths == hosted_range.changed_paths
    )
    assert (
        runner.resolve_ci_checkpoint(
            runner._checkpoint_specs(),
            runner.ARCH152_PM_PAR2_BRANCH,
            "push",
            changed_paths=local_range.changed_paths,
        )
        == runner.ARCH152_PM_PAR2_NAME
    )


def test_develop_exact_reuse_selects_par2_from_verified_source_static_artifact(
    tmp_path, monkeypatch
):
    repo, base, head, route_range, source_state = _par2_octopus_repo(
        tmp_path, with_full_topology=True
    )
    args, responses, run, jobs, runs_path, _jobs_path = _distributed_reuse_fixture()
    prefix = f"repos/{runner.SOURCE_REPOSITORY}"
    branch = runner.ARCH152_PM_PAR2_BRANCH
    detail_path = f"{prefix}/actions/runs/100"
    detail = responses[detail_path]
    for value in (run, detail, responses[runs_path]["workflow_runs"][0]):
        value["head_sha"] = head
        value["head_branch"] = branch
    for job in jobs:
        job["head_sha"] = head
        job["run_id"] = 100
    certification = next(
        job for job in jobs if job["name"].startswith("certification-tests")
    )
    certification["name"] = runner.REVIEWED_SKIPPED_CERTIFICATION_JOB
    responses.pop(f"{prefix}/git/commits/{args['head']}")
    responses[f"{prefix}/git/commits/{head}"] = {
        "sha": head,
        "tree": {"sha": route_range.tree},
    }
    responses[f"{prefix}/git/ref/heads/develop"]["object"]["sha"] = head
    responses[
        f"{prefix}/actions/workflows/456/runs?head_sha={head}&event=push&per_page=100"
    ] = responses.pop(runs_path)
    archive = _par2_source_static_archive(
        route_range, source_state, run_id=100, run_attempt=1, repository_id=123
    )
    responses[f"{prefix}/actions/runs/100/artifacts?per_page=100"] = {
        "total_count": 1,
        "artifacts": [
            {
                "id": 7003,
                "name": "checkpoint-source-gate-static",
                "digest": "sha256:" + hashlib.sha256(archive).hexdigest(),
                "size_in_bytes": len(archive),
                "expired": False,
                "workflow_run": {
                    "id": 100,
                    "repository_id": 123,
                    "head_repository_id": 123,
                    "head_sha": head,
                    "head_branch": branch,
                },
            }
        ],
    }
    responses[f"{prefix}/actions/artifacts/7003/zip"] = archive
    event_path = tmp_path / "develop-event.json"
    event_path.write_text(
        json.dumps(
            {
                "before": base,
                "after": head,
                "ref": "refs/heads/develop",
                "forced": False,
                "deleted": False,
            }
        ),
        encoding="utf-8",
    )
    env = {
        "GITHUB_EVENT_NAME": "push",
        "GITHUB_REF": "refs/heads/develop",
        "GITHUB_REF_NAME": "develop",
        "GITHUB_REPOSITORY": runner.SOURCE_REPOSITORY,
        "GITHUB_SERVER_URL": "https://github.com",
        "GITHUB_WORKFLOW": "Checkpoint Source Gates",
        "GITHUB_WORKFLOW_REF": (
            f"{runner.SOURCE_REPOSITORY}/.github/workflows/"
            "checkpoint-source-gates.yml@refs/heads/develop"
        ),
        "GITHUB_SHA": head,
        "GITHUB_RUN_ID": "200",
        "GITHUB_REPOSITORY_ID": "123",
        "GITHUB_EVENT_PATH": str(event_path),
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(runner, "_github_ci_metadata", responses.__getitem__)
    monkeypatch.setattr(
        runner, "_github_ci_source_static_lookup", responses.__getitem__
    )
    original_verify = runner.verify_source_static_publication_route

    def verify_in_temp_repo(lookup, **kwargs):
        kwargs["repo_root"] = repo
        try:
            return original_verify(lookup, **kwargs)
        except Exception as exc:
            pytest.fail(f"source-static route failed: {exc!r}")

    monkeypatch.setattr(
        runner, "verify_source_static_publication_route", verify_in_temp_repo
    )
    git_output = runner._git_output

    def git_with_fixture_objects(root, *arguments):
        if arguments[0] == "show":
            return git_output(repo, *arguments)
        return git_output(root, *arguments)

    monkeypatch.setattr(runner, "_git_output", git_with_fixture_objects)
    result = runner.resolve_develop_ci_reuse(repo, "FULL")
    assert result["reuse"] is True, result
    assert result["reason"] == "exact_feature_certification"
    assert result["checkpoint"] == runner.ARCH152_PM_PAR2_NAME
    assert result["profile"] == "full"
    assert result["publication_route"]["range"] == route_range.to_record()


def _exact_pm_full_run_fixture(tmp_path, monkeypatch):
    from scripts import develop_reuse_successor

    repo, _base, head, route_range, source_state = _par2_octopus_repo(
        tmp_path, with_full_topology=True
    )
    _args, responses, run, jobs, _runs_path, _jobs_path = _distributed_reuse_fixture()
    prefix = f"repos/{runner.SOURCE_REPOSITORY}"
    branch = runner.ARCH152_PM2D_B1_BRANCH
    run_id = run["id"]
    for value in (run, responses[f"{prefix}/actions/runs/{run_id}"]):
        value["head_sha"] = head
        value["head_branch"] = branch
        value["head_commit"] = {"id": head, "tree_id": route_range.tree}
    for job in jobs:
        job["head_sha"] = head
        job["run_id"] = run_id
    next(job for job in jobs if job["name"].startswith("certification-tests"))[
        "name"
    ] = runner.REVIEWED_SKIPPED_CERTIFICATION_JOB
    responses[prefix] = {
        "full_name": runner.SOURCE_REPOSITORY,
        "id": 123,
    }
    archive = _par2_source_static_archive(
        route_range, source_state, run_id=run_id, run_attempt=1, repository_id=123
    )
    responses[f"{prefix}/actions/runs/{run_id}/artifacts?per_page=100"] = {
        "total_count": 1,
        "artifacts": [
            {
                "id": 7003,
                "name": "checkpoint-source-gate-static",
                "digest": "sha256:" + hashlib.sha256(archive).hexdigest(),
                "size_in_bytes": len(archive),
                "expired": False,
                "workflow_run": {
                    "id": run_id,
                    "repository_id": 123,
                    "head_repository_id": 123,
                    "head_sha": head,
                    "head_branch": branch,
                },
            }
        ],
    }
    responses[f"{prefix}/actions/artifacts/7003/zip"] = archive
    original_verify = runner.verify_source_static_publication_route

    def verify_in_temp_repo(lookup, **kwargs):
        kwargs["repo_root"] = repo
        return original_verify(lookup, **kwargs)

    monkeypatch.setattr(
        runner, "verify_source_static_publication_route", verify_in_temp_repo
    )
    return repo, responses, route_range, run, jobs, develop_reuse_successor


def test_exact_feature_full_run_binds_source_range_full_jobs_and_identity(
    tmp_path, monkeypatch
):
    repo, responses, route_range, run, _jobs, reuse = _exact_pm_full_run_fixture(
        tmp_path, monkeypatch
    )

    proof = reuse.verify_exact_feature_full_run(
        responses.__getitem__,
        repo_root=repo,
        repository=runner.SOURCE_REPOSITORY,
        run_id=run["id"],
        expected_branch=runner.ARCH152_PM2D_B1_BRANCH,
        runner=runner,
    )

    assert proof["run_id"] == run["id"]
    assert proof["run_attempt"] == 1
    assert proof["head"] == route_range.head
    assert proof["tree"] == route_range.tree
    assert proof["branch"] == runner.ARCH152_PM2D_B1_BRANCH
    assert proof["checkpoint"] == runner.ARCH152_PM_PAR2_NAME
    assert proof["profile"] == "full"
    assert proof["publication_route"]["artifact_id"] == 7003
    assert proof["publication_route"]["range"] == route_range.to_record()


@pytest.mark.parametrize(
    "mutation", ["wrong_head", "wrong_branch", "attempt_two", "lane_red"]
)
def test_exact_feature_full_run_rejects_mismatched_or_failed_evidence(
    tmp_path, monkeypatch, mutation
):
    repo, responses, route_range, run, jobs, reuse = _exact_pm_full_run_fixture(
        tmp_path, monkeypatch
    )
    prefix = f"repos/{runner.SOURCE_REPOSITORY}"
    detail = responses[f"{prefix}/actions/runs/{run['id']}"]
    if mutation == "wrong_head":
        detail["head_sha"] = "f" * 40
    elif mutation == "wrong_branch":
        detail["head_branch"] = "feature/research-unrelated"
    elif mutation == "attempt_two":
        detail["run_attempt"] = 2
    else:
        lane = next(job for job in jobs if job["name"] == FULL_JOB_NAMES[0])
        lane["conclusion"] = "failure"

    with pytest.raises(
        ValueError, match="exact feature FULL source evidence unavailable"
    ):
        reuse.verify_exact_feature_full_run(
            responses.__getitem__,
            repo_root=repo,
            repository=runner.SOURCE_REPOSITORY,
            run_id=run["id"],
            expected_branch=runner.ARCH152_PM2D_B1_BRANCH,
            runner=runner,
        )


@pytest.mark.parametrize(
    "mutation",
    [
        "missing_base",
        "malformed_head",
        "wrong_tree",
        "empty_paths",
        "stale_paths",
        "non_ancestor",
    ],
)
def test_par2_git_object_range_rejects_malformed_stale_and_nonancestor_records(
    tmp_path, mutation
):
    repo, base, _head, route_range, _source_state = _par2_octopus_repo(tmp_path)
    record = route_range.to_record()
    if mutation == "missing_base":
        record.pop("base")
    elif mutation == "malformed_head":
        record["head"] = "not-a-commit"
    elif mutation == "wrong_tree":
        record["tree"] = "f" * 40
    elif mutation == "empty_paths":
        record["changed_paths"] = []
    elif mutation == "stale_paths":
        record["changed_paths"] = ["docs/stale-range.md"]
    else:
        tree = subprocess.run(
            ("git", "rev-parse", "HEAD^{tree}"),
            cwd=repo,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        record["base"] = subprocess.run(
            ("git", "commit-tree", tree, "-m", "non-ancestor"),
            cwd=repo,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        assert record["base"] != base
    with pytest.raises(ValueError):
        runner.range_from_git_objects(repo, record)


@pytest.mark.parametrize(
    "base", [None, "", "0" * 40, "invalid", "g" * 40, "--malicious", 123]
)
def test_ci_invalid_base_or_zero_without_identity_falls_back_without_git(
    tmp_path, monkeypatch, base
):
    _event(monkeypatch, tmp_path, base)
    monkeypatch.setattr(
        runner, "_git_output", lambda *a: pytest.fail("invalid base used")
    )
    assert runner._ci_changes(tmp_path, "b" * 40)["mode"] == "FULL"


def _first_push_identity(monkeypatch, tmp_path):
    base, head = "a" * 40, "b" * 40
    ref = "refs/heads/feature/test-suite-first-push"
    event = _event(monkeypatch, tmp_path, "0" * 40)
    payload = {
        "before": "0" * 40,
        "after": head,
        "ref": ref,
        "created": True,
        "deleted": False,
        "forced": False,
    }
    event.write_text(json.dumps(payload))
    monkeypatch.setenv("GITHUB_SHA", head)
    monkeypatch.setenv("GITHUB_REF", ref)
    monkeypatch.setattr(runner, "_remote_branch_head", lambda *a: base)
    outputs = {
        ("rev-parse", "HEAD"): head,
        ("rev-parse", "--is-shallow-repository"): "false",
        (
            "remote",
            "get-url",
            "origin",
        ): "https://github.com/callmedraken/ai-trading-bot.git",
        ("rev-parse", "refs/remotes/origin/develop"): base,
        ("rev-list", "--parents", "-n", "1", head): f"{head} {base}",
        ("cat-file", "-t", base): "commit",
        ("merge-base", "--is-ancestor", base, head): "",
    }
    monkeypatch.setattr(runner, "_git_output", lambda repo, *a: outputs[a])
    monkeypatch.setattr(
        runner.subprocess,
        "run",
        lambda argv, **kw: subprocess.CompletedProcess(
            argv, 0, b"docs/a.md\x00docs/b.md\x00", b""
        ),
    )
    return base, head, event, payload, outputs


@pytest.mark.parametrize(
    "paths,expected",
    [
        (["docs/a.md", "docs/b.md"], "DOCS_ONLY"),
        (["src/foo.py"], "FULL"),
        (["tests/test_foo.py"], "FULL"),
        ([".github/workflows/checkpoint-source-gates.yml"], "FULL"),
        (["docs/a.md", "src/foo.py"], "FULL"),
        (["unknown"], "FULL"),
        ([], "FULL"),
    ],
)
def test_ci_first_push_exact_develop_child_uses_closed_classifier(
    monkeypatch, tmp_path, paths, expected
):
    base, head, _, _, _ = _first_push_identity(monkeypatch, tmp_path)
    raw = ("\x00".join(paths) + "\x00").encode() if paths else b""

    def diff(argv, **kwargs):
        assert tuple(argv) == (
            "git",
            "diff",
            "--name-only",
            "-z",
            "--no-renames",
            base,
            head,
            "--",
        )
        return subprocess.CompletedProcess(argv, 0, raw, b"")

    monkeypatch.setattr(runner.subprocess, "run", diff)
    result = runner._ci_changes(tmp_path, head)
    assert result["mode"] == expected
    assert result["base"] == base
    assert result["changed_paths"] == paths


@pytest.mark.parametrize(
    "mutation",
    [
        "stale_parent",
        "unavailable_develop",
        "tracking_mismatch",
        "missing_tracking",
        "merge",
        "missing_parent",
        "multiple_commits",
        "shallow",
        "missing_head",
        "head_mismatch",
        "sha_mismatch",
        "event_head_mismatch",
        "ref_mismatch",
        "unadmitted_branch",
        "missing_ref",
        "not_created",
        "deleted",
        "forced",
        "malformed_develop",
        "missing_base_object",
        "noncommit_base",
        "ancestry_gap",
        "wrong_origin",
        "malformed_diff",
        "failed_diff",
        "unknown_classifier",
        "nonpush",
    ],
)
def test_ci_first_push_unproven_identity_or_range_stays_full(
    monkeypatch, tmp_path, mutation
):
    base, head, event, payload, outputs = _first_push_identity(monkeypatch, tmp_path)
    parents = ("rev-list", "--parents", "-n", "1", head)
    if mutation in {"stale_parent", "multiple_commits"}:
        outputs[parents] = f"{head} {'c' * 40}"
    elif mutation == "merge":
        outputs[parents] += " " + "c" * 40
    elif mutation == "missing_parent":
        outputs[parents] = head
    elif mutation == "unavailable_develop":

        def unavailable(*a):
            raise RuntimeError("develop unavailable")

        monkeypatch.setattr(runner, "_remote_branch_head", unavailable)
    elif mutation == "malformed_develop":
        monkeypatch.setattr(runner, "_remote_branch_head", lambda *a: "invalid")
    elif mutation == "tracking_mismatch":
        outputs[("rev-parse", "refs/remotes/origin/develop")] = "c" * 40
    elif mutation == "missing_tracking":
        del outputs[("rev-parse", "refs/remotes/origin/develop")]
    elif mutation == "shallow":
        outputs[("rev-parse", "--is-shallow-repository")] = "true"
    elif mutation == "missing_head":
        del outputs[("rev-parse", "HEAD")]
    elif mutation == "head_mismatch":
        outputs[("rev-parse", "HEAD")] = "c" * 40
    elif mutation == "sha_mismatch":
        monkeypatch.setenv("GITHUB_SHA", "c" * 40)
    elif mutation == "event_head_mismatch":
        payload["after"] = "c" * 40
    elif mutation == "ref_mismatch":
        monkeypatch.setenv("GITHUB_REF", "refs/heads/develop")
    elif mutation == "unadmitted_branch":
        payload["ref"] = "refs/heads/feature/other"
        monkeypatch.setenv("GITHUB_REF", payload["ref"])
    elif mutation == "missing_ref":
        del payload["ref"]
    elif mutation in {"not_created", "deleted", "forced"}:
        payload[{"not_created": "created"}.get(mutation, mutation)] = (
            mutation != "not_created"
        )
    elif mutation == "missing_base_object":
        del outputs[("cat-file", "-t", base)]
    elif mutation == "noncommit_base":
        outputs[("cat-file", "-t", base)] = "tree"
    elif mutation == "ancestry_gap":
        del outputs[("merge-base", "--is-ancestor", base, head)]
    elif mutation == "wrong_origin":
        outputs[("remote", "get-url", "origin")] = "https://example.invalid/other"
    elif mutation in {"malformed_diff", "failed_diff"}:
        monkeypatch.setattr(
            runner.subprocess,
            "run",
            lambda argv, **kw: subprocess.CompletedProcess(
                argv, int(mutation == "failed_diff"), b"docs/a.md", b""
            ),
        )
    elif mutation == "unknown_classifier":
        monkeypatch.setattr(runner, "classify_changed_paths", lambda _: "UNKNOWN")
    elif mutation == "nonpush":
        monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    else:
        pytest.fail("unhandled mutation")
    event.write_text(json.dumps(payload))
    assert runner._ci_changes(tmp_path, head)["mode"] == "FULL"


def test_768_first_push_real_git_matches_local_docs_admission(monkeypatch, tmp_path):
    root = tmp_path / "source"
    root.mkdir()

    def git(*args):
        return subprocess.run(
            ("git", *args), cwd=root, capture_output=True, text=True, check=True
        ).stdout.strip()

    git("init")
    git("config", "user.name", "Routing Test")
    git("config", "user.email", "routing@example.invalid")
    git("remote", "add", "origin", "https://github.com/callmedraken/ai-trading-bot.git")
    (root / "docs").mkdir()
    for name in ("PROJECT_STATUS.md", "AI_TRADING_BOT_HANDOFF.md"):
        (root / "docs" / name).write_text("base\n")
    git("add", "--", "docs/PROJECT_STATUS.md", "docs/AI_TRADING_BOT_HANDOFF.md")
    git("commit", "-m", "develop")
    base = git("rev-parse", "HEAD")
    git("update-ref", "refs/remotes/origin/develop", base)
    git("checkout", "-b", "feature/test-suite-routing-regression")
    for name in ("PROJECT_STATUS.md", "AI_TRADING_BOT_HANDOFF.md"):
        (root / "docs" / name).write_text("closeout\n")
    git("add", "--", "docs/PROJECT_STATUS.md", "docs/AI_TRADING_BOT_HANDOFF.md")
    git("commit", "-m", "docs closeout")
    head = git("rev-parse", "HEAD")
    ref = "refs/heads/feature/test-suite-routing-regression"
    event = _event(monkeypatch, tmp_path, "0" * 40)
    event.write_text(
        json.dumps(
            {
                "before": "0" * 40,
                "after": head,
                "ref": ref,
                "created": True,
                "deleted": False,
                "forced": False,
            }
        )
    )
    monkeypatch.setenv("GITHUB_SHA", head)
    monkeypatch.setenv("GITHUB_REF", ref)
    monkeypatch.setattr(runner, "_REPOSITORY_ROOT", root)
    monkeypatch.setattr(runner, "_remote_branch_head", lambda *a: base)
    local = runner._prepublication_source(root)
    ci = runner._ci_changes(root, head)
    assert local.failures == ()
    assert local.mode == ci["mode"] == "DOCS_ONLY"
    assert (
        list(local.changed_paths)
        == ci["changed_paths"]
        == ["docs/AI_TRADING_BOT_HANDOFF.md", "docs/PROJECT_STATUS.md"]
    )
    assert local.base_head == ci["base"] == base


@pytest.mark.parametrize(
    "bad_event", ["[]", "null", "{}", "{", '{"pull_request": null}']
)
def test_ci_missing_or_malformed_event_falls_back(tmp_path, monkeypatch, bad_event):
    event = _event(monkeypatch, tmp_path, "a" * 40, "pull_request")
    event.write_text(bad_event)
    assert runner._ci_changes(tmp_path, "b" * 40)["mode"] == "FULL"
    monkeypatch.delenv("GITHUB_EVENT_PATH")
    assert runner._ci_changes(tmp_path, "b" * 40)["mode"] == "FULL"


@pytest.mark.parametrize("stage", ["cat-file", "merge-base"])
def test_ci_unavailable_base_or_nonancestor_falls_back(tmp_path, monkeypatch, stage):
    _event(monkeypatch, tmp_path, "a" * 40)

    def git(repo, *args):
        if args[0] == stage:
            raise RuntimeError("unavailable")
        return "commit"

    monkeypatch.setattr(runner, "_git_output", git)
    assert runner._ci_changes(tmp_path, "b" * 40)["mode"] == "FULL"


@pytest.mark.parametrize(
    "raw,code",
    [
        (b"", 0),
        (b" docs/hidden.md\x00", 0),
        (b"docs/a.md", 0),
        (b"docs/a.md\x00", 1),
        (b"docs/a.md\x00src/old.py\x00", 0),
    ],
)
def test_ci_unknown_diff_and_moved_source_fall_back(tmp_path, monkeypatch, raw, code):
    _event(monkeypatch, tmp_path, "a" * 40)
    monkeypatch.setattr(runner, "_git_output", lambda *a: "commit")
    monkeypatch.setattr(
        runner.subprocess,
        "run",
        lambda argv, **kw: subprocess.CompletedProcess(argv, code, raw, b""),
    )
    assert runner._ci_changes(tmp_path, "b" * 40)["mode"] == "FULL"


@pytest.mark.parametrize(
    "docs_only,mode,exit_code,drift,expected",
    [
        (False, "DOCS_ONLY", 0, False, True),
        (False, "FULL", 0, False, True),
        (True, "DOCS_ONLY", 0, False, True),
        (True, "DOCS_ONLY", 1, False, False),
        (True, "FULL", 0, False, False),
        (True, "DOCS_ONLY", 0, True, False),
        (False, "DOCS_ONLY", 0, True, False),
    ],
)
def test_ci_docs_gate_evidence_range_check_and_output(
    tmp_path, monkeypatch, docs_only, mode, exit_code, drift, expected
):
    states = iter(
        [_clean_source(), {**_clean_source(), "porcelain": "?? drift" if drift else ""}]
    )
    monkeypatch.setattr(runner, "_git_state", lambda repo: next(states))
    monkeypatch.setattr(
        runner,
        "_ci_changes",
        lambda *a: {
            "mode": mode,
            "base": "c" * 40,
            "changed_paths": ["docs/a.md"],
            "reason": "test",
        },
    )
    output = tmp_path / "output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    calls = []

    def execute(step, **kwargs):
        calls.append(step.argv)
        return _outcome(step.name, exit_code)

    monkeypatch.setattr(runner, "_execute_step", execute)
    passed, path = runner.verify_ci_changes(
        repo_root=tmp_path, evidence_root=tmp_path / "evidence", docs_only=docs_only
    )
    assert passed == expected
    assert calls == (
        [("git", "diff", "--check", "c" * 40, "a" * 40, "--")]
        if docs_only and mode == "DOCS_ONLY"
        else []
    )
    report = json.loads(path.read_text())
    assert report["status"] == ("PASS" if expected else "FAIL")
    assert report["identity_stable"] == (not drift)
    assert report["production_effects"] == "NOT_RUN"
    if docs_only:
        assert not output.exists()
    else:
        assert output.read_text() == (
            f"mode={mode if expected else 'FULL'}\nevidence={path}\n"
        )


def test_docs_gate_rejects_dirty_source(tmp_path, monkeypatch):
    monkeypatch.setattr(
        runner,
        "_git_state",
        lambda repo: {**_clean_source(), "porcelain": " M docs/a.md"},
    )
    monkeypatch.setattr(
        runner, "_ci_changes", lambda *a: pytest.fail("classified dirty source")
    )
    with pytest.raises(RuntimeError, match="clean worktree"):
        runner.verify_ci_changes(
            repo_root=tmp_path, evidence_root=tmp_path / "evidence", docs_only=True
        )


def test_ci_workflow_fast_route_full_fallback_and_slim_artifacts():
    repo = Path(runner.__file__).resolve().parent.parent
    workflow = (repo / ".github/workflows/checkpoint-source-gates.yml").read_text()
    assert runner._batch_workflow_is_reviewed(_historical_workflow_view(workflow))
    assert "workflow_dispatch:" in workflow
    assert "group: ${{ github.workflow }}-${{ github.ref }}" in workflow
    assert "cancel-in-progress: true" in workflow
    assert workflow.count("verify-batch @Checkpoints") == 2
    assert workflow.count('verify "${{ steps.final-route.outputs.checkpoint }}"') == 1
    assert workflow.count('verify "${{ needs.source-static.outputs.checkpoint }}"') == 1
    assert workflow.count("AI_TRADING_BOT_SOURCE_GATE_PHASE: static") == 2
    assert workflow.count("AI_TRADING_BOT_SOURCE_GATE_PHASE: tests") == 2
    assert "shard: [0, 1, 2, 3]" in workflow
    assert "resolve_hosted_source_gate_route(" in workflow
    assert "SOURCE_GATE_REPORT: ${{ steps.changes.outputs.evidence }}" in workflow
    assert (
        "  source-gates:\n"
        "    needs: [source-static, active-tests, active-coverage-from-full, "
        "full-tests, certification-tests, certification-full]\n"
        "    if: always()\n" in workflow
    )
    assert "decision['profile']" in workflow
    assert workflow.count("  certification-tests:\n") == 1
    assert ".\\scripts\\run_test_certification.py `" in workflow
    assert "CANONICAL_CERTIFICATION_WALL_SECONDS=" in workflow
    assert "- name: Require source gate success" in workflow
    assert workflow.index("classify-ci") < workflow.index(
        "Verify active checkpoint static authority"
    )
    assert (
        "- name: Validate docs-only range\n"
        "        if: steps.changes.outputs.mode == 'DOCS_ONLY'" in workflow
    )
    assert "-File .\\ops.ps1 verify-docs" in workflow
    assert workflow.count("/**/pytest-results.xml") == 2
    assert "!${{ runner.temp }}/ai-trading-bot-checkpoints/**/pytest/**" in workflow


@pytest.mark.parametrize(
    "mutation",
    [
        "duplicate",
        "comment",
        "exit",
        "rename",
        "reverse",
        "concurrency",
        "aggregator",
        "shards",
    ],
)
def test_batch_workflow_authority_rejects_incomplete_or_ambiguous_invocation(mutation):
    repo = Path(runner.__file__).resolve().parent.parent
    workflow = (repo / ".github/workflows/checkpoint-source-gates.yml").read_text()
    workflow = _historical_workflow_view(workflow)
    if mutation == "duplicate":
        workflow += "\nverify-batch @Checkpoints\n"
    elif mutation == "comment":
        workflow = workflow.replace(
            "    arch131-robinhood-review-paper",
            "    # arch131-robinhood-review-paper",
        )
    elif mutation == "exit":
        workflow = workflow.replace(
            "verify-batch @Checkpoints\n          exit $LASTEXITCODE",
            "verify-batch @Checkpoints\n          exit 0",
            1,
        )
    elif mutation == "rename":
        workflow = workflow.replace(
            "arch131-robinhood-review-paper", "missing-checkpoint"
        )
    elif mutation == "reverse":
        workflow = (
            workflow.replace("arch131-robinhood-review-paper", "TEMP")
            .replace("arch131-robinhood-mcp-schema", "arch131-robinhood-review-paper")
            .replace("TEMP", "arch131-robinhood-mcp-schema")
        )
    elif mutation == "concurrency":
        workflow = workflow.replace(
            "cancel-in-progress: true", "cancel-in-progress: false"
        )
    elif mutation == "aggregator":
        workflow = workflow.replace(
            "  source-gates:\n"
            "    needs: [source-static, active-tests, full-tests, "
            "certification-tests]\n"
            "    if: always()\n",
            "  source-gates:\n"
            "    needs: [source-static, active-tests, full-tests, "
            "certification-tests]\n"
            "    if: success()\n",
        )
    else:
        workflow = workflow.replace("shard: [0, 1, 2, 3]", "shard: [0, 1]")
    assert not runner._batch_workflow_is_reviewed(workflow)


@pytest.mark.parametrize("event_name", ["push", "pull_request"])
@pytest.mark.parametrize(
    "scenario", ["docs", "whitespace", "moved_source", "unavailable"]
)
def test_ci_change_gate_against_real_git_range(
    tmp_path, monkeypatch, event_name, scenario
):
    repo = tmp_path / "repository"
    repo.mkdir()

    def git(*args):
        result = subprocess.run(
            ("git", *args), cwd=repo, capture_output=True, text=True, check=True
        )
        return result.stdout.strip()

    git("init", "--quiet")
    git("config", "user.name", "CI test")
    git("config", "user.email", "ci-test@example.invalid")
    git("config", "core.autocrlf", "false")
    (repo / "docs").mkdir()
    (repo / "src").mkdir()
    (repo / "docs/a.md").write_text("before\n", encoding="utf-8", newline="\n")
    (repo / "src/source.py").write_text("source\n", encoding="utf-8", newline="\n")
    git("add", "docs/a.md", "src/source.py")
    git("commit", "--quiet", "-m", "base")
    base = git("rev-parse", "HEAD")
    if scenario == "moved_source":
        git("mv", "src/source.py", "docs/source.py")
    else:
        (repo / "docs/a.md").write_text(
            "after  \n" if scenario == "whitespace" else "after\n",
            encoding="utf-8",
            newline="\n",
        )
    git("add", "docs/a.md")
    git("commit", "--quiet", "-m", "change")
    _event(
        monkeypatch,
        tmp_path,
        "f" * 40 if scenario == "unavailable" else base,
        event_name,
    )
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    mode = runner._ci_changes(repo, git("rev-parse", "HEAD"))["mode"]
    assert mode == (
        "FULL" if scenario in {"moved_source", "unavailable"} else "DOCS_ONLY"
    )
    passed, path = runner.verify_ci_changes(
        repo_root=repo, evidence_root=tmp_path / "evidence", docs_only=True
    )
    assert passed == (scenario == "docs")
    report = json.loads(path.read_text())
    assert report["source_before"] == report["source_after"]
    assert report["identity_stable"] is True
    assert report["status"] == ("PASS" if passed else "FAIL")
    assert git("status", "--porcelain=v1", "--untracked-files=all") == ""


def test_r2a_workflow_scope_and_narrow_branch_trigger():
    repo = Path(runner.__file__).resolve().parent.parent
    workflow = (repo / ".github/workflows/checkpoint-source-gates.yml").read_text()
    branches = workflow.split("    branches:\n", 1)[1].split("  pull_request:", 1)[0]
    assert tuple(
        line.strip().removeprefix("- ").strip('"')
        for line in branches.splitlines()
        if line.strip()
    ) == (
        "develop",
        "feature/d10c-durable-wake-evidence",
        "feature/d10c-r8-terminal-halt",
        "feature/d10c-r8-incident-reconciliation",
        "feature/robinhood-*",
        "feature/research-*",
        "feature/test-suite-*",
    )
    for name in _EXPECTED_RETAINED_CHECKPOINTS:
        assert name not in workflow
        modified = workflow.replace(
            "  AI_TRADING_BOT_ACTIVE_CHECKPOINTS: >-\n",
            f"  AI_TRADING_BOT_ACTIVE_CHECKPOINTS: >-\n    {name}\n",
        )
        assert not runner._batch_workflow_is_reviewed(modified)


def test_runtime_admission_checkpoint_is_first_and_source_only():
    repo = Path(runner.__file__).resolve().parent.parent
    workflow = (repo / ".github/workflows/checkpoint-source-gates.yml").read_text()
    name = "arch133-robinhood-supervised-runtime-host-admission"
    assert runner.ACTIVE_CI_CHECKPOINTS[5] == name
    assert workflow.count(name) == 1
    assert runner._batch_workflow_is_reviewed(_historical_workflow_view(workflow))
    spec = runner._checkpoint_specs()[name]
    assert spec.preflight is spec.execute is spec.remote_head_env is None
    assert spec.tests == runner.SUPERVISED_RUNTIME_ADMISSION_TESTS
    assert spec.authority_check is runner._supervised_runtime_admission_authority_check


def test_installation_checkpoint_is_in_exact_ci_batch_and_has_no_effect_dispatch():
    repo = Path(runner.__file__).resolve().parent.parent
    workflow = (repo / ".github/workflows/checkpoint-source-gates.yml").read_text()
    name = "arch133-robinhood-supervised-release-installation"
    assert runner.ACTIVE_CI_CHECKPOINTS[7] == name
    assert workflow.count(f"              {name} `\n") == 1
    assert runner._batch_workflow_is_reviewed(_historical_workflow_view(workflow))
    spec = runner._checkpoint_specs()[name]
    assert spec.preflight is spec.execute is spec.remote_head_env is None
    assert spec.tests == runner.SUPERVISED_RELEASE_INSTALLATION_TESTS
    assert (
        spec.authority_check is runner._supervised_release_installation_authority_check
    )


@pytest.mark.parametrize(
    "old,new",
    [
        pytest.param(
            "if: needs.source-static.outputs.mode != 'DOCS_ONLY' && "
            "needs.source-static.outputs.route == 'ACTIVE'",
            "if: needs.source-static.outputs.mode != 'DOCS_ONLY'",
            id="active-route",
        ),
        pytest.param(
            "if: needs.source-static.outputs.mode != 'DOCS_ONLY' && "
            "needs.source-static.outputs.certification_profile == '' && "
            "needs.source-static.outputs.reuse_certification != 'true'",
            "if: needs.source-static.outputs.mode != 'DOCS_ONLY'",
            id="profile-skips-broad",
        ),
        pytest.param(
            "if: needs.source-static.outputs.mode != 'DOCS_ONLY' && "
            "needs.source-static.outputs.certification_profile != ''",
            "if: needs.source-static.outputs.mode != 'DOCS_ONLY'",
            id="profile-certification-condition",
        ),
        pytest.param(
            'elif [ "$ROUTE" = "ACTIVE" ] && [ -n "$CERT_PROFILE" ]; then\n'
            '            test "$ACTIVE_RESULT" = "success"\n'
            '            test "$FULL_RESULT" = "skipped"\n'
            '            test "$CERT_RESULT" = "success"',
            'elif [ "$ROUTE" = "ACTIVE" ] && [ -n "$CERT_PROFILE" ]; then\n'
            '            test "$ACTIVE_RESULT" = "success"\n'
            '            test "$FULL_RESULT" = "success"\n'
            '            test "$CERT_RESULT" = "skipped"',
            id="profile-aggregate",
        ),
        pytest.param(
            "AI_TRADING_BOT_SOURCE_GATE_SHARD_COUNT: 4",
            "AI_TRADING_BOT_SOURCE_GATE_SHARD_COUNT: 2",
            id="shard-count",
        ),
        pytest.param("shard: [0, 1, 2, 3]", "shard: [0, 1, 2, 3, 4]", id="matrix"),
        pytest.param("fail-fast: false", "fail-fast: true", id="fail-fast"),
        pytest.param(
            "- name: Enforce broad test hygiene budget\n        if: always()",
            "- name: Enforce broad test hygiene budget\n        if: success()",
            id="broad-hygiene-always",
        ),
        pytest.param(
            "if ($Seconds -ge 300)", "if ($Seconds -ge 600)", id="broad-hygiene-budget"
        ),
        pytest.param(
            "- name: Enforce canonical certification hygiene budget\n"
            "        if: always()",
            "- name: Enforce canonical certification hygiene budget\n"
            "        if: success()",
            id="cert-hygiene-always",
        ),
        pytest.param(
            "if ($Wall -ge 300)", "if ($Wall -ge 600)", id="cert-hygiene-budget"
        ),
        pytest.param(
            "CERT_RESULT: ${{ needs.certification-tests.result }}",
            "CERT_RESULT: success",
            id="cert-aggregate-binding",
        ),
        pytest.param("set -euo pipefail", "set +e", id="aggregate-fail-closed"),
    ],
)
def test_broad_push_policy_mutations_fail_closed(old, new):
    from scripts.distributed_full import predecessor_workflow

    repo = Path(runner.__file__).resolve().parents[1]
    workflow = (repo / ".github/workflows/checkpoint-source-gates.yml").read_text()
    workflow = runner._project_current_pm_sync_workflow_to_predecessor(workflow)
    workflow = predecessor_workflow(workflow)
    assert workflow.count(old) >= 1
    assert not runner._batch_workflow_is_reviewed(workflow.replace(old, new, 1))


def test_ci_certification_profile_mapping_is_explicit_and_bounded():
    assert runner.CI_CERTIFICATION_PROFILES == {
        runner.ARCH147_P6_NAME: "full",
        runner.ARCH147_PROTOTYPE_NAME: "full",
        runner.ARCH147_P5B_NAME: "full",
        runner.ARCH147_FILTERED_TREND_NAME: "full",
        runner.ARCH148_CHURN_NAME: "full",
        runner.ARCH148_INTRADAY_MOMENTUM_NAME: "full",
        runner.ARCH149_MONTHLY_DEFENSIVE_ROTATION_NAME: "full",
        runner.ARCH149_MONTHLY_DEFENSIVE_ROTATION_CONFIRMATION_NAME: "full",
        runner.ARCH150_INTRADAY_AI_NAME: "full",
        runner.ARCH150_D1_INTRADAY_DATA_CUSTODY_SOURCE_NAME: "full",
        runner.ARCH151_INTRADAY_WALKFORWARD_NAME: "full",
        runner.ARCH151_INTRADAY_WALKFORWARD_EVALUATOR_NAME: "full",
        runner.ARCH152_PM1_NAME: "full",
        runner.ARCH152_PM2D_B1_NAME: "full",
        runner.ARCH152_PM_PAR2_NAME: "full",
        runner.ARCH153_INTRADAY_HYBRID_DISCOVERY_NAME: "full",
        runner.AI_STRATEGY_DISCOVERY_FOUNDATION_NAME: "full",
        runner.AI_STRATEGY_DISCOVERY_G1_ENGINE_NAME: "full",
        runner.ARCH147_P5A_NAME: "full",
        runner.ARCH147_P4_NAME: "full",
        runner.ARCH147_NAME: "full",
        runner.ARCH146_PARTIAL_STATE_NAME: "full",
        runner.ARCH146_PRE_B2_NAME: "full",
        runner.ARCH146B1_NAME: "full",
        runner.READONLY_ADMISSION_NAME: "robinhood",
        runner.ARCH134_READONLY_DIAGNOSTIC_NAME: "robinhood",
        runner.ARCH134_READONLY_DIAGNOSTIC_R1_NAME: "robinhood",
        runner.ARCH134_READONLY_DIAGNOSTIC_R2_NAME: "robinhood",
        runner.ARCH134_READONLY_DIAGNOSTIC_R3_NAME: "robinhood",
        runner.ARCH146A_NAME: "full",
        runner.ARCH134_FRESH_NAME: "robinhood",
        runner.ARCH134_ACL_NAME: "robinhood",
        runner.ARCH134_D1S4_NAME: "robinhood",
        runner.ARCH134_R5_NAME: "robinhood",
        "arch134-f1r1-d1s3-successor-release-installation-operator": "robinhood",
        "arch134-f1r1-d1s2-successor-installed-readiness": "robinhood",
        "arch134-f1r1-d1s1-successor-soak-source": "robinhood",
        "arch134-f1-five-session-soak": "robinhood",
        "arch134-d1r8-d1-session-execution-consumer": "robinhood",
        "arch134-d1r7-d1-session-authorization": "robinhood",
        "arch134-d1r6-overnight-wake-arming": "robinhood",
        "arch134-d1r5-pre-market-wake-qualification": "robinhood",
        "arch134-alpaca-authentication-qualification": "robinhood",
        "arch134-armed-paper-mvp": "robinhood",
        "arch134-f1r1-b-host-qualification": "robinhood",
        "arch134-f1r1-c1-qualification-operator": "robinhood",
        "arch134-production-paper-runtime": "robinhood",
        "arch134-production-paper-runtime-acl": "robinhood",
    }
    assert (
        runner.resolve_ci_certification_profile("arch134-armed-paper-mvp")
        == "robinhood"
    )
    assert (
        runner.resolve_ci_certification_profile(
            "arch134-production-strategy-live-paper"
        )
        is None
    )
    assert runner.resolve_ci_certification_profile(None) is None


def test_arch151_route_is_in_the_current_active_workflow_projection():
    repo = Path(runner.__file__).resolve().parents[1]
    workflow = (repo / ".github/workflows/checkpoint-source-gates.yml").read_text(
        encoding="utf-8"
    )
    name = runner.ARCH151_INTRADAY_WALKFORWARD_NAME
    row = f"              {name} {chr(96)}\n"

    assert workflow.count(row) == 1
    assert name in runner.CURRENT_ACTIVE_CI_CHECKPOINTS
    assert runner.CURRENT_ACTIVE_CI_CHECKPOINTS.count(name) == 1
    assert runner._arch147_current_batch_workflow_is_reviewed(workflow)
    assert runner._arch147_batch_workflow_is_reviewed(workflow)


def test_arch152_pm1_route_is_in_the_current_active_workflow_projection():
    repo = Path(runner.__file__).resolve().parents[1]
    workflow = (repo / ".github/workflows/checkpoint-source-gates.yml").read_text(
        encoding="utf-8"
    )
    name = runner.ARCH152_PM1_NAME
    row = f"              {name} {chr(96)}\n"

    assert workflow.count(row) == 1
    assert name in runner.CURRENT_ACTIVE_CI_CHECKPOINTS
    assert runner.CURRENT_ACTIVE_CI_CHECKPOINTS.count(name) == 1
    assert runner.CI_CERTIFICATION_PROFILES[name] == "full"
    assert runner._arch147_current_batch_workflow_is_reviewed(workflow)
    assert runner._arch147_batch_workflow_is_reviewed(workflow)


def test_arch152_pm2d_b1_route_is_in_the_current_active_workflow_projection():
    repo = Path(runner.__file__).resolve().parents[1]
    workflow = (repo / ".github/workflows/checkpoint-source-gates.yml").read_text(
        encoding="utf-8"
    )
    name = runner.ARCH152_PM2D_B1_NAME
    row = f"              {name} {chr(96)}\n"

    assert workflow.count(row) == 1
    assert name in runner.CURRENT_ACTIVE_CI_CHECKPOINTS
    assert runner.CURRENT_ACTIVE_CI_CHECKPOINTS.count(name) == 1
    assert runner.CI_CERTIFICATION_PROFILES[name] == "full"
    selector = "runner.resolve_hosted_source_gate_route("
    assert workflow.count(selector) == 2
    assert workflow.index("id: reuse") < workflow.rindex(selector)
    assert "SOURCE_GATE_REPORT: ${{ steps.changes.outputs.evidence }}" in workflow
    assert runner._arch147_current_batch_workflow_is_reviewed(workflow)
    assert runner._arch147_batch_workflow_is_reviewed(workflow)
    assert not runner._arch147_current_batch_workflow_is_reviewed(
        workflow.replace(selector, "runner.unreviewed_changed_paths()", 1)
    )


@pytest.mark.parametrize(
    "old,new",
    [
        (
            "reuse_evidence_class: ${{ steps.reuse.outputs.reuse_evidence_class }}",
            "reuse_evidence_class: true",
        ),
        ("reuse_evidence=evidence", "reuse_evidence=None"),
        (
            'test "$REF" = "refs/heads/feature/robinhood-portfolio-manager-current"',
            'test "$REF" = "refs/heads/develop"',
        ),
        (
            'test "$MODE" != "DOCS_ONLY"',
            'test "$MODE" = "DOCS_ONLY"',
        ),
        (
            "steps.reuse.outputs.reuse_evidence_class == 'pm_feature_synchronization'",
            "steps.reuse.outputs.reuse_evidence_class == 'unreviewed'",
        ),
        (
            "needs.source-static.outputs.reuse_evidence_class != "
            "'pm_feature_synchronization'",
            "needs.source-static.outputs.reuse_evidence_class != 'unreviewed'",
        ),
    ],
)
def test_pm_sync_workflow_projection_rejects_unreviewed_dispatch_changes(old, new):
    root = Path(runner.__file__).resolve().parents[1]
    workflow = (root / ".github/workflows/checkpoint-source-gates.yml").read_text(
        encoding="utf-8"
    )
    assert workflow.count(old) >= 1
    assert not runner._arch147_current_batch_workflow_is_reviewed(
        workflow.replace(old, new, 1)
    )


def test_arch151_evaluator_successor_is_in_current_workflow_projection():
    repo = Path(runner.__file__).resolve().parents[1]
    workflow = (repo / ".github/workflows/checkpoint-source-gates.yml").read_text(
        encoding="utf-8"
    )
    name = runner.ARCH151_INTRADAY_WALKFORWARD_EVALUATOR_NAME
    row = f"              {name} {chr(96)}\n"

    assert workflow.count(row) == 1
    assert name in runner.CURRENT_ACTIVE_CI_CHECKPOINTS
    assert runner.CURRENT_ACTIVE_CI_CHECKPOINTS.count(name) == 1
    assert runner.CI_CERTIFICATION_PROFILES[name] == "full"
    assert runner._arch147_current_batch_workflow_is_reviewed(workflow)
    assert runner._arch147_batch_workflow_is_reviewed(workflow)


def test_reviewed_active_batch_digest_matches_single_canonical_tuple():
    tree = ast.parse(Path(runner.__file__).read_text(encoding="utf-8"))
    values = [
        node.value
        for node in tree.body
        if isinstance(node, ast.AnnAssign)
        and isinstance(node.target, ast.Name)
        and node.target.id == "ACTIVE_CI_CHECKPOINTS"
    ]
    assert len(values) == 1
    assert tuple(ast.literal_eval(values[0])) == runner.ACTIVE_CI_CHECKPOINTS
    assert len(runner.ACTIVE_CI_CHECKPOINTS) == 80
    assert len(set(runner.ACTIVE_CI_CHECKPOINTS)) == 80
    assert (
        hashlib.sha256(
            ast.dump(values[0], include_attributes=False).encode("utf-8")
        ).hexdigest()
        == runner.REVIEWED_ACTIVE_CI_CHECKPOINTS_SHA256
    )


@pytest.mark.parametrize(
    "name,digest",
    [
        (
            "ARCH134_ARMED_PAPER_SOURCE_PINS",
            "53dbbc49e50ecb94659b32e7280225be4cd16893b4d787a1f2aec3a960f5327b",
        ),
        (
            "ARCH134_ARMED_PAPER_IMPORTS",
            "44360941702468b9ff64ae7590925584dadfe918836585a463c509cfac7f53fc",
        ),
        (
            "ARCH134_PRODUCTION_PAPER_RUNTIME_SOURCE_PINS",
            "dae912a803d8907587ca1f75f6183e7492404713d78de28708c70305078f93a7",
        ),
        (
            "ARCH134_PRODUCTION_PAPER_RUNTIME_IMPORTS",
            "c1fa7ca10e3f5290d9ca5a59d2d37659482dae8cdc8a1039fb901df561cd4b44",
        ),
        (
            "ARCH134_RUNTIME_ACL_SOURCE_PINS",
            "d0afa4f6c071cb7a1883c3089b49eda97cd993100bcc17b5c9d3518dd91d9354",
        ),
        (
            "ARCH134_RUNTIME_ACL_IMPORTS",
            "a8649856d3e25f5edd33b5ce52cc7bb4349cd862985ef7e7e6dd84f0687c1263",
        ),
        (
            "ARCH134_RUNTIME_ACL_AST_PINS",
            "367c40b729e8f149ec4c0d2e63d8c9d18db51befb214e83a0e9d26d0c70d429b",
        ),
        (
            "ARCH134_ARMED_PAPER_SUCCESSOR_PIN_OVERRIDES",
            "e30e003129212123771fad4326f24862e074d982126a274f660bf2d31b5d6ba5",
        ),
        (
            "ARCH134_ARMED_PAPER_SUCCESSOR_IMPORT_OVERRIDES",
            "d0cb70147df26eb7e489f4009cb8144223f529bb1396619adbe0dcedc2930aff",
        ),
        (
            "ARCH134_PRODUCTION_PAPER_RUNTIME_SUCCESSOR_SOURCE_PINS",
            "339c6ca847760c421ae536585728c9deced55a7f769b592fb2d9019d2892ca6f",
        ),
        (
            "ARCH134_PRODUCTION_PAPER_RUNTIME_SUCCESSOR_IMPORTS",
            "8223c3f7ba506bfb3b69be5b9e59c0466faa4d31ec10ea54104a3f4cd0e80079",
        ),
    ],
)
def test_d1r1_frozen_predecessor_authority_material(name, digest):
    payload = json.dumps(
        getattr(runner, name), sort_keys=True, separators=(",", ":")
    ).encode()
    assert hashlib.sha256(payload).hexdigest() == digest


def test_d1r2_exact_successor_overlay_registration_and_frozen_refs(monkeypatch):
    armed = runner.ARCH134_ARMED_PAPER_RECOVERY_PIN_OVERRIDES
    assert set(armed) == {
        "src/trading_bot/review_paper/" + name
        for name in (
            "armed_session_store.py",
            "armed_session.py",
            "armed_session_host.py",
        )
    }
    assert set(runner.ARCH134_ARMED_PAPER_RECOVERY_IMPORT_OVERRIDES) == set(armed)
    assert all(
        value != runner.ARCH134_ARMED_PAPER_SOURCE_PINS[path]
        for path, value in armed.items()
    )
    successor = runner.ARCH134_PRODUCTION_PAPER_RUNTIME_RECOVERY_SOURCE_PINS
    diagnostic = "src/trading_bot/review_paper/armed_history_failure.py"
    assert set(successor) == set(
        runner.ARCH134_PRODUCTION_PAPER_RUNTIME_SOURCE_PINS
    ) | {diagnostic}
    for path, value in runner.ARCH134_PRODUCTION_PAPER_RUNTIME_SOURCE_PINS.items():
        if path not in armed and path not in {
            "src/trading_bot/review_paper/alpaca_strategy_history.py",
            "tests/review_paper/test_armed_production_paper_session.py",
            "tests/review_paper/test_production_paper_runtime.py",
            "tests/runtime/checkpoint_runner/test_ci.py",
            "tests/runtime/checkpoint_runner/test_core.py",
        }:
            assert successor[path] == value
    specs = runner._checkpoint_specs()
    assert (
        specs[runner.ARCH134_ARMED_PAPER_NAME].remote_branch
        == "feature/robinhood-production-paper-mvp"
    )
    assert (
        specs[runner.ARCH134_RUNTIME_ACL_NAME].remote_branch
        == "feature/robinhood-production-paper-runtime-acl"
    )
    spec = specs[runner.ARCH134_PRODUCTION_PAPER_RUNTIME_NAME]
    assert spec.remote_branch == "feature/robinhood-production-paper-history-recovery"
    assert spec.preflight is spec.execute is None
    assert (
        spec.authority_check is runner._arch134_production_paper_runtime_authority_check
    )
    assert spec.tests == runner.ARCH134_PRODUCTION_PAPER_RUNTIME_SUCCESSOR_TESTS
    assert (
        spec.ruff_paths == runner.ARCH134_PRODUCTION_PAPER_RUNTIME_SUCCESSOR_RUFF_PATHS
    )
    assert runner.resolve_ci_checkpoint(specs, spec.remote_branch, "push") == spec.name
    assert (
        runner.resolve_ci_checkpoint(
            specs, "feature/robinhood-production-paper-runtime", "push"
        )
        is None
    )
    assert runner.CI_CERTIFICATION_PROFILES[spec.name] == "robinhood"
    assert len(runner.ACTIVE_CI_CHECKPOINTS) == 80
    assert runner.ACTIVE_CI_CHECKPOINTS[-6:] == (
        runner.ARCH134_ARMED_PAPER_NAME,
        runner.ARCH134_PRODUCTION_STRATEGY_NAME,
        runner.ARCH134_PRODUCTION_STRATEGY_DECISION_NAME,
        runner.ARCH134_PRODUCTION_STRATEGY_LIVE_PAPER_NAME,
        runner.ARCH134_PRODUCTION_PAPER_RUNTIME_NAME,
        runner.ARCH134_RUNTIME_ACL_NAME,
    )
    assert (
        runner._arch146a_predecessor_active_digest()
        == runner.ARCH134_FRESH_ACTIVE_SHA256
    )
    root = Path(runner.__file__).resolve().parents[1]
    historical = runner._batch_workflow_is_reviewed
    monkeypatch.setattr(
        runner,
        "_batch_workflow_is_reviewed",
        lambda workflow: historical(_historical_workflow_view(workflow)),
    )
    original_blob = runner._git_blob_sha1
    historical_test_ci = "tests/runtime/checkpoint_runner/test_ci.py"
    historical_test_core = "tests/runtime/checkpoint_runner/test_core.py"
    historical_test_helpers = "tests/scripts/certification_runner/helpers.py"
    historical_test_profiles = "tests/scripts/certification_runner/test_profiles.py"
    historical_test_lanes = "tests/scripts/certification_runner/test_lanes.py"
    historical_test_runtime = "tests/review_paper/test_production_paper_runtime.py"
    historical_test_runtime_acl = (
        "tests/review_paper/test_production_paper_runtime_acl.py"
    )
    monkeypatch.setattr(
        runner,
        "_git_blob_sha1",
        lambda path: (
            runner.READONLY_BLOB_AFTER[historical_test_ci]
            if path == root / historical_test_ci
            else runner.READONLY_BLOB_AFTER[historical_test_core]
            if path == root / historical_test_core
            else "5370ea55565b5981d8fe85d7247c795f72ca3ff5"
            if path == root / historical_test_helpers
            else "d22e2f9fbf0c03c1e6be8aa157d4575e9a517ede"
            if path == root / historical_test_profiles
            else "6ef03c56497055a8edf7d2378c87c44d55800b53"
            if path == root / historical_test_lanes
            else "a48f763db9c6b7a8fd64d787a16c378cc5cbc6c4"
            if path == root / historical_test_runtime
            else "a77edf7dfdaa2e6932594ae77601203f975bbff2"
            if path == root / historical_test_runtime_acl
            else original_blob(path)
        ),
    )
    for check in (
        runner._arch134_armed_paper_authority_check,
        runner._arch134_production_paper_runtime_authority_check,
        runner._arch134_runtime_acl_authority_check,
    ):
        assert check(root) == ()
    for branch, head, tree in [
        (
            "feature/robinhood-production-paper-runtime",
            "6bf8753b0cc8950ae27b32b6858b64d454c512f0",
            "ce3feb2ac48e7aebc23970142aafed5059c447e7",
        ),
        (
            "feature/robinhood-production-paper-runtime-acl",
            "2f122958366d1db282fea51abbd461b83fa893d9",
            "c3fb82add37bdbea12ebad9836ca10000b924fe1",
        ),
    ]:
        # Verify retained refs when a CI checkout includes the frozen branches.
        ref = "refs/remotes/origin/" + branch
        present = subprocess.run(
            ["git", "-C", str(root), "show-ref", "--verify", "--quiet", ref],
            capture_output=True,
        )
        if present.returncode == 0:
            assert runner._git_output(root, "rev-parse", ref) == head
            assert runner._git_output(root, "rev-parse", ref + "^{tree}") == tree


@pytest.mark.parametrize(
    "which",
    [
        "armed_pin",
        "armed_import",
        "runtime_pin",
        "runtime_import",
        "new_pin",
        "unreviewed_armed",
        "unreviewed_runtime",
    ],
)
def test_d1r2_successor_authority_drift_fails_closed(monkeypatch, which):
    root = Path(runner.__file__).resolve().parents[1]
    path = "src/trading_bot/review_paper/armed_session.py"
    if which in {"armed_pin", "unreviewed_armed"}:
        values = dict(runner.ARCH134_ARMED_PAPER_RECOVERY_PIN_OVERRIDES)
        values[
            path
            if which == "armed_pin"
            else "src/trading_bot/review_paper/production_paper_runtime.py"
        ] = "0" * 40
        monkeypatch.setattr(
            runner, "ARCH134_ARMED_PAPER_RECOVERY_PIN_OVERRIDES", values
        )
    elif which == "armed_import":
        values = dict(runner.ARCH134_ARMED_PAPER_RECOVERY_IMPORT_OVERRIDES)
        values[path] = (*values[path], "unreviewed")
        monkeypatch.setattr(
            runner, "ARCH134_ARMED_PAPER_RECOVERY_IMPORT_OVERRIDES", values
        )
    elif which in {"runtime_pin", "new_pin", "unreviewed_runtime"}:
        values = dict(runner.ARCH134_PRODUCTION_PAPER_RUNTIME_RECOVERY_SOURCE_PINS)
        target = (
            "src/trading_bot/review_paper/armed_history_failure.py"
            if which == "new_pin"
            else "src/trading_bot/review_paper/production_paper_runtime.py"
            if which == "unreviewed_runtime"
            else path
        )
        values[target] = "0" * 40
        monkeypatch.setattr(
            runner, "ARCH134_PRODUCTION_PAPER_RUNTIME_RECOVERY_SOURCE_PINS", values
        )
    else:
        values = dict(runner.ARCH134_PRODUCTION_PAPER_RUNTIME_RECOVERY_IMPORTS)
        values[path] = (*values[path], "unreviewed")
        monkeypatch.setattr(
            runner, "ARCH134_PRODUCTION_PAPER_RUNTIME_RECOVERY_IMPORTS", values
        )
    assert runner._arch134_production_paper_runtime_authority_check(root)


def test_arch146a_registration_and_additive_successor_authority(monkeypatch):
    root = Path(runner.__file__).resolve().parents[1]
    spec = runner._checkpoint_specs()[runner.ARCH146A_NAME]
    assert spec.remote_branch == runner.ARCH146A_BRANCH
    assert spec.preflight is spec.execute is spec.remote_head_env is None
    assert (
        runner.resolve_ci_checkpoint(
            runner._checkpoint_specs(), spec.remote_branch, "push"
        )
        == spec.name
    )
    assert runner.resolve_ci_certification_profile(spec.name) == "full"
    assert "tests/experiments/test_historical_research_dataset.py" in spec.tests
    # Architecture 146-A remains a strict historical contract check.  Its
    # aggregate success predicate is intentionally not a current-topology
    # assertion now that Architecture 147 owns the current research route.
    assert runner._arch134_r5_authority_check(root) == ()
    assert (
        runner._arch146a_predecessor_active_inventory()
        == runner.ACTIVE_CI_CHECKPOINTS[2:]
    )
    assert (
        runner._arch146a_predecessor_active_digest()
        == runner.ARCH134_FRESH_ACTIVE_SHA256
    )
    for key, pin in runner.ARCH146A_AST_PREDECESSORS.items():
        expected = runner.ARCH132_R3M_C3_AST_PINS.get(
            key, runner.ARCH146A_AST_PINS[key]
        )
        assert runner._arch146a_overlay(key, pin, ast_pin=True) == expected
        with pytest.raises(ValueError, match="predecessor"):
            runner._arch146a_overlay(key, "0" * 64, ast_pin=True)


def test_arch146a_successor_maps_fail_closed(monkeypatch):
    monkeypatch.setattr(runner, "ARCH146A_MAPS_SHA256", "0" * 64)
    with pytest.raises(ValueError, match="map"):
        runner._arch146a_maps()
    root = Path(runner.__file__).resolve().parents[1]
    assert runner._arch146a_authority_check(root)


def test_arch146a_source_mutation_is_rejected(tmp_path):
    root = Path(runner.__file__).resolve().parents[1]
    for relative in runner.ARCH146A_SOURCE_PINS:
        target = tmp_path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            (root / relative).read_text(encoding="utf-8") + "\n# mutation\n"
        )
    target = tmp_path / "scripts/checkpoint_runner.py"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        (root / "scripts/checkpoint_runner.py").read_text(encoding="utf-8")
    )
    assert runner._arch146a_authority_check(tmp_path)


def test_arch146a_c1_full_dependency_is_declared_conditional_and_fail_closed():
    import tomllib

    root = Path(runner.__file__).resolve().parents[1]
    config = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    (requirement,) = config["project"]["optional-dependencies"]["optimization-cpu"]
    workflow = (root / ".github/workflows/checkpoint-source-gates.yml").read_text(
        encoding="utf-8"
    )
    step = workflow.split("      - name: Install FULL optimizer dependency\n", 1)[
        1
    ].split("      - name: Run canonical certification profile\n", 1)[0]
    assert "if: needs.source-static.outputs.certification_profile == 'full'" in step
    # CI fixes the fixture-producing backend version inside the supported range.
    assert requirement == "scipy>=1.17,<1.19"
    assert (
        "python -m pip install --disable-pip-version-check "
        '"numpy==2.5.1" "scipy==1.18.0"' in step
    )
    assert "if ($LASTEXITCODE -ne 0)" in step
    assert "python -m pip check\n          exit $LASTEXITCODE" in step
    assert runner._batch_workflow_is_reviewed(_historical_workflow_view(workflow))


def test_arch146a_c1_exact_successors_and_frozen_failed_maps(monkeypatch):
    root = Path(runner.__file__).resolve().parents[1]
    runner._arch146a_maps()
    runner._arch146a_c1_maps()
    assert runner._arch132_r3n_c1_arch146a_c2_authority_check(root) == ()
    for ast_pin, before, after in (
        (True, runner.ARCH146A_C1_AST_PREDECESSORS, runner.ARCH146A_C1_AST_PINS),
        (False, runner.ARCH146A_C1_BLOB_PREDECESSORS, runner.ARCH146A_C1_BLOB_PINS),
    ):
        for key, pin in before.items():
            assert runner._arch146a_c1_pin(
                key, pin, ast_pin=ast_pin
            ) == runner._arch146a_c2_pin(key, after[key], ast_pin=ast_pin)
            assert runner._arch146a_c1_pin(
                key, after[key], ast_pin=ast_pin
            ) == runner._arch146a_c2_pin(key, after[key], ast_pin=ast_pin)
            with pytest.raises(ValueError, match="C1 wrong exact predecessor"):
                runner._arch146a_c1_pin(key, "0" * len(pin), ast_pin=ast_pin)


def test_arch146a_c1_missing_successor_map_fails_closed(monkeypatch):
    root = Path(runner.__file__).resolve().parents[1]
    monkeypatch.setattr(runner, "ARCH146A_C1_AST_PINS", {})
    with pytest.raises(ValueError, match="C1 exact successor maps"):
        runner._arch146a_c1_maps()
    assert runner._arch146a_authority_check(root)


def test_arch146a_c2_solver_pin_matches_accepted_fixture_provenance():
    import re

    root = Path(runner.__file__).resolve().parents[1]
    fixture = root / "tests/fixtures/cli/historical-experiment-audit-v3-compact.json"
    identities = set(
        re.findall(r"scipy-highs-[0-9.]+", fixture.read_text(encoding="utf-8"))
    )
    assert identities == {"scipy-highs-1.18.0"}
    workflow = (root / ".github/workflows/checkpoint-source-gates.yml").read_text(
        encoding="utf-8"
    )
    assert '"numpy==2.5.1" "scipy==1.18.0"' in workflow


def test_arch146a_c2_maps_and_wrong_predecessors_fail_closed(monkeypatch):
    root = Path(runner.__file__).resolve().parents[1]
    assert runner._arch146a_c2_authority_check(root) == ()
    for ast_pin, before, after in (
        (True, runner.ARCH146A_C2_AST_PREDECESSORS, runner.ARCH146A_C2_AST_PINS),
        (False, runner.ARCH146A_C2_BLOB_PREDECESSORS, runner.ARCH146A_C2_BLOB_PINS),
    ):
        for key, pin in before.items():
            assert runner._arch146a_c2_pin(
                key, pin, ast_pin=ast_pin
            ) == runner._arch132_r3m_pin(key, after[key], ast_pin=ast_pin)
            with pytest.raises(ValueError, match="C2 wrong exact predecessor"):
                runner._arch146a_c2_pin(key, "0" * len(pin), ast_pin=ast_pin)
    monkeypatch.setattr(runner, "ARCH146A_C2_BLOB_PINS", {})
    with pytest.raises(ValueError, match="C2 exact successor maps"):
        runner._arch146a_c2_maps()
    assert runner._arch146a_authority_check(root)


# R3M provenance fixtures are synthetic GitHub responses, with no live API dependency.
def _reuse_fixture(profile="full"):
    checkpoint = (
        runner.ARCH146A_NAME if profile == "full" else runner.ARCH134_FRESH_NAME
    )
    branch = runner._checkpoint_specs()[checkpoint].remote_branch
    head, tree, repository_id = "a" * 40, "b" * 40, 123
    repo = {"full_name": "callmedraken/ai-trading-bot", "id": repository_id}
    workflow = {
        "id": 456,
        "name": "Checkpoint Source Gates",
        "path": ".github/workflows/checkpoint-source-gates.yml",
        "state": "active",
    }
    run = {
        "id": 100,
        "run_attempt": 1,
        "repository": repo,
        "head_repository": repo,
        "name": workflow["name"],
        "workflow_id": workflow["id"],
        "path": workflow["path"],
        "head_sha": head,
        "head_branch": branch,
        "event": "push",
        "status": "completed",
        "conclusion": "success",
    }
    required = {
        "source-static": [
            "Resolve source gate route",
            "Verify active checkpoint static authority",
        ],
        "active-tests": ["Verify active checkpoint tests"],
        f"certification-tests ({checkpoint} / {profile})": [
            "Run canonical certification profile",
            "Enforce canonical certification hygiene budget",
        ],
        "full-tests": [],
        "source-gates": ["Require source gate success"],
    }
    jobs = [
        {
            "name": name,
            "run_id": 100,
            "run_attempt": 1,
            "head_sha": head,
            "status": "completed",
            "conclusion": "skipped" if name == "full-tests" else "success",
            "steps": (
                []
                if name == "full-tests"
                else [
                    {
                        "name": step,
                        "status": "completed",
                        "conclusion": "success",
                    }
                    for step in steps
                ]
            ),
        }
        for name, steps in required.items()
    ]
    prefix = "repos/callmedraken/ai-trading-bot"
    runs_path = (
        f"{prefix}/actions/workflows/456/runs?head_sha={head}&event=push&per_page=100"
    )
    jobs_path = f"{prefix}/actions/runs/100/attempts/1/jobs?per_page=100"
    responses = {
        prefix: repo,
        f"{prefix}/actions/workflows/checkpoint-source-gates.yml": workflow,
        f"{prefix}/git/commits/{head}": {"sha": head, "tree": {"sha": tree}},
        f"{prefix}/git/ref/heads/develop": {
            "ref": "refs/heads/develop",
            "object": {"type": "commit", "sha": head},
        },
        runs_path: {"total_count": 1, "workflow_runs": [run]},
        f"{prefix}/actions/runs/100": dict(run),
        jobs_path: {"total_count": len(jobs), "jobs": jobs},
    }
    args = dict(
        head=head,
        tree=tree,
        current_run_id=200,
        repository_id=repository_id,
        lookup=responses.__getitem__,
    )
    return args, responses, run, jobs, runs_path, jobs_path


REAL_738_FIXTURE = (
    Path(__file__).resolve().parents[2] / "fixtures/ci/arch134-readonly-real-738.json"
)


def _real_738_reuse_fixture():
    fixture = json.loads(REAL_738_FIXTURE.read_text(encoding="utf-8"))
    repository = fixture["repository"]
    workflow = fixture["workflow"]
    run = {
        **fixture["run"],
        "repository": repository,
        "head_repository": repository,
    }
    jobs = fixture["jobs"]
    prefix = "repos/callmedraken/ai-trading-bot"
    head = fixture["commit"]["sha"]
    runs_path = (
        f"{prefix}/actions/workflows/{workflow['id']}/runs"
        f"?head_sha={head}&event=push&per_page=100"
    )
    jobs_path = (
        f"{prefix}/actions/runs/{run['id']}/attempts/{run['run_attempt']}"
        "/jobs?per_page=100"
    )
    responses = {
        prefix: repository,
        f"{prefix}/actions/workflows/checkpoint-source-gates.yml": workflow,
        f"{prefix}/git/commits/{head}": {
            "sha": fixture["commit"]["sha"],
            "tree": {"sha": fixture["commit"]["tree"]},
        },
        f"{prefix}/git/ref/heads/develop": fixture["develop"],
        runs_path: {
            "total_count": 1,
            "workflow_runs": [run],
        },
        f"{prefix}/actions/runs/{run['id']}": dict(run),
        jobs_path: {"total_count": len(jobs), "jobs": jobs},
    }
    return (
        {
            "head": head,
            "tree": fixture["commit"]["tree"],
            "current_run_id": run["id"] + 1,
            "repository_id": repository["id"],
            "lookup": responses.__getitem__,
        },
        responses,
        run,
        jobs,
        runs_path,
        jobs_path,
    )


def test_r3n_real_738_mapped_robinhood_metadata_is_reusable():
    args, _, _, jobs, _, _ = _real_738_reuse_fixture()
    result = runner._PRE_DISTRIBUTED_FIND_REUSABLE(runner._checkpoint_specs(), **args)
    assert result["reuse"] is True
    assert result["reason"] == "exact_feature_certification"
    assert result["profile"] == "robinhood"
    assert result["run_id"] == 40288823461
    assert result["run_attempt"] == 1
    assert {job["name"] for job in jobs} == {
        "source-static",
        "active-tests",
        (
            "certification-tests (arch134-fresh-successor-readonly-deployment-"
            "admission / robinhood)"
        ),
        "full-tests",
        "source-gates",
    }


@pytest.mark.parametrize(
    "mutation",
    [
        "attempt_two",
        "repository",
        "workflow",
        "event",
        "sha",
        "tree",
        "checkpoint",
        "profile",
        "certification_job",
        "active_missing",
        "active_failed",
        "run_step_missing",
        "run_step_failed",
        "hygiene_missing",
        "hygiene_failed",
        "full_executed",
        "duplicate",
        "truncated",
    ],
)
def test_r3n_real_738_mapped_metadata_mutations_fallback(mutation):
    from copy import deepcopy

    args, responses, run, jobs, runs_path, _ = _real_738_reuse_fixture()
    detail = responses["repos/callmedraken/ai-trading-bot/actions/runs/40288823461"]
    certification = next(
        job for job in jobs if job["name"].startswith("certification-tests")
    )
    if mutation == "attempt_two":
        run["run_attempt"] = detail["run_attempt"] = 2
    elif mutation == "repository":
        run["repository"] = detail["repository"] = {"id": 9, "full_name": "wrong/repo"}
    elif mutation == "workflow":
        run["workflow_id"] = detail["workflow_id"] = 9
    elif mutation == "event":
        run["event"] = detail["event"] = "workflow_dispatch"
    elif mutation == "sha":
        run["head_sha"] = detail["head_sha"] = "c" * 40
    elif mutation == "tree":
        responses["repos/callmedraken/ai-trading-bot/git/commits/" + args["head"]][
            "tree"
        ]["sha"] = "c" * 40
    elif mutation == "checkpoint":
        branch = runner._checkpoint_specs()[runner.ARCH146A_NAME].remote_branch
        run["head_branch"] = detail["head_branch"] = branch
    elif mutation == "profile":
        certification["name"] = certification["name"].replace("robinhood", "full")
    elif mutation == "certification_job":
        certification["name"] = "certification-tests (wrong / robinhood)"
    elif mutation == "active_missing":
        jobs.remove(next(job for job in jobs if job["name"] == "active-tests"))
        responses[runs_path]["total_count"] = len(jobs)
    elif mutation == "active_failed":
        next(job for job in jobs if job["name"] == "active-tests")["conclusion"] = (
            "failure"
        )
    elif mutation.startswith("run_step"):
        steps = certification["steps"]
        step = next(
            step
            for step in steps
            if step["name"] == "Run canonical certification profile"
        )
        if mutation == "run_step_missing":
            steps.remove(step)
        else:
            step["conclusion"] = "failure"
    elif mutation.startswith("hygiene"):
        steps = certification["steps"]
        step = next(
            step
            for step in steps
            if step["name"] == "Enforce canonical certification hygiene budget"
        )
        if mutation == "hygiene_missing":
            steps.remove(step)
        else:
            step["conclusion"] = "failure"
    elif mutation == "full_executed":
        full = next(job for job in jobs if job["name"] == "full-tests")
        full["conclusion"] = "success"
    elif mutation == "duplicate":
        responses[runs_path]["workflow_runs"].append(deepcopy(run))
        responses[runs_path]["total_count"] = 2
    else:
        responses[runs_path] = {"workflow_runs": "truncated"}
    result = runner._PRE_DISTRIBUTED_FIND_REUSABLE(runner._checkpoint_specs(), **args)
    assert result["reuse"] is False


def _broad_reuse_fixture(*, registered=False):
    args, responses, run, jobs, runs_path, jobs_path = _reuse_fixture()
    if registered:
        checkpoint = runner.ARCH144C_NAME
        branch = runner._checkpoint_specs()[checkpoint].remote_branch
        assert branch is not None
        assert (
            runner.resolve_ci_checkpoint(runner._checkpoint_specs(), branch, "push")
            == checkpoint
        )
        assert runner.resolve_ci_certification_profile(checkpoint) is None
    else:
        branch = "feature/test-suite-arch132-r3n-unregistered"
    run["head_branch"] = branch
    responses["repos/callmedraken/ai-trading-bot/actions/runs/100"]["head_branch"] = (
        branch
    )
    broad_steps = {
        "source-static": (
            "Resolve source gate route",
            "Prove exact develop certification reuse",
            (
                "Verify active checkpoint static authority"
                if registered
                else "Verify full batch static authority"
            ),
        ),
        "active-tests": (("Verify active checkpoint tests",) if registered else ()),
        **{
            f"full-tests ({index})": (
                "Record broad test shard start",
                "Verify full batch test shard",
                "Enforce broad test hygiene budget",
            )
            for index in range(4)
        },
        runner.REVIEWED_SKIPPED_CERTIFICATION_JOB: (),
        "source-gates": ("Require source gate success",),
    }
    jobs[:] = [
        {
            "name": name,
            "run_id": 100,
            "run_attempt": 1,
            "head_sha": args["head"],
            "status": "completed",
            "conclusion": (
                "skipped"
                if name == runner.REVIEWED_SKIPPED_CERTIFICATION_JOB
                or (name == "active-tests" and not registered)
                else "success"
            ),
            "steps": (
                [
                    {"name": step, "status": "completed", "conclusion": "success"}
                    for step in step_names
                ]
                if step_names
                else None
            ),
        }
        for name, step_names in broad_steps.items()
    ]
    responses[jobs_path]["total_count"] = len(jobs)
    return args, responses, run, jobs, runs_path, jobs_path


@pytest.mark.parametrize("registered", [False, True])
def test_r3n_c4_broad_jobs_match_reviewed_732_topology(registered):
    args, _, _, jobs, _, _ = _broad_reuse_fixture(registered=registered)
    # Independent literal from #732, not a name copied from the implementation.
    certification = (
        "certification-tests (${{ needs.source-static.outputs.checkpoint }} / "
        "${{ needs.source-static.outputs.certification_profile }})"
    )
    expected = {
        "source-static": "success",
        **{f"full-tests ({index})": "success" for index in range(4)},
        certification: "skipped",
        "active-tests": "success" if registered else "skipped",
        "source-gates": "success",
    }
    assert {job["name"]: job["conclusion"] for job in jobs} == expected
    assert all(job["status"] == "completed" for job in jobs)
    assert runner.REVIEWED_SKIPPED_CERTIFICATION_JOB == certification
    root = Path(runner.__file__).resolve().parents[1]
    workflow = (root / ".github/workflows/checkpoint-source-gates.yml").read_text(
        encoding="utf-8"
    )
    assert runner._batch_workflow_is_reviewed(_historical_workflow_view(workflow))
    assert workflow.count(f"    name: {certification}\n") == 1
    assert (
        runner._PRE_DISTRIBUTED_FIND_REUSABLE(runner._checkpoint_specs(), **args)[
            "reuse"
        ]
        is True
    )


@pytest.mark.parametrize("registered", [False, True])
@pytest.mark.parametrize(
    "mutation", ["empty_name", "missing", "duplicate", "running", "success", "failure"]
)
def test_r3n_c4_skipped_certification_identity_is_exact(registered, mutation):
    from copy import deepcopy

    args, responses, _, jobs, _, jobs_path = _broad_reuse_fixture(registered=registered)
    certification = next(
        job for job in jobs if job["name"] == runner.REVIEWED_SKIPPED_CERTIFICATION_JOB
    )
    if mutation == "empty_name":
        certification["name"] = "certification-tests ( / )"
    elif mutation == "missing":
        jobs.remove(certification)
    elif mutation == "duplicate":
        jobs.append(deepcopy(certification))
    elif mutation == "running":
        certification.update(status="in_progress", conclusion=None)
    else:
        certification["conclusion"] = mutation
    responses[jobs_path]["total_count"] = len(jobs)
    assert (
        runner._PRE_DISTRIBUTED_FIND_REUSABLE(runner._checkpoint_specs(), **args)[
            "reuse"
        ]
        is False
    )


@pytest.mark.parametrize("registered", [False, True])
def test_r3n_c4_coherent_broad_attempt_two_is_not_reusable(registered):
    args, responses, run, jobs, _, jobs_path = _broad_reuse_fixture(
        registered=registered
    )
    run["run_attempt"] = 2
    responses["repos/callmedraken/ai-trading-bot/actions/runs/100"]["run_attempt"] = 2
    for job in jobs:
        job["run_attempt"] = 2
    responses[jobs_path.replace("/attempts/1/", "/attempts/2/")] = responses.pop(
        jobs_path
    )
    assert (
        runner._PRE_DISTRIBUTED_FIND_REUSABLE(runner._checkpoint_specs(), **args)[
            "reuse"
        ]
        is False
    )


def test_current_integration_policy_avoids_routine_pr_but_keeps_pr_protection():
    root = Path(__file__).resolve().parents[3]
    workflow = (root / ".github/workflows/checkpoint-source-gates.yml").read_text()
    guidance = (root / "docs/AI_DEVELOPMENT_WORKFLOW.md").read_text()
    policy = guidance.split(
        "### Exact-SHA fast-forward integration and PR non-duplication\n", 1
    )[1].split("\n### ", 1)[0]
    assert "  pull_request:\n" in workflow
    for requirement in (
        "exact expected old develop HEAD/tree",
        "no intervening develop change",
        "git merge --ff-only <accepted-feature-SHA>",
        "git push origin develop",
        "Resulting remote develop HEAD must equal the exact accepted feature",
        "tree must equal the accepted feature tree",
        "does not create a PR",
        "PR merge commit is fallback-only",
        "Keep `pull_request` workflow support and protection",
        "does not\ngrant Codex integration authority",
    ):
        assert requirement in policy
    assert "rebase, squash,\namend, force, rewrite the feature SHA" in policy


def test_docs_only_general_admission_regression(monkeypatch):
    root, context = _r3n_admission_fixture(monkeypatch)
    context["changed"] = ("docs/example.md",)
    assert runner.classify_changed_paths(["docs/example.md"]) == "DOCS_ONLY"
    assert runner._arch132_r3n_admission_authority_check(root) == ()


def test_r3n_prepublication_admission_contract():
    parser = runner._parser(runner._checkpoint_specs())
    args = parser.parse_args(["admit"])
    assert args.command == "admit"
    assert runner.REVIEWED_FEATURE_BRANCH_PREFIXES == (
        "feature/robinhood-",
        "feature/research-",
        "feature/test-suite-",
    )
    assert runner.SOURCE_REPOSITORY == "callmedraken/ai-trading-bot"
    assert runner.ARCH132_R3N_ADMISSION_TESTS == (
        "tests/runtime/checkpoint_runner/test_source_authority.py",
        "tests/runtime/checkpoint_runner/test_ci.py",
        "tests/scripts/certification_runner/test_profiles.py",
        "tests/scripts/certification_runner/test_lanes.py",
    )


@pytest.mark.parametrize(
    "changed_path",
    (
        "scripts/checkpoint_runner.py",
        "scripts/develop_reuse_successor.py",
        ".github/workflows/checkpoint-source-gates.yml",
        "scripts/run_test_certification.py",
        "scripts/source_authority.py",
    ),
)
def test_prepublication_infrastructure_changes_require_core_registry_tests(
    changed_path,
):
    core = "tests/runtime/checkpoint_runner/test_core.py"
    assert core in runner.PREPUBLICATION_INFRASTRUCTURE_COHERENCE_TESTS
    selected = runner._prepublication_admission_tests((changed_path,))
    assert selected.count(core) == 1
    assert core not in runner._prepublication_admission_tests(("src/example.py",))


def test_prepublication_admission_selects_infrastructure_coherence_tests(
    monkeypatch, tmp_path
):
    base_tests = runner.ARCH132_R3N_ADMISSION_TESTS
    coherence_tests = runner.PREPUBLICATION_INFRASTRUCTURE_COHERENCE_TESTS
    expected = tuple(dict.fromkeys((*base_tests, *coherence_tests)))
    expected_arch147 = tuple(
        dict.fromkeys((*expected, *runner.ARCH147_PROTOTYPE_TESTS))
    )
    expected_b1 = tuple(
        dict.fromkeys(
            (
                *runner.ARCH132_R3N_ADMISSION_TESTS,
                *runner.ARCH152_PM2D_B1_TEST_PATHS,
            )
        )
    )
    expected_b1_infrastructure = tuple(
        dict.fromkeys(
            (
                *runner.ARCH132_R3N_ADMISSION_TESTS,
                *runner.PREPUBLICATION_INFRASTRUCTURE_COHERENCE_TESTS,
                *runner.ARCH152_PM2D_B1_TEST_PATHS,
                *runner.ARCH147_PROTOTYPE_TESTS,
            )
        )
    )
    expected_all = expected_b1_infrastructure
    assert runner._prepublication_admission_tests(("src/example.py",)) == base_tests
    assert (
        runner._prepublication_admission_tests(("docs/PROJECT_STATUS.md",))
        == base_tests
    )

    required_paths = (
        ".github/workflows/checkpoint-source-gates.yml",
        "pyproject.toml",
        "scripts/checkpoint_runner.py",
        "scripts/develop_reuse_successor.py",
        "scripts/run_test_certification.py",
        "scripts/source_authority.py",
        "scripts/current_source_authority.py",
        "scripts/distributed_full.py",
        "tests/runtime/checkpoint_runner/test_source_authority.py",
        "tests/runtime/checkpoint_runner/test_ci.py",
        "tests/scripts/certification_runner/test_profiles.py",
        "tests/scripts/certification_runner/test_lanes.py",
        ("tests/review_paper/test_arch134_readonly_deployment_admission_diagnostic.py"),
        ("tests/experiments/test_research_strategy_production_compatibility.py"),
        "docs/AI_DEVELOPMENT_WORKFLOW.md",
    )
    for path in required_paths:
        selected = runner._prepublication_admission_tests((path,))
        expected_for_path = (
            expected_arch147
            if runner._prepublication_requires_arch147_prototype((path,))
            else expected
        )
        assert selected == expected_for_path
        # The real Windows native regression below belongs to this required
        # module, so workflow/generator edits cannot omit it from admission.
        assert "tests/runtime/checkpoint_runner/test_ci.py" in selected
        if path == "scripts/develop_reuse_successor.py":
            assert (
                "tests/runtime/checkpoint_runner/test_develop_reuse_successor.py"
                in selected
            )

    for path in (
        *runner.ARCH152_PM2D_B1_SOURCE_PATHS,
        *runner.ARCH152_PM2D_B1_TEST_PATHS,
    ):
        selected = runner._prepublication_admission_tests((path,))
        assert selected == expected_b1
        for b1_test in runner.ARCH152_PM2D_B1_TEST_PATHS:
            assert selected.count(b1_test) == 1

    expected_par2 = tuple(
        dict.fromkeys(
            (
                *runner.ARCH132_R3N_ADMISSION_TESTS,
                "tests/runtime/checkpoint_runner/test_arch152_pm_par2.py",
                *runner.ARCH152_PM_PAR2_TEST_PATHS,
            )
        )
    )
    assert set(runner.ARCH152_PM1_TESTS) <= set(runner.ARCH152_PM_PAR2_TESTS)
    assert set(runner.ARCH152_PM2D_B1_TESTS) <= set(runner.ARCH152_PM_PAR2_TESTS)
    assert set(runner.ARCH152_PM_PAR2_TEST_PATHS) <= set(runner.ARCH152_PM_PAR2_TESTS)
    assert len(runner.ARCH152_PM_PAR2_TESTS) == len(set(runner.ARCH152_PM_PAR2_TESTS))
    for path in runner.ARCH152_PM_PAR2_UNIQUE_PATHS:
        selected = runner._prepublication_admission_tests((path,))
        assert selected == expected_par2
        assert (
            selected.count("tests/runtime/checkpoint_runner/test_arch152_pm_par2.py")
            == 1
        )
        for par2_test in runner.ARCH152_PM_PAR2_TEST_PATHS:
            assert selected.count(par2_test) == 1

    combined = runner._prepublication_admission_tests(
        (
            "scripts/checkpoint_runner.py",
            runner.ARCH152_PM2D_B1_SOURCE_PATHS[0],
            runner.ARCH147_PROTOTYPE_TESTS[0],
        )
    )
    assert combined == expected_all

    source = runner.PrepublicationSource(
        candidate={"head": "a" * 40, "tree": "b" * 40},
        base_head="c" * 40,
        base_tree="d" * 40,
        changed_paths=("scripts/checkpoint_runner.py",),
        mode="FULL",
        failures=(),
    )
    monkeypatch.setattr(runner, "_source_gate_phase", lambda: "all")
    monkeypatch.setattr(runner, "_source_gate_shard", lambda: None)
    monkeypatch.setattr(runner, "_prepublication_source", lambda _: source)
    # Admission selection is the behavior under test.  The installed local
    # Ruff may differ from the CI-pinned version, so keep this unit test
    # independent of that environment detail.
    monkeypatch.setattr(
        runner,
        "check_ruff_version",
        lambda *_args, **_kwargs: {"exit_code": 0},
    )
    captured = {}

    def capture(spec, **_kwargs):
        captured["tests"] = spec.tests
        return True, tmp_path / "admission.json"

    monkeypatch.setattr(runner, "verify_checkpoint", capture)
    passed, _ = runner.prepublication_admission(
        repo_root=tmp_path, evidence_root=tmp_path / "evidence"
    )
    assert passed
    assert captured["tests"] == expected_arch147

    b1_candidate = replace(
        source,
        changed_paths=(
            *runner.ARCH152_PM2D_B1_SOURCE_PATHS,
            *runner.ARCH152_PM2D_B1_TEST_PATHS,
            "scripts/checkpoint_runner.py",
            "tests/runtime/checkpoint_runner/test_ci.py",
        ),
    )
    monkeypatch.setattr(runner, "_prepublication_source", lambda _: b1_candidate)
    passed, _ = runner.prepublication_admission(
        repo_root=tmp_path, evidence_root=tmp_path / "evidence"
    )
    assert passed
    assert captured["tests"] == expected_b1_infrastructure


def _r3n_admission_fixture(monkeypatch):
    root = Path(runner.__file__).resolve().parents[1]
    context = {
        "branch": "feature/test-suite-r3n-c1-example",
        "porcelain": "",
        "origin": "https://github.com/callmedraken/ai-trading-bot.git",
        "remote_head": "b" * 40,
        "object_available": True,
        "is_ancestor": True,
        "merge_base": "b" * 40,
        "changed": ("scripts/checkpoint_runner.py",),
        "authority": (),
    }
    state = {
        "head": "a" * 40,
        "tree": "c" * 40,
        "branch": context["branch"],
        "porcelain": context["porcelain"],
    }

    def git_state(_):
        state.update(
            branch=context["branch"],
            porcelain=context["porcelain"],
        )
        return state.copy()

    def remote_branch_head(_, branch):
        assert branch == "develop"
        return context["remote_head"]

    original_git_output = runner._git_output

    def git_output(_, *arguments):
        if arguments == ("remote", "get-url", "origin"):
            return context["origin"]
        if arguments[:2] == ("rev-parse", "b" * 40 + "^{commit}"):
            return "b" * 40 if context["object_available"] else "d" * 40
        if arguments[:2] == ("rev-parse", "b" * 40 + "^{tree}"):
            return "c" * 40 if context["object_available"] else "d" * 40
        if arguments[:2] == ("merge-base", "--is-ancestor"):
            if not context["is_ancestor"]:
                raise RuntimeError("not an ancestor")
            return ""
        if arguments[:1] == ("merge-base",):
            return context["merge_base"]
        if arguments[:2] == ("diff", "--name-only"):
            return context["changed"]
        return original_git_output(_, *arguments)

    original_run = runner.subprocess.run

    def run(argv, **kwargs):
        if argv[:5] == ("git", "diff", "--name-only", "--no-renames", "-z"):
            assert argv[5:] == (context["remote_head"], state["head"], "--")
            raw = b"".join(path.encode("utf-8") + b"\0" for path in context["changed"])
            return subprocess.CompletedProcess(
                argv, 0, context.get("raw_changed", raw), b""
            )
        if list(argv) == [runner.sys.executable, "-m", "ruff", "--version"]:
            return subprocess.CompletedProcess(argv, 0, "ruff 0.17.3\n", "")
        assert argv[0] == "git", "unexpected Python/host command"
        return original_run(argv, **kwargs)

    monkeypatch.setattr(runner.subprocess, "run", run)
    monkeypatch.setattr(runner, "_git_state", git_state)
    monkeypatch.setattr(runner, "_remote_branch_head", remote_branch_head)
    monkeypatch.setattr(runner, "_git_output", git_output)
    monkeypatch.setattr(
        runner, "_arch132_r3m_authority_check", lambda _: context["authority"]
    )
    return root, context


@pytest.mark.parametrize(
    "branch",
    [
        "feature/research-arch146-b-example",
        "feature/robinhood-example",
        "feature/test-suite-example",
    ],
)
def test_r3n_general_prepublication_admission_accepts_reviewed_feature_families(
    monkeypatch, branch
):
    _, context = _r3n_admission_fixture(monkeypatch)
    context["branch"] = branch
    assert (
        runner._arch132_r3n_admission_authority_check(
            Path(runner.__file__).resolve().parents[1]
        )
        == ()
    )


@pytest.mark.parametrize(
    "mutation",
    [
        "develop",
        "unknown_branch",
        "dirty",
        "wrong_origin",
        "stale_base",
        "diverged_base",
        "not_ancestor",
        "empty_diff",
        "malformed_identity",
        "unavailable_identity",
        "unknown_classification",
        "invalid_topology",
    ],
)
def test_r3n_general_prepublication_admission_rejects_invalid_state(
    monkeypatch, mutation
):
    _, context = _r3n_admission_fixture(monkeypatch)
    if mutation == "develop":
        context["branch"] = "develop"
    elif mutation == "unknown_branch":
        context["branch"] = "feature/other-example"
    elif mutation == "dirty":
        context["porcelain"] = " M scripts/checkpoint_runner.py"
    elif mutation == "wrong_origin":
        context["origin"] = "https://github.com/other/repository.git"
    elif mutation == "stale_base":
        context["object_available"] = False
    elif mutation == "diverged_base":
        context["merge_base"] = "d" * 40
    elif mutation == "not_ancestor":
        context["is_ancestor"] = False
    elif mutation == "empty_diff":
        context["changed"] = ()
    elif mutation == "malformed_identity":
        context["remote_head"] = "malformed"
    elif mutation == "unavailable_identity":

        def unavailable(_, branch):
            assert branch == "develop"
            raise RuntimeError("remote unavailable")

        monkeypatch.setattr(runner, "_remote_branch_head", unavailable)
    elif mutation == "unknown_classification":
        monkeypatch.setattr(runner, "classify_changed_paths", lambda _: "UNKNOWN")
    else:
        monkeypatch.setattr(runner, "_batch_workflow_is_reviewed", lambda _: False)
    assert runner._arch132_r3n_admission_authority_check(
        Path(runner.__file__).resolve().parents[1]
    )


@pytest.mark.parametrize("profile", ["full", "robinhood"])
def test_r3m_exact_feature_certification_reused(profile):
    args, _, _, _, _, _ = _reuse_fixture(profile)
    result = runner._PRE_DISTRIBUTED_FIND_REUSABLE(runner._checkpoint_specs(), **args)
    assert result["reuse"] is True
    assert result["head"] == args["head"] and result["tree"] == args["tree"]
    assert result["run_id"] == 100 and result["run_attempt"] == 1
    assert result["profile"] == profile


def test_r3n_exact_feature_broad_source_gate_reused():
    args, _, _, _, _, _ = _broad_reuse_fixture()
    result = runner._PRE_DISTRIBUTED_FIND_REUSABLE(runner._checkpoint_specs(), **args)
    assert result["reuse"] is True
    assert result["reason"] == "exact_feature_broad_source_gate"
    assert result["reuse_kind"] == "broad_source_gate"
    assert result["profile"] == ""
    assert result["shards"] == [0, 1, 2, 3]
    assert result["run_attempt"] == 1


def test_r3n_registered_active_broad_source_gate_reused():
    args, _, _, _, _, _ = _broad_reuse_fixture(registered=True)
    result = runner._PRE_DISTRIBUTED_FIND_REUSABLE(runner._checkpoint_specs(), **args)
    assert result["reuse"] is True
    assert result["reason"] == "exact_feature_broad_source_gate"
    assert result["reuse_kind"] == "broad_source_gate"
    assert result["route"] == "ACTIVE"
    assert result["profile"] == ""
    assert result["run_attempt"] == 1


def _r3n_route_fixture(route):
    if route == "mapped":
        return _reuse_fixture()
    return _broad_reuse_fixture(registered=route == "registered")


@pytest.mark.parametrize("route", ["mapped", "registered", "unregistered"])
def test_r3n_attempt_two_is_never_reusable(route):
    args, responses, run, _, _, _ = _r3n_route_fixture(route)
    run["run_attempt"] = 2
    responses["repos/callmedraken/ai-trading-bot/actions/runs/100"]["run_attempt"] = 2
    result = runner._PRE_DISTRIBUTED_FIND_REUSABLE(runner._checkpoint_specs(), **args)
    assert result["reuse"] is False


@pytest.mark.parametrize("route", ["registered", "unregistered"])
@pytest.mark.parametrize("mutation", ["missing_shard", "duplicate_shard"])
def test_r3n_broad_shard_cardinality_is_exact(route, mutation):
    from copy import deepcopy

    args, responses, _, jobs, _, jobs_path = _broad_reuse_fixture(
        registered=route == "registered"
    )
    shard = next(job for job in jobs if job["name"] == "full-tests (0)")
    if mutation == "missing_shard":
        jobs.remove(shard)
    else:
        jobs.append(deepcopy(shard))
    responses[jobs_path]["total_count"] = len(jobs)
    result = runner._PRE_DISTRIBUTED_FIND_REUSABLE(runner._checkpoint_specs(), **args)
    assert result["reuse"] is False


@pytest.mark.parametrize("route", ["registered", "unregistered"])
def test_r3n_broad_failed_shard_is_not_reusable(route):
    args, _, _, jobs, _, _ = _broad_reuse_fixture(registered=route == "registered")
    next(job for job in jobs if job["name"] == "full-tests (2)")["conclusion"] = (
        "failure"
    )
    result = runner._PRE_DISTRIBUTED_FIND_REUSABLE(runner._checkpoint_specs(), **args)
    assert result["reuse"] is False


@pytest.mark.parametrize("route", ["registered", "unregistered"])
def test_r3n_broad_failed_hygiene_is_not_reusable(route):
    args, _, _, jobs, _, _ = _broad_reuse_fixture(registered=route == "registered")
    next(job for job in jobs if job["name"] == "full-tests (1)")["steps"][-1][
        "conclusion"
    ] = "failure"
    result = runner._PRE_DISTRIBUTED_FIND_REUSABLE(runner._checkpoint_specs(), **args)
    assert result["reuse"] is False


def test_r3n_registered_active_failure_is_not_reusable():
    args, _, _, jobs, _, _ = _broad_reuse_fixture(registered=True)
    next(job for job in jobs if job["name"] == "active-tests")["conclusion"] = "failure"
    result = runner._PRE_DISTRIBUTED_FIND_REUSABLE(runner._checkpoint_specs(), **args)
    assert result["reuse"] is False


def test_r3n_registered_active_skip_is_not_reusable():
    args, _, _, jobs, _, _ = _broad_reuse_fixture(registered=True)
    next(job for job in jobs if job["name"] == "active-tests")["conclusion"] = "skipped"
    result = runner._PRE_DISTRIBUTED_FIND_REUSABLE(runner._checkpoint_specs(), **args)
    assert result["reuse"] is False


def test_r3n_unregistered_active_run_is_not_reusable():
    args, _, _, jobs, _, _ = _broad_reuse_fixture()
    next(job for job in jobs if job["name"] == "active-tests")["conclusion"] = "success"
    result = runner._PRE_DISTRIBUTED_FIND_REUSABLE(runner._checkpoint_specs(), **args)
    assert result["reuse"] is False


@pytest.mark.parametrize("route", ["registered", "unregistered"])
def test_r3n_broad_certification_run_is_not_reusable(route):
    args, _, _, jobs, _, _ = _broad_reuse_fixture(registered=route == "registered")
    next(
        job for job in jobs if job["name"] == runner.REVIEWED_SKIPPED_CERTIFICATION_JOB
    )["conclusion"] = "success"
    result = runner._PRE_DISTRIBUTED_FIND_REUSABLE(runner._checkpoint_specs(), **args)
    assert result["reuse"] is False


@pytest.mark.parametrize(
    "mutation", ["attempt_two", "missing_shard", "duplicate_shard"]
)
def test_r3n_broad_source_gate_topology_is_exact(mutation):
    from copy import deepcopy

    args, responses, run, jobs, runs_path, jobs_path = _broad_reuse_fixture()
    if mutation == "attempt_two":
        run["run_attempt"] = 2
        responses["repos/callmedraken/ai-trading-bot/actions/runs/100"][
            "run_attempt"
        ] = 2
    elif mutation == "missing_shard":
        jobs.pop(2)
        responses[jobs_path]["total_count"] = len(jobs)
    else:
        jobs.append(deepcopy(jobs[2]))
        responses[jobs_path]["total_count"] = len(jobs)
    result = runner._PRE_DISTRIBUTED_FIND_REUSABLE(runner._checkpoint_specs(), **args)
    assert result["reuse"] is False


@pytest.mark.parametrize(
    "mutation", ["shard_hygiene", "active_not_skipped", "cert_not_skipped"]
)
def test_r3n_broad_source_gate_execution_contract_is_exact(mutation):
    args, responses, _, jobs, _, _ = _broad_reuse_fixture()
    if mutation == "shard_hygiene":
        jobs[2]["steps"][-1]["conclusion"] = "failure"
    elif mutation == "active_not_skipped":
        jobs[1]["conclusion"] = "success"
    else:
        jobs[6]["conclusion"] = "success"
    result = runner._PRE_DISTRIBUTED_FIND_REUSABLE(runner._checkpoint_specs(), **args)
    assert result["reuse"] is False


@pytest.mark.parametrize("mutation", ["ambiguous", "malformed", "unavailable"])
def test_r3n_broad_source_gate_metadata_fail_closed(mutation):
    from copy import deepcopy

    args, responses, run, jobs, runs_path, jobs_path = _broad_reuse_fixture()
    if mutation == "ambiguous":
        other = deepcopy(run)
        other["id"] = 101
        responses[runs_path]["workflow_runs"].append(other)
        responses[runs_path]["total_count"] = 2
    elif mutation == "malformed":
        responses[runs_path] = {"workflow_runs": "bad"}
    else:
        responses[runs_path] = None
    result = runner._PRE_DISTRIBUTED_FIND_REUSABLE(runner._checkpoint_specs(), **args)
    assert result["reuse"] is False


@pytest.mark.parametrize(
    "mutation",
    [
        "sha",
        "tree_only",
        "tree",
        "repository",
        "repository_id",
        "head_repository",
        "workflow",
        "workflow_path",
        "event",
        "manual",
        "branch",
        "unregistered",
        "queued",
        "in_progress",
        "failure",
        "cancelled",
        "static_missing",
        "static_failed",
        "aggregate_missing",
        "aggregate_failed",
        "cert_missing",
        "cert_failed",
        "profile",
        "old_unbound_job",
        "active_missing",
        "step_failed",
        "hygiene_missing",
        "job_sha",
        "job_run",
        "job_attempt",
        "duplicate_job",
        "duplicate_step",
        "ambiguous",
        "malformed",
        "unavailable",
        "lookup_failure",
        "truncated_runs",
        "truncated_jobs",
        "run_detail",
        "develop_changed",
        "workflow_metadata",
    ],
)
def test_r3m_ineligible_provenance_falls_back(mutation):
    from copy import deepcopy

    args, responses, run, jobs, runs_path, jobs_path = _reuse_fixture()
    if mutation in {"sha", "tree_only"}:
        run["head_sha"] = "c" * 40  # Same tree never compensates for a different SHA.
    elif mutation == "tree":
        responses[f"repos/callmedraken/ai-trading-bot/git/commits/{args['head']}"][
            "tree"
        ]["sha"] = "c" * 40
    elif mutation in {"repository", "repository_id", "head_repository"}:
        key = "head_repository" if mutation == "head_repository" else "repository"
        run[key] = {"full_name": "wrong/repository", "id": 999}
    elif mutation == "workflow":
        run["workflow_id"] = 999
    elif mutation == "workflow_path":
        run["path"] = ".github/workflows/other.yml"
    elif mutation in {"event", "manual"}:
        run["event"] = "workflow_dispatch" if mutation == "manual" else "pull_request"
    elif mutation in {"branch", "unregistered"}:
        run["head_branch"] = (
            "feature/unreviewed" if mutation == "branch" else "feature/research-unknown"
        )
    elif mutation in {"queued", "in_progress"}:
        run["status"] = mutation
    elif mutation in {"failure", "cancelled"}:
        run["conclusion"] = mutation
    elif mutation.endswith("_missing") and mutation != "hygiene_missing":
        index = {
            "static_missing": 0,
            "active_missing": 1,
            "cert_missing": 2,
            "aggregate_missing": 3,
        }[mutation]
        jobs.pop(index)
        responses[jobs_path]["total_count"] = len(jobs)
    elif mutation.endswith("_failed") and mutation != "step_failed":
        jobs[{"static_failed": 0, "cert_failed": 2, "aggregate_failed": 3}[mutation]][
            "conclusion"
        ] = "failure"
    elif mutation in {"profile", "old_unbound_job"}:
        jobs[2]["name"] = (
            "certification-tests"
            if mutation == "old_unbound_job"
            else jobs[2]["name"].replace(" / full)", " / robinhood)")
        )
    elif mutation == "step_failed":
        jobs[0]["steps"][0]["conclusion"] = "failure"
    elif mutation == "hygiene_missing":
        jobs[2]["steps"].pop()
    elif mutation in {"job_sha", "job_run", "job_attempt"}:
        key = {
            "job_sha": "head_sha",
            "job_run": "run_id",
            "job_attempt": "run_attempt",
        }[mutation]
        jobs[2][key] = "c" * 40 if key == "head_sha" else 999
    elif mutation == "duplicate_job":
        jobs.append(deepcopy(jobs[0]))
        responses[jobs_path]["total_count"] = len(jobs)
    elif mutation == "duplicate_step":
        jobs[0]["steps"].append(deepcopy(jobs[0]["steps"][0]))
    elif mutation == "ambiguous":
        other = deepcopy(run)
        other["id"] = 101
        responses[runs_path]["workflow_runs"].append(other)
        responses[runs_path]["total_count"] = 2
        prefix = "repos/callmedraken/ai-trading-bot/actions/runs/101"
        responses[prefix] = deepcopy(other)
        other_jobs = deepcopy(jobs)
        for job in other_jobs:
            job["run_id"] = 101
        responses[f"{prefix}/attempts/1/jobs?per_page=100"] = {
            "total_count": len(jobs),
            "jobs": other_jobs,
        }
    elif mutation == "malformed":
        responses[runs_path] = {"workflow_runs": "bad"}
    elif mutation == "unavailable":
        responses[runs_path] = None
    elif mutation == "lookup_failure":

        def unavailable(endpoint):
            raise TimeoutError("synthetic unavailable metadata")

        args["lookup"] = unavailable
    elif mutation in {"truncated_runs", "truncated_jobs"}:
        responses[runs_path if mutation == "truncated_runs" else jobs_path][
            "total_count"
        ] = 101
    elif mutation == "run_detail":
        responses["repos/callmedraken/ai-trading-bot/actions/runs/100"][
            "run_attempt"
        ] = 2
    elif mutation == "develop_changed":
        responses["repos/callmedraken/ai-trading-bot/git/ref/heads/develop"]["object"][
            "sha"
        ] = "c" * 40
    else:
        responses[
            (
                "repos/callmedraken/ai-trading-bot/actions/workflows/che"
                "ckpoint-source-gates.yml"
            )
        ]["name"] = "Other workflow"
    result = runner._PRE_DISTRIBUTED_FIND_REUSABLE(runner._checkpoint_specs(), **args)
    assert result["reuse"] is False


@pytest.mark.parametrize(
    "mode,event,ref",
    [
        ("DOCS_ONLY", "push", "refs/heads/develop"),
        ("FULL", "pull_request", "refs/pull/1/merge"),
        ("FULL", "workflow_dispatch", "refs/heads/develop"),
        ("FULL", "push", "refs/heads/feature/research-synthetic"),
    ],
)
def test_r3m_other_routes_never_lookup_provenance(
    tmp_path, monkeypatch, mode, event, ref
):
    monkeypatch.setenv("GITHUB_EVENT_NAME", event)
    monkeypatch.setenv("GITHUB_REF", ref)
    monkeypatch.setattr(
        runner, "_github_ci_metadata", lambda _: pytest.fail("unexpected API call")
    )
    assert runner.resolve_develop_ci_reuse(tmp_path, mode)["reuse"] is False


def _develop_reuse_context(tmp_path, monkeypatch):
    args, responses, *_ = _distributed_reuse_fixture()
    repo = "callmedraken/ai-trading-bot"
    env = {
        "GITHUB_EVENT_NAME": "push",
        "GITHUB_REF": "refs/heads/develop",
        "GITHUB_REF_NAME": "develop",
        "GITHUB_REPOSITORY": repo,
        "GITHUB_SERVER_URL": "https://github.com",
        "GITHUB_WORKFLOW": "Checkpoint Source Gates",
        "GITHUB_WORKFLOW_REF": (
            f"{repo}/.github/workflows/checkpoint-source-gates.yml@refs/heads/develop"
        ),
        "GITHUB_SHA": args["head"],
        "GITHUB_RUN_ID": "200",
        "GITHUB_REPOSITORY_ID": "123",
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    event = {
        "before": "c" * 40,
        "after": args["head"],
        "ref": "refs/heads/develop",
        "forced": False,
        "deleted": False,
    }
    path = tmp_path / "event.json"
    path.write_text(json.dumps(event), encoding="utf-8")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(path))
    state = {
        "head": args["head"],
        "tree": args["tree"],
        "branch": "develop",
        "porcelain": "",
    }
    monkeypatch.setattr(runner, "_git_state", lambda _: state.copy())
    git_output = runner._git_output

    def git_with_context(root, *arguments):
        if arguments[0] == "remote":
            return f"https://github.com/{repo}.git"
        if arguments[:2] == ("merge-base", "--is-ancestor"):
            return ""
        return git_output(root, *arguments)

    monkeypatch.setattr(runner, "_git_output", git_with_context)
    monkeypatch.setattr(runner, "_github_ci_metadata", responses.__getitem__)
    return state, path, event


def test_r3m_develop_integration_admits_exact_clean_fast_forward(tmp_path, monkeypatch):
    _develop_reuse_context(tmp_path, monkeypatch)
    assert runner.resolve_develop_ci_reuse(tmp_path, "FULL")["reuse"] is True


@pytest.mark.parametrize(
    "mutation",
    [
        "head",
        "tree",
        "branch",
        "dirty",
        "origin",
        "forced",
        "deleted",
        "base",
        "ancestry",
        "changed",
    ],
)
def test_r3m_develop_context_mismatch_cannot_reuse(tmp_path, monkeypatch, mutation):
    state, path, event = _develop_reuse_context(tmp_path, monkeypatch)
    if mutation in {"head", "tree"}:
        state[mutation] = "d" * 40
    elif mutation == "branch":
        state["branch"] = "feature/research-synthetic"
    elif mutation == "dirty":
        state["porcelain"] = " M source.py"
    elif mutation == "origin":
        monkeypatch.setattr(runner, "_git_output", lambda *a: "wrong")
    elif mutation in {"forced", "deleted", "base"}:
        event["before" if mutation == "base" else mutation] = (
            "0" * 40 if mutation == "base" else True
        )
        path.write_text(json.dumps(event), encoding="utf-8")
    elif mutation == "ancestry":

        def git(_, *args):
            if args[0] == "merge-base":
                raise RuntimeError("not an ancestor")
            return "https://github.com/callmedraken/ai-trading-bot.git"

        monkeypatch.setattr(runner, "_git_output", git)
    else:
        values = iter([state.copy(), {**state, "tree": "d" * 40}])
        monkeypatch.setattr(runner, "_git_state", lambda _: next(values))
    assert runner.resolve_develop_ci_reuse(tmp_path, "FULL")["reuse"] is False


@pytest.mark.parametrize(
    "old,new",
    [
        ("needs.source-static.outputs.reuse_certification != 'true'", "true"),
        ('test "$REF" = "refs/heads/develop"', "true"),
        ('test "$EVENT" = "push"', "true"),
        ('test "$ROUTE" = "FULL"', "true"),
        ('test -z "$CERT_PROFILE"', "true"),
        (
            "REUSE: ${{ needs.source-static.outputs.reuse_certification }}",
            "REUSE: true",
        ),
        (
            'resolve_develop_ci_reuse(Path.cwd(), os.environ["CHANGE_MODE"])',
            '{"reuse": True}',
        ),
        ("      actions: read", "      actions: write"),
        (
            "name: certification-tests "
            "(${{ needs.source-static.outputs.checkpoint }} / "
            "${{ needs.source-static.outputs.certification_profile }})",
            "name: certification-tests",
        ),
    ],
)
def test_r3m_reuse_workflow_mutations_fail_authority(old, new):
    root = Path(runner.__file__).resolve().parents[1]
    workflow = (root / ".github/workflows/checkpoint-source-gates.yml").read_text(
        encoding="utf-8"
    )
    assert old in workflow
    assert not runner._batch_workflow_is_reviewed(workflow.replace(old, new, 1))


def test_r3m_exact_successor_authority_and_frozen_certification_source(monkeypatch):
    root = Path(runner.__file__).resolve().parents[1]
    assert runner._arch132_r3m_authority_check(root) == ()
    for ast_pin, before, after in (
        (True, runner.ARCH132_R3M_AST_PREDECESSORS, runner.ARCH132_R3M_AST_PINS),
        (False, runner.ARCH132_R3M_BLOB_PREDECESSORS, runner.ARCH132_R3M_BLOB_PINS),
    ):
        for key, pin in before.items():
            expected = runner._arch132_r3m_c1_pin(key, after[key], ast_pin=ast_pin)
            expected = runner._arch132_r3m_c3_pin(key, expected, ast_pin=ast_pin)
            if not ast_pin and expected == runner.READONLY_BLOB_BEFORE.get(key):
                expected = runner.READONLY_BLOB_AFTER[key]
            assert runner._arch132_r3m_pin(key, pin, ast_pin=ast_pin) == expected
            with pytest.raises(ValueError, match="R3M wrong exact predecessor"):
                runner._arch132_r3m_pin(key, "0" * len(pin), ast_pin=ast_pin)
    monkeypatch.setattr(runner, "ARCH132_R3M_AST_PINS", {})
    assert runner._arch132_r3m_authority_check(root)


@pytest.mark.parametrize(
    "mode,route,profile,reuse,active,broad,canonical,event,ref,passed",
    [
        (
            "FULL",
            "FULL",
            "",
            "true",
            "skipped",
            "skipped",
            "skipped",
            "push",
            "refs/heads/develop",
            True,
        ),
        (
            "FULL",
            "FULL",
            "",
            "false",
            "skipped",
            "success",
            "skipped",
            "push",
            "refs/heads/develop",
            True,
        ),
        (
            "FULL",
            "FULL",
            "",
            "false",
            "skipped",
            "skipped",
            "skipped",
            "push",
            "refs/heads/develop",
            False,
        ),
        (
            "FULL",
            "FULL",
            "",
            "true",
            "skipped",
            "skipped",
            "skipped",
            "pull_request",
            "refs/pull/1/merge",
            False,
        ),
        (
            "FULL",
            "FULL",
            "",
            "true",
            "skipped",
            "skipped",
            "skipped",
            "workflow_dispatch",
            "refs/heads/develop",
            False,
        ),
        (
            "FULL",
            "FULL",
            "",
            "true",
            "skipped",
            "skipped",
            "skipped",
            "push",
            "refs/heads/feature/research-synthetic",
            False,
        ),
        (
            "FULL",
            "ACTIVE",
            "full",
            "false",
            "success",
            "skipped",
            "success",
            "push",
            "refs/heads/feature/research-synthetic",
            True,
        ),
        (
            "FULL",
            "ACTIVE",
            "robinhood",
            "false",
            "success",
            "skipped",
            "success",
            "push",
            "refs/heads/feature/robinhood-synthetic",
            True,
        ),
        (
            "FULL",
            "ACTIVE",
            "full",
            "false",
            "success",
            "skipped",
            "skipped",
            "push",
            "refs/heads/feature/research-synthetic",
            False,
        ),
        (
            "FULL",
            "ACTIVE",
            "",
            "false",
            "success",
            "success",
            "skipped",
            "push",
            "refs/heads/feature/research-synthetic",
            True,
        ),
        (
            "FULL",
            "ACTIVE",
            "full",
            "true",
            "skipped",
            "skipped",
            "skipped",
            "push",
            "refs/heads/develop",
            False,
        ),
        (
            "DOCS_ONLY",
            "FULL",
            "",
            "false",
            "skipped",
            "skipped",
            "skipped",
            "push",
            "refs/heads/develop",
            True,
        ),
        (
            "DOCS_ONLY",
            "FULL",
            "",
            "false",
            "skipped",
            "skipped",
            "skipped",
            "pull_request",
            "refs/pull/1/merge",
            True,
        ),
        (
            "FULL",
            "FULL",
            "",
            "false",
            "skipped",
            "success",
            "skipped",
            "pull_request",
            "refs/pull/1/merge",
            True,
        ),
        (
            "FULL",
            "FULL",
            "",
            "",
            "skipped",
            "success",
            "skipped",
            "push",
            "refs/heads/develop",
            True,
        ),
    ],
)
def test_r3m_terminal_aggregator_executes_exact_route_policy(
    mode,
    route,
    profile,
    reuse,
    active,
    broad,
    canonical,
    event,
    ref,
    passed,
):
    import os
    import shutil
    import textwrap

    if os.name == "nt":
        bash = str(Path(shutil.which("git")).resolve().parents[1] / "bin/bash.exe")
    else:
        bash = shutil.which("bash")
    assert bash, "Bash is required to verify the actual source-gates script"
    root = Path(runner.__file__).resolve().parents[1]
    workflow = (root / ".github/workflows/checkpoint-source-gates.yml").read_text(
        encoding="utf-8"
    )
    script = textwrap.dedent(
        workflow.split("  source-gates:\n", 1)[1].split("        run: |\n", 1)[1]
    )
    env = {
        **os.environ,
        "STATIC_RESULT": "success",
        "MODE": mode,
        "ROUTE": route,
        "CERT_PROFILE": profile,
        "REUSE": reuse,
        "REUSE_CLASS": "",
        "CHECKPOINT": "",
        "ACTIVE_RESULT": active,
        "ACTIVE_COVERAGE_RESULT": "skipped",
        "FULL_RESULT": broad,
        "CERT_RESULT": "skipped" if profile == "full" else canonical,
        "FULL_CERT_RESULT": canonical if profile == "full" else "skipped",
        "EVENT": event,
        "REF": ref,
    }
    result = subprocess.run(
        (bash, "-c", script), env=env, capture_output=True, text=True
    )
    assert (result.returncode == 0) is passed, result.stderr
    env["STATIC_RESULT"] = "failure"
    assert (
        subprocess.run((bash, "-c", script), env=env, capture_output=True).returncode
        != 0
    )


def test_pm_sync_aggregate_dispatch_requires_typed_evidence_and_exact_route():
    import os
    import shutil
    import textwrap

    if os.name == "nt":
        bash = str(Path(shutil.which("git")).resolve().parents[1] / "bin/bash.exe")
    else:
        bash = shutil.which("bash")
    assert bash, "Bash is required to verify the actual source-gates script"
    root = Path(runner.__file__).resolve().parents[1]
    workflow = (root / ".github/workflows/checkpoint-source-gates.yml").read_text(
        encoding="utf-8"
    )
    script = textwrap.dedent(
        workflow.split("  source-gates:\n", 1)[1].split("        run: |\n", 1)[1]
    )
    assert (
        "reuse_evidence_class: ${{ steps.reuse.outputs.reuse_evidence_class }}"
        in workflow
    )
    assert (
        "steps.reuse.outputs.reuse_evidence_class == 'pm_feature_synchronization'"
    ) in workflow
    assert (
        "needs.source-static.outputs.reuse_evidence_class != "
        "'pm_feature_synchronization'"
    ) in workflow
    good = {
        **os.environ,
        "STATIC_RESULT": "success",
        "ACTIVE_RESULT": "skipped",
        "ACTIVE_COVERAGE_RESULT": "skipped",
        "FULL_RESULT": "skipped",
        "CERT_RESULT": "skipped",
        "FULL_CERT_RESULT": "skipped",
        "REUSE": "true",
        "REUSE_CLASS": "pm_feature_synchronization",
        "EVENT": "push",
        "REF": "refs/heads/feature/robinhood-portfolio-manager-current",
        "MODE": "FULL",
        "ROUTE": "ACTIVE",
        "CHECKPOINT": "arch152-pm-parallel-portfolio-manager-completion",
        "CERT_PROFILE": "full",
    }
    result = subprocess.run(
        (bash, "-c", script), env=good, capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr

    normal_pm = {
        **good,
        "REUSE": "false",
        "REUSE_CLASS": "",
        "CHECKPOINT": "",
        "ACTIVE_RESULT": "success",
        "ACTIVE_COVERAGE_RESULT": "skipped",
        "FULL_RESULT": "skipped",
        "CERT_RESULT": "skipped",
        "FULL_CERT_RESULT": "success",
    }
    result = subprocess.run(
        (bash, "-c", script), env=normal_pm, capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr

    for name, value in (
        ("REUSE", "false"),
        ("EVENT", "pull_request"),
        ("REF", "refs/heads/develop"),
        ("MODE", "DOCS_ONLY"),
        ("ROUTE", "FULL"),
        ("CHECKPOINT", "arch152-pm-parallel-portfolio-manager-par1"),
        ("CERT_PROFILE", ""),
        ("ACTIVE_RESULT", "success"),
        ("FULL_RESULT", "success"),
        ("CERT_RESULT", "success"),
        ("FULL_CERT_RESULT", "success"),
        ("REUSE_CLASS", "develop_docs_successor"),
    ):
        bad = {**good, name: value}
        result = subprocess.run(
            (bash, "-c", script), env=bad, capture_output=True, text=True
        )
        assert result.returncode != 0, (name, result.stderr)


def test_pm_sync_current_workflow_projection_reaches_frozen_predecessor():
    root = Path(runner.__file__).resolve().parents[1]
    workflow = (root / ".github/workflows/checkpoint-source-gates.yml").read_text(
        encoding="utf-8"
    )
    current = runner._project_current_pm_sync_workflow_to_predecessor(workflow)
    assert "reuse_evidence_class" not in current
    assert "steps.route.outputs.route == 'FULL'" in current
    assert "needs.source-static.outputs.route == 'ACTIVE'" in current
    assert runner._arch147_current_batch_workflow_is_reviewed(workflow)


PM_SYNC_A149_SOURCE_PATHS = (
    ".github/workflows/checkpoint-source-gates.yml",
    "scripts/checkpoint_runner.py",
    "scripts/run_test_certification.py",
    "src/trading_bot/experiments/arch149_monthly_defensive_rotation.py",
    "src/trading_bot/experiments/arch149_monthly_defensive_rotation_confirmation.py",
    "src/trading_bot/experiments/arch149_monthly_defensive_rotation_evidence.py",
    "tests/experiments/test_arch149_monthly_defensive_rotation_confirmation.py",
    "tests/experiments/test_arch149_monthly_defensive_rotation_evidence.py",
    "tests/runtime/checkpoint_runner/test_ci.py",
    "tests/runtime/checkpoint_runner/test_core.py",
)
PM_SYNC_DOCS_CLOSEOUT_PATHS = (
    "docs/AI_DEVELOPMENT_WORKFLOW.md",
    "docs/AI_TRADING_BOT_HANDOFF.md",
    "docs/PROJECT_STATUS.md",
    "docs/validation/arch149-monthly-defensive-rotation-confirmation-v2.md",
)


def _pm_sync_resolver_fixture(tmp_path, monkeypatch, *, mutation=None, suffix="docs"):
    import shutil

    from scripts.distributed_full import SKIPPED_FULL_JOB

    from scripts import develop_reuse_successor as successor

    pm_branch = runner.ARCH152_PM2D_B1_BRANCH
    source_branch = runner.ARCH149_MONTHLY_DEFENSIVE_ROTATION_CONFIRMATION_BRANCH
    is_non_ancestor = mutation == "non_ancestor"
    cache_key = (is_non_ancestor, suffix)
    cached = _PM_SYNC_TEMPLATES.get(cache_key)
    if cached is None:
        template = _ci_template_root() / f"pm-sync-{int(is_non_ancestor)}-{suffix}"
        template.mkdir(parents=True, exist_ok=True)
        topology_source_head = "01b837b6646d443a4bab118d47133be29c2aa5a8"
        source_repo_root = Path(runner.__file__).resolve().parents[1]
        historical_topology_sources = {
            relative: runner._git_output(
                source_repo_root, "show", f"{topology_source_head}:{relative}"
            )
            for relative in (
                ".github/workflows/checkpoint-source-gates.yml",
                "scripts/run_test_certification.py",
            )
        }

        def tgit(*args):
            result = subprocess.run(
                ("git", *args), cwd=template, check=True, capture_output=True, text=True
            )
            return result.stdout.strip()

        tgit("init")
        tgit("config", "user.name", "PM sync fixture")
        tgit("config", "user.email", "pm-sync@example.invalid")
        tgit("checkout", "-b", pm_branch)
        tgit("remote", "add", "origin", sorted(runner.SOURCE_ORIGIN_URLS)[0])
        (template / "README.md").write_text("base\n", encoding="utf-8")
        tgit("add", "README.md")
        tgit("commit", "-m", "base")
        base = tgit("rev-parse", "HEAD")

        for source_path in PM_SYNC_A149_SOURCE_PATHS:
            source_file = template / source_path
            source_file.parent.mkdir(parents=True, exist_ok=True)
            source_file.write_text(
                historical_topology_sources.get(
                    source_path, f"accepted source: {source_path}\n"
                ),
                encoding="utf-8",
            )
        source_path = PM_SYNC_A149_SOURCE_PATHS[2]
        source_file = template / source_path
        tgit("add", "--", *PM_SYNC_A149_SOURCE_PATHS)
        tgit("commit", "-m", "A149 accepted source")
        candidate = tgit("rev-parse", "HEAD")
        non_ancestor_candidate = None
        if is_non_ancestor:
            tgit("checkout", "-b", "fixture-non-ancestor", base)
            for unrelated_path in PM_SYNC_A149_SOURCE_PATHS:
                unrelated_file = template / unrelated_path
                unrelated_file.parent.mkdir(parents=True, exist_ok=True)
                unrelated_file.write_text(
                    historical_topology_sources.get(
                        unrelated_path,
                        f"unrelated source candidate: {unrelated_path}\n",
                    ),
                    encoding="utf-8",
                )
            tgit("add", "--", *PM_SYNC_A149_SOURCE_PATHS)
            tgit("commit", "-m", "unrelated A149 candidate")
            non_ancestor_candidate = tgit("rev-parse", "HEAD")
            tgit("checkout", pm_branch)

        for docs_path in PM_SYNC_DOCS_CLOSEOUT_PATHS:
            docs_file = template / docs_path
            docs_file.parent.mkdir(parents=True, exist_ok=True)
            docs_file.write_text(f"docs closeout: {docs_path}\n", encoding="utf-8")
        tgit("add", "--", *PM_SYNC_DOCS_CLOSEOUT_PATHS)
        tgit("commit", "-m", "docs successor")
        head = tgit("rev-parse", "HEAD")
        if suffix == "executable":
            source_file.write_text("unreviewed executable suffix\n", encoding="utf-8")
            tgit("add", "-f", "--", source_path)
            tgit("commit", "-m", "executable suffix")
            head = tgit("rev-parse", "HEAD")
        elif suffix == "merge":
            tgit("checkout", "-b", "fixture-docs-side", candidate)
            (template / "docs").mkdir(parents=True, exist_ok=True)
            (template / "docs" / "side.md").write_text("side docs\n", encoding="utf-8")
            tgit("add", "--", "docs/side.md")
            tgit("commit", "-m", "side docs")
            tgit("checkout", pm_branch)
            tgit("merge", "--no-ff", "fixture-docs-side", "-m", "docs merge")
            head = tgit("rev-parse", "HEAD")

        push_commits = tgit("rev-list", "--reverse", f"{base}..{head}").splitlines()
        for branch in ("develop", pm_branch, source_branch):
            ref = f"refs/remotes/origin/{branch}"
            tgit("update-ref", ref, head)
        trees = {
            c: tgit("rev-parse", f"{c}^{{tree}}")
            for c in (
                base,
                candidate,
                head,
                *(c for c in (non_ancestor_candidate,) if c),
            )
        }
        meta = {
            "base": base,
            "candidate": candidate,
            "non_ancestor_candidate": non_ancestor_candidate,
            "head": head,
            "push_commits": push_commits,
            "trees": trees,
        }
        cached = (template, meta)
        _PM_SYNC_TEMPLATES[cache_key] = cached

    template, meta = cached
    repo = tmp_path / "pm-sync-resolver"
    shutil.copytree(template, repo)
    base = meta["base"]
    candidate = meta["candidate"]
    non_ancestor_candidate = meta["non_ancestor_candidate"]
    head = meta["head"]
    push_commits = list(meta["push_commits"])
    source_path = PM_SYNC_A149_SOURCE_PATHS[2]
    source_file = repo / source_path
    docs_file = repo / PM_SYNC_DOCS_CLOSEOUT_PATHS[0]

    def git(*args):
        result = subprocess.run(
            ("git", *args), cwd=repo, check=True, capture_output=True, text=True
        )
        return result.stdout.strip()

    def tree_at(commit):
        return meta["trees"].get(commit) or git("rev-parse", f"{commit}^{{tree}}")

    def changed_paths(start, end):
        return git("diff", "--name-only", start, end, "--").splitlines()

    event = {
        "before": base,
        "after": head,
        "ref": f"refs/heads/{pm_branch}",
        "created": False,
        "deleted": False,
        "forced": False,
        "commits": [{"id": commit} for commit in push_commits],
        "head_commit": {"id": head, "tree_id": tree_at(head)},
    }
    event_path = tmp_path / "pm-sync-event.json"
    event_path.write_text(json.dumps(event), encoding="utf-8")
    env = {
        "GITHUB_EVENT_PATH": str(event_path),
        "GITHUB_EVENT_NAME": "push",
        "GITHUB_REF": f"refs/heads/{pm_branch}",
        "GITHUB_REF_NAME": pm_branch,
        "GITHUB_SHA": head,
        "GITHUB_REPOSITORY": runner.SOURCE_REPOSITORY,
        "GITHUB_REPOSITORY_ID": "321",
        "GITHUB_SERVER_URL": "https://github.com",
        "GITHUB_WORKFLOW": "Checkpoint Source Gates",
        "GITHUB_WORKFLOW_REF": (
            f"{runner.SOURCE_REPOSITORY}/.github/workflows/"
            f"checkpoint-source-gates.yml@refs/heads/{pm_branch}"
        ),
        "GITHUB_RUN_ID": "9000",
        "GITHUB_RUN_ATTEMPT": "1",
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)

    repository_id = 321
    workflow_id = 876
    run_ids = {
        "feature": 8101,
        "develop": 8102,
        "feature_docs": 8103,
        "develop_docs": 8104,
    }
    if mutation == "self_reuse":
        run_ids["feature"] = 9000
    artifact_ids = {
        "feature": 9101,
        "develop": 9102,
        "feature_docs": 9103,
        "develop_docs": 9104,
    }
    workflow = {
        "id": workflow_id,
        "name": "Checkpoint Source Gates",
        "path": ".github/workflows/checkpoint-source-gates.yml",
        "state": "active",
    }

    def run_record(
        run_id,
        branch,
        run_head,
        *,
        status="completed",
        conclusion="success",
        attempt=1,
    ):
        return {
            "id": run_id,
            "run_attempt": attempt,
            "repository": {"full_name": runner.SOURCE_REPOSITORY, "id": repository_id},
            "head_repository": {
                "full_name": runner.SOURCE_REPOSITORY,
                "id": repository_id,
            },
            "name": workflow["name"],
            "workflow_id": workflow_id,
            "path": workflow["path"],
            "head_sha": run_head,
            "head_branch": branch,
            "event": "push",
            "status": status,
            "conclusion": conclusion,
        }

    runs = {
        "feature": run_record(run_ids["feature"], source_branch, candidate),
        "develop": run_record(run_ids["develop"], "develop", candidate),
        "feature_docs": run_record(run_ids["feature_docs"], source_branch, head),
        "develop_docs": run_record(run_ids["develop_docs"], "develop", head),
    }
    if non_ancestor_candidate is not None:
        runs["feature"]["head_sha"] = non_ancestor_candidate

    def successful_step(name):
        return {"name": name, "status": "completed", "conclusion": "success"}

    job_index = 0

    def job(run_id, run_head, name, steps=(), conclusion="success"):
        nonlocal job_index
        job_index += 1
        return {
            "name": name,
            "id": run_id * 100 + job_index,
            "run_id": run_id,
            "run_attempt": 1,
            "head_sha": run_head,
            "status": "completed",
            "conclusion": conclusion,
            "steps": [successful_step(step) for step in steps],
        }

    def jobs_for(kind):
        run_id = run_ids[kind]
        run_head = candidate if kind in {"feature", "develop"} else head
        if kind == "feature":
            values = [
                job(
                    run_id,
                    run_head,
                    "source-static",
                    (
                        "Resolve source gate route",
                        "Verify active checkpoint static authority",
                    ),
                ),
                job(
                    run_id,
                    run_head,
                    "active-tests",
                    ("Verify active checkpoint tests",),
                ),
                *(
                    job(
                        run_id,
                        run_head,
                        name,
                        (
                            "Run canonical certification profile",
                            "Enforce canonical certification hygiene budget",
                        ),
                    )
                    for name in HISTORICAL_FULL_JOB_NAMES
                ),
                job(run_id, run_head, "full-tests", conclusion="skipped"),
                job(
                    run_id,
                    run_head,
                    runner.REVIEWED_SKIPPED_CERTIFICATION_JOB,
                    conclusion="skipped",
                ),
                job(run_id, run_head, "source-gates", ("Require source gate success",)),
            ]
        elif kind == "develop":
            values = [
                job(
                    run_id,
                    run_head,
                    "source-static",
                    (
                        "Resolve source gate route",
                        "Prove exact develop certification reuse",
                        "Verify full batch static authority",
                    ),
                ),
                job(run_id, run_head, "active-tests", conclusion="skipped"),
                job(run_id, run_head, "full-tests", conclusion="skipped"),
                job(
                    run_id,
                    run_head,
                    runner.REVIEWED_SKIPPED_CERTIFICATION_JOB,
                    conclusion="skipped",
                ),
                job(run_id, run_head, SKIPPED_FULL_JOB, conclusion="skipped"),
                job(run_id, run_head, "source-gates", ("Require source gate success",)),
            ]
        else:
            values = [
                job(
                    run_id,
                    run_head,
                    "source-static",
                    ("Classify changed paths", "Validate docs-only range"),
                ),
                job(run_id, run_head, "active-tests", conclusion="skipped"),
                job(run_id, run_head, "full-tests", conclusion="skipped"),
                job(
                    run_id,
                    run_head,
                    runner.REVIEWED_SKIPPED_CERTIFICATION_JOB,
                    conclusion="skipped",
                ),
                job(run_id, run_head, SKIPPED_FULL_JOB, conclusion="skipped"),
                job(run_id, run_head, "source-gates", ("Require source gate success",)),
            ]
        return values

    def classification(kind, run_head, branch, range_base):
        paths = changed_paths(range_base, run_head)
        report_tree = tree_at(run_head)
        if kind == "feature" and mutation == "wrong_source_tree":
            report_tree = "f" * 40
        state = {
            "head": run_head,
            "tree": report_tree,
            "branch": branch,
            "porcelain": "",
        }
        return {
            "schema": runner.SCHEMA,
            "kind": "ci_change_classification",
            "status": "PASS",
            "identity_stable": True,
            "base": range_base,
            "changed_paths": paths,
            "mode": runner.classify_changed_paths(paths),
            "source_before": state,
            "source_after": state,
        }

    def archive_for(kind):
        run = runs[kind]
        run_head = run["head_sha"]
        branch = run["head_branch"]
        range_base = base if kind in {"feature", "develop"} else candidate
        report = classification(kind, run_head, branch, range_base)
        contents = io.BytesIO()
        with zipfile.ZipFile(contents, "w", compression=zipfile.ZIP_DEFLATED) as zipped:
            zipped.writestr(
                "checkpoints/classification/report.json", json.dumps(report)
            )
            if kind.endswith("_docs"):
                docs = {
                    "schema": runner.SCHEMA,
                    "kind": "docs_only_gate",
                    "status": "PASS",
                    "identity_stable": True,
                    "source_before": report["source_before"],
                    "source_after": report["source_after"],
                    "base": candidate,
                    "changed_paths": report["changed_paths"],
                }
                zipped.writestr("checkpoints/docs/report.json", json.dumps(docs))
            if kind == "develop":
                reuse = {
                    "reuse": True,
                    "reason": "exact_feature_certification",
                    "reuse_kind": "mapped_certification",
                    "repository": runner.SOURCE_REPOSITORY,
                    "repository_id": repository_id,
                    "head": candidate,
                    "tree": tree_at(candidate),
                    "run_id": run_ids["feature"],
                    "run_attempt": 1,
                    "branch": source_branch,
                    "checkpoint": (
                        runner.ARCH149_MONTHLY_DEFENSIVE_ROTATION_CONFIRMATION_NAME
                    ),
                    "profile": "full",
                }
                if mutation == "circular_reuse":
                    reuse["run_id"] = run_ids["develop"]
                zipped.writestr("develop-integration-reuse.json", json.dumps(reuse))
        return contents.getvalue()

    artifact_bytes = {kind: archive_for(kind) for kind in runs}
    artifacts = {}
    for kind, run in runs.items():
        data = artifact_bytes[kind]
        artifact = {
            "id": artifact_ids[kind],
            "name": "checkpoint-source-gate-static",
            "expired": False,
            "digest": "sha256:" + hashlib.sha256(data).hexdigest(),
            "size_in_bytes": len(data),
            "workflow_run": {
                "id": run["id"],
                "repository_id": repository_id,
                "head_repository_id": repository_id,
                "head_sha": run["head_sha"],
                "head_branch": run["head_branch"],
            },
        }
        artifacts[kind] = artifact

    if mutation == "failed_feature":
        runs["feature"].update(status="completed", conclusion="failure")
    elif mutation == "in_progress_develop":
        runs["develop"].update(status="in_progress", conclusion=None)
    elif mutation == "wrong_attempt":
        runs["feature"]["run_attempt"] = 2
    elif mutation == "expired_artifact":
        artifacts["feature"]["expired"] = True
    elif mutation == "digest_mismatch":
        artifacts["feature"]["digest"] = "sha256:" + "0" * 64
    elif mutation == "size_mismatch":
        artifacts["feature"]["size_in_bytes"] += 1
    elif mutation == "duplicate_artifact":
        artifacts["feature_duplicate"] = dict(artifacts["feature"])
    elif mutation == "wrong_workflow":
        workflow["path"] = "other.yml"
    elif mutation == "wrong_repository":
        monkeypatch.setenv("GITHUB_REPOSITORY_ID", "999")
    # Build once after mutations so the API sees the exact registered job vectors.
    jobs = {kind: jobs_for(kind) for kind in runs}
    if mutation == "incomplete_topology":
        jobs["feature"].pop()
    ref_reads = {}

    def lookup(endpoint):
        prefix = f"repos/{runner.SOURCE_REPOSITORY}"
        if endpoint == prefix:
            return {"full_name": runner.SOURCE_REPOSITORY, "id": repository_id}
        if endpoint == f"{prefix}/actions/workflows/checkpoint-source-gates.yml":
            return dict(workflow)
        if endpoint.startswith(f"{prefix}/git/ref/heads/"):
            branch = unquote(endpoint.split("/git/ref/heads/", 1)[1])
            value = {
                "ref": f"refs/heads/{branch}",
                "object": {"type": "commit", "sha": head},
            }
            ref_reads[branch] = ref_reads.get(branch, 0) + 1
            if mutation == "stale_ref" and branch == "develop":
                value["object"]["sha"] = "f" * 40
            if (
                mutation == "moving_ref"
                and branch == "develop"
                and ref_reads[branch] > 1
            ):
                value["object"]["sha"] = "f" * 40
            return value
        if endpoint.startswith(f"{prefix}/git/commits/"):
            sha = endpoint.rsplit("/", 1)[1]
            return {"sha": sha, "tree": {"sha": tree_at(sha)}}
        if endpoint.startswith(f"{prefix}/actions/workflows/{workflow_id}/runs?"):
            query = endpoint.split("?", 1)[1]
            if "head_sha=" in query:
                target = query.split("head_sha=", 1)[1].split("&", 1)[0]
                selected = [run for run in runs.values() if run["head_sha"] == target]
            else:
                target = unquote(query.split("branch=", 1)[1].split("&", 1)[0])
                selected = [
                    run for run in runs.values() if run["head_branch"] == target
                ]
            if mutation == "truncated_runs" and selected:
                return {"total_count": len(selected) + 1, "workflow_runs": selected}
            if mutation == "duplicate_docs_gate" and (
                (target == source_branch and "branch=" in query)
                or (target == head and "head_sha=" in query)
            ):
                selected = [*selected, runs["feature_docs"]]
            if (
                mutation == "duplicate_feature_run"
                and target == source_branch
                and "branch=" in query
            ):
                selected = [*selected, runs["feature"]]
            return {"total_count": len(selected), "workflow_runs": selected}
        if endpoint.startswith(f"{prefix}/actions/runs/"):
            tail = endpoint[len(f"{prefix}/actions/runs/") :]
            if "/attempts/1/jobs?" in tail:
                run_id = int(tail.split("/", 1)[0])
                kind = next(name for name, item in runs.items() if item["id"] == run_id)
                return {"total_count": len(jobs[kind]), "jobs": jobs[kind]}
            if tail.endswith("/artifacts?per_page=100"):
                run_id = int(tail.split("/", 1)[0])
                kind = next(name for name, item in runs.items() if item["id"] == run_id)
                values = [artifacts[kind]]
                if mutation == "duplicate_artifact" and kind == "feature":
                    values.append(artifacts["feature_duplicate"])
                return {"total_count": len(values), "artifacts": values}
            run_id = int(tail)
            return next(item for item in runs.values() if item["id"] == run_id)
        if endpoint.startswith(f"{prefix}/actions/artifacts/"):
            artifact_id = int(
                endpoint.split("/actions/artifacts/", 1)[1].split("/", 1)[0]
            )
            kind = next(
                name for name, value in artifact_ids.items() if value == artifact_id
            )
            return artifact_bytes[kind]
        raise AssertionError(f"unexpected GitHub metadata lookup: {endpoint}")

    if mutation == "wrong_event":
        monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    elif mutation == "wrong_workflow_ref":
        monkeypatch.setenv(
            "GITHUB_WORKFLOW_REF", "example/repo/other.yml@refs/heads/main"
        )
    elif mutation == "wrong_ref":
        monkeypatch.setenv("GITHUB_REF", "refs/heads/develop")
    elif mutation == "unknown_branch":
        monkeypatch.setenv("GITHUB_REF_NAME", "feature/unknown")
    elif mutation == "forced":
        event["forced"] = True
        event_path.write_text(json.dumps(event), encoding="utf-8")
    elif mutation == "new_branch":
        event["created"] = True
        event_path.write_text(json.dumps(event), encoding="utf-8")
    elif mutation == "truncated_event":
        event["commits"].pop()
        event_path.write_text(json.dumps(event), encoding="utf-8")
    elif mutation == "duplicate_event":
        event["commits"].append(event["commits"][0])
        event_path.write_text(json.dumps(event), encoding="utf-8")
    elif mutation == "malformed_event":
        event_path.write_text(json.dumps([]), encoding="utf-8")
    elif mutation == "wrong_tree":
        monkeypatch.setenv("GITHUB_SHA", "f" * 40)
    elif mutation == "dirty_source":
        (repo / "dirty.txt").write_text("dirty\n", encoding="utf-8")
    elif mutation == "cancelled_docs":
        runs["feature_docs"].update(status="completed", conclusion="cancelled")

    if mutation == "source_changes":
        original_state = runner._git_state
        state_reads = 0

        def changing_state(root):
            nonlocal state_reads
            state_reads += 1
            value = original_state(root)
            if state_reads >= 3:
                value = dict(value)
                value["tree"] = "f" * 40
            return value

        monkeypatch.setattr(runner, "_git_state", changing_state)
    monkeypatch.setattr(runner, "_github_ci_source_static_lookup", lookup)

    def resolve(exact=False):
        return successor.resolve_develop_ci_reuse(
            repo,
            "FULL",
            exact_resolver=lambda *_: {
                "reuse": False,
                "reason": "provenance_not_proven",
            },
        )

    route_report_index = 0

    def resolve_route(evidence, mutation=None):
        nonlocal route_report_index
        evidence_root = tmp_path / f"pm-sync-route-evidence-{route_report_index}"
        route_report_index += 1
        passed, report_path = runner.verify_ci_changes(
            repo_root=repo, evidence_root=evidence_root
        )
        assert passed
        report = json.loads(report_path.read_text(encoding="utf-8"))
        assert "publication_route" not in report
        assert (
            report["reason"] == "verified publication range has no eligible checkpoint"
        )
        if mutation == "missing_reason":
            report.pop("reason")
        elif mutation == "wrong_reason":
            report["reason"] = "non-docs or empty diff"
        elif mutation == "wrong_base":
            report["base"] = "f" * 40
        elif mutation == "wrong_paths":
            report["changed_paths"] = ["docs/substituted.md"]
        elif mutation == "wrong_mode":
            report["mode"] = "DOCS_ONLY"
        elif mutation == "unstable_source":
            report["source_after"] = {**report["source_after"], "tree": "f" * 40}
        elif mutation == "malformed_commands":
            report["commands"] = None
        elif mutation == "route_present":
            report["publication_route"] = {"checkpoint": None, "profile": None}
        elif mutation in {"wrong_head", "wrong_tree", "wrong_branch"}:
            field = {
                "wrong_head": "head",
                "wrong_tree": "tree",
                "wrong_branch": "branch",
            }[mutation]
            for source_key in ("source_before", "source_after"):
                report[source_key] = {**report[source_key], field: "f" * 40}
        elif mutation == "malformed_report":
            report = []
        report_path.write_text(json.dumps(report), encoding="utf-8")
        return runner.resolve_hosted_source_gate_route(
            repo, report_path, reuse_evidence=evidence
        )

    return resolve, runs, artifacts, resolve_route


def test_pm_feature_sync_resolver_proves_live_run_and_artifact_chain(
    tmp_path, monkeypatch
):
    resolve, runs, artifacts, resolve_route = _pm_sync_resolver_fixture(
        tmp_path, monkeypatch
    )
    evidence = resolve()

    assert evidence["reuse"] is True
    assert evidence["reuse_evidence_class"] == "pm_feature_synchronization"
    assert evidence["route"] == "ACTIVE"
    assert evidence["checkpoint"] == runner.ARCH152_PM_PAR2_NAME
    assert evidence["profile"] == "full"
    assert evidence["current_run_id"] == 9000
    assert evidence["raw_checkpoint"] is None
    expected_event_paths = set(PM_SYNC_A149_SOURCE_PATHS) | set(
        PM_SYNC_DOCS_CLOSEOUT_PATHS
    )
    assert set(evidence["push_range"]["changed_paths"]) == expected_event_paths
    raw_route = {"route": "FULL", "checkpoint": None, "profile": None}
    assert resolve_route(None) == raw_route
    assert resolve_route(evidence) == {
        "route": "ACTIVE",
        "checkpoint": runner.ARCH152_PM_PAR2_NAME,
        "profile": "full",
    }
    weak_evidence = {**evidence, "reuse_evidence_class": "develop_docs_successor"}
    assert resolve_route(weak_evidence) == raw_route
    assert evidence["accepted_source_head"] == runs["feature"]["head_sha"]
    assert evidence["develop_source_acceptance"]["run_id"] == runs["develop"]["id"]
    assert {gate["branch"] for gate in evidence["docs_only_gate_runs"]} == {
        runner.ARCH149_MONTHLY_DEFENSIVE_ROTATION_CONFIRMATION_BRANCH,
        "develop",
    }
    for artifact in (
        evidence["accepted_source_static_artifact"],
        evidence["develop_source_acceptance"]["artifact"],
        *(gate["artifact"] for gate in evidence["docs_only_gate_runs"]),
    ):
        assert artifact["name"] == "checkpoint-source-gate-static"
        assert artifact["digest"].startswith("sha256:")
        assert artifact["size_in_bytes"] > 0


def test_pm_sync_rejects_malformed_or_mismatched_no_route_reports(
    tmp_path, monkeypatch
):
    resolve, _runs, _artifacts, resolve_route = _pm_sync_resolver_fixture(
        tmp_path, monkeypatch
    )
    evidence = resolve()
    raw_route = {"route": "FULL", "checkpoint": None, "profile": None}
    for mutation in (
        "missing_reason",
        "wrong_reason",
        "wrong_base",
        "wrong_paths",
        "wrong_mode",
        "unstable_source",
        "malformed_commands",
        "route_present",
        "wrong_head",
        "wrong_tree",
        "wrong_branch",
        "malformed_report",
    ):
        assert resolve_route(evidence, mutation) == raw_route, mutation


@pytest.mark.parametrize(
    "mutation",
    [
        "wrong_event",
        "wrong_ref",
        "unknown_branch",
        "forced",
        "new_branch",
        "wrong_tree",
        "wrong_repository",
        "wrong_workflow",
        "wrong_workflow_ref",
        "truncated_event",
        "duplicate_event",
        "malformed_event",
        "truncated_runs",
        "failed_feature",
        "in_progress_develop",
        "cancelled_docs",
        "wrong_attempt",
        "incomplete_topology",
        "duplicate_feature_run",
        "duplicate_docs_gate",
        "expired_artifact",
        "duplicate_artifact",
        "digest_mismatch",
        "size_mismatch",
        "wrong_source_tree",
        "circular_reuse",
        "self_reuse",
        "non_ancestor",
        "stale_ref",
        "moving_ref",
        "dirty_source",
        "source_changes",
    ],
)
def test_pm_feature_sync_resolver_rejects_weak_or_unstable_evidence(
    tmp_path, monkeypatch, mutation
):
    resolve, _runs, _artifacts, _bytes = _pm_sync_resolver_fixture(
        tmp_path, monkeypatch, mutation=mutation
    )
    evidence = resolve()
    assert evidence["reuse"] is False, mutation


@pytest.mark.parametrize("suffix", ["executable", "merge"])
def test_pm_feature_sync_resolver_rejects_invalid_docs_suffix(
    tmp_path, monkeypatch, suffix
):
    resolve, _runs, _artifacts, _bytes = _pm_sync_resolver_fixture(
        tmp_path, monkeypatch, suffix=suffix
    )
    assert resolve()["reuse"] is False


def test_r3m_metadata_client_is_read_only_and_lookup_failures_fall_back(monkeypatch):
    def run(argv, **kwargs):
        assert argv == ("gh", "api", "--hostname", "github.com", "repos/synthetic")
        assert kwargs == dict(capture_output=True, text=True, timeout=30, check=True)
        return subprocess.CompletedProcess(argv, 0, '{"id": 123}', "")

    monkeypatch.setattr(runner.subprocess, "run", run)
    assert runner._github_ci_metadata("repos/synthetic") == {"id": 123}


def test_r3m_c1_preserves_initial_maps_and_rejects_wrong_successors(monkeypatch):
    root = Path(runner.__file__).resolve().parents[1]
    assert runner._arch132_r3m_c1_authority_check(root) == ()
    assert runner._arch132_r3m_authority_check(root) == ()
    for ast_pin, before, after in (
        (True, runner.ARCH132_R3M_C1_AST_PREDECESSORS, runner.ARCH132_R3M_C1_AST_PINS),
        (
            False,
            runner.ARCH132_R3M_C1_BLOB_PREDECESSORS,
            runner.ARCH132_R3M_C1_BLOB_PINS,
        ),
    ):
        for key, pin in before.items():
            assert runner._arch132_r3m_c1_pin(key, pin, ast_pin=ast_pin) == after[key]
            with pytest.raises(ValueError, match="R3M C1 wrong exact predecessor"):
                runner._arch132_r3m_c1_pin(key, "0" * len(pin), ast_pin=ast_pin)
    monkeypatch.setattr(runner, "ARCH132_R3M_C1_AST_PINS", {})
    assert runner._arch132_r3m_c1_authority_check(root)


def test_r3n_c4_additive_authority_and_exact_predecessors(monkeypatch):
    root = Path(runner.__file__).resolve().parents[1]
    assert runner._arch132_r3n_c4_authority_check(root) == ()
    assert runner._arch132_r3n_c3_authority_check(root) == ()
    assert runner._arch132_r3m_authority_check(root) == ()
    for ast_pin, before, after in (
        (True, runner.ARCH132_R3N_C4_AST_PREDECESSORS, runner.ARCH132_R3N_C4_AST_PINS),
        (
            False,
            runner.ARCH132_R3N_C4_BLOB_PREDECESSORS,
            runner.ARCH132_R3N_C4_BLOB_PINS,
        ),
    ):
        for key, pin in before.items():
            expected = (
                after[key]
                if ast_pin
                else runner.READONLY_BLOB_AFTER.get(
                    key, runner.DEPLOYMENT_CANDIDATE_BLOB_PINS.get(key, after[key])
                )
            )
            assert runner._arch132_r3n_c4_pin(key, pin, ast_pin=ast_pin) == expected
            with pytest.raises(ValueError, match="C4 wrong exact predecessor"):
                runner._arch132_r3n_c4_pin(key, "0" * len(pin), ast_pin=ast_pin)
    monkeypatch.setattr(runner, "ARCH132_R3N_C4_AST_PINS", {})
    assert runner._arch132_r3m_authority_check(root)


def test_r3n_c4_skipped_name_drift_fails_authority(monkeypatch):
    root = Path(runner.__file__).resolve().parents[1]
    monkeypatch.setattr(
        runner, "REVIEWED_SKIPPED_CERTIFICATION_JOB", "certification-tests ( / )"
    )
    assert runner._arch132_r3m_authority_check(root)


def test_r3n_c4_shared_blob_routes_preserve_predecessor_semantics(monkeypatch):
    relative = "docs/AI_TRADING_BOT_HANDOFF.md"
    predecessor = runner.ARCH132_R3N_C4_BLOB_PREDECESSORS[relative]
    expected = runner.ARCH132_R3N_C4_BLOB_PINS[relative]
    assert runner._arch146a_shared_blob_pin(relative, predecessor) == expected
    # Mutable current documents deliberately have no historical D1S3 pin.
    assert runner._arch134_d1s3_shared_successor_pin(relative) is None

    relative = "tests/runtime/checkpoint_runner/test_ci.py"
    assert (
        runner._arch134_d1s3_shared_successor_pin(relative)
        == runner.READONLY_BLOB_AFTER[relative]
    )
    monkeypatch.setattr(
        runner, "_ARCH134_D1S3_SHARED_SUCCESSOR_PIN_PRE_C1", lambda _: None
    )
    assert runner._arch134_d1s3_shared_successor_pin(relative) is None


def test_historical_test_successors_do_not_claim_current_harness_bytes(monkeypatch):
    root = Path(runner.__file__).resolve().parents[1]
    from scripts import source_authority

    relative = "tests/strategies/test_production_strategy_contract.py"
    pin = runner.ARCH132_R3M_C3_BLOB_PINS[relative]
    assert (
        source_authority.classify_path(relative)
        is source_authority.PinClass.CURRENT_MUTABLE
    )
    assert source_authority.blob_matches(root, root / relative, pin)


@pytest.mark.parametrize(
    "paths,expected",
    [
        (("docs/example.md", "docs/a file.md"), "DOCS_ONLY"),
        (("docs/example.md", "src/example.py"), "FULL"),
        (("src/example.py",), "FULL"),
        ((" docs/example.md",), "FULL"),
        (("docs/../src/example.py",), "FULL"),
        (("docs/example.md", "src/deleted.py"), "FULL"),
    ],
)
def test_local_admission_uses_exact_live_range_and_closed_classifier(
    monkeypatch, paths, expected
):
    root, context = _r3n_admission_fixture(monkeypatch)
    context["changed"] = paths
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    monkeypatch.setenv("GITHUB_EVENT_PATH", "must-not-be-read")
    source = runner._prepublication_source(root)
    assert source.failures == ()
    assert source.mode == expected
    assert source.changed_paths == paths
    assert source.base_head == "b" * 40 and source.base_tree == "c" * 40
    assert source.candidate["head"] == "a" * 40


@pytest.mark.parametrize("unknown", ["UNKNOWN", "", None, [], {"mode": "DOCS_ONLY"}])
def test_general_admission_rejects_unknown_classifier_values(monkeypatch, unknown):
    root, context = _r3n_admission_fixture(monkeypatch)
    context["changed"] = ("docs/example.md",)
    monkeypatch.setattr(runner, "classify_changed_paths", lambda _: unknown)
    assert (
        "R3N changed-path classification drift"
        in runner._arch132_r3n_admission_authority_check(root)
    )


@pytest.mark.parametrize("raw", [b"docs/example.md", b"docs/\xff.md\0"])
def test_local_admission_rejects_incomplete_or_invalid_path_bytes(monkeypatch, raw):
    root, context = _r3n_admission_fixture(monkeypatch)
    context["raw_changed"] = raw
    source = runner._prepublication_source(root)
    assert source.mode is None and source.failures


def _docs_admission_execution_fixture(monkeypatch):
    from scripts.current_source_authority import (
        AuthorityResult,
        SourceAuthorityEvaluationSession,
    )

    from scripts import run_test_certification as certification

    root, context = _r3n_admission_fixture(monkeypatch)
    context["changed"] = ("docs/example.md", "docs/nested/a file.md")
    contexts = []
    sessions = []
    steps = []

    def forbidden(*args, **kwargs):
        pytest.fail(
            "docs-only invoked tests/static checks, canonical or host/effect dispatch"
        )

    for name in (
        "verify_checkpoint",
        "build_verification_steps",
        "_source_pytest_basetemp",
        "preflight_checkpoint",
        "execute_checkpoint",
    ):
        monkeypatch.setattr(runner, name, forbidden)
    monkeypatch.setattr(certification, "main", forbidden)

    def execute(step, **kwargs):
        assert step.name == "git_range_diff_check"
        assert step.argv == ("git", "diff", "--check", "b" * 40, "a" * 40, "--")
        steps.append(step)
        return replace(
            _outcome(step.name, context.get("range_exit", 0)), argv=step.argv
        )

    def evaluate(repo, *, publication_context, session):
        assert repo == root
        assert type(session) is SourceAuthorityEvaluationSession
        contexts.append(publication_context)
        sessions.append(session)
        return AuthorityResult(
            publication_context,
            "a" * 40,
            "c" * 40,
            ("current",),
            ("bounded authority rejection",)
            if context.get("red") == publication_context
            else (),
        )

    monkeypatch.setattr(runner, "_execute_step", execute)
    monkeypatch.setattr(runner, "evaluate_source_authority", evaluate)
    return root, context, contexts, steps, sessions


@pytest.mark.parametrize("red", [None, *runner.PublicationContext])
def test_docs_only_public_admission_requires_both_authorities_without_python_work(
    monkeypatch, tmp_path, capsys, red
):
    root, context, contexts, steps, sessions = _docs_admission_execution_fixture(
        monkeypatch
    )
    context["red"] = red
    passed, path = runner.prepublication_admission(
        repo_root=root, evidence_root=tmp_path / "evidence"
    )
    assert passed is (red is None)
    assert contexts == list(runner.PublicationContext)
    assert len(sessions) == 2 and sessions[0] is sessions[1]
    assert len(steps) == 1
    report = json.loads(path.read_text())
    assert report["mode"] == "DOCS_ONLY"
    assert report["base"] == {"head": "b" * 40, "tree": "c" * 40}
    assert report["changed_paths"] == list(context["changed"])
    assert report["started_from"] == report["finished_at"]
    assert report["started_from"]["head"] == "a" * 40
    assert report["identity_stable"] is True
    assert report["executed_tests"] == []
    assert [command["argv"] for command in report["commands"]] == [list(steps[0].argv)]
    for name in (
        "ruff_check",
        "ruff_format",
        "canonical_certification",
        "host_diagnostics",
        "production_effects",
        "protected_effects",
        "scheduler_mutation",
        "provider_effects",
        "broker_live_effects",
    ):
        assert report[name] == "NOT_RUN"
    for publication_context in runner.PublicationContext:
        status = "FAIL" if red == publication_context else "PASS"
        assert (
            report["authority_contexts"][publication_context.value]["status"] == status
        )
    output = capsys.readouterr().out
    assert "FEATURE_AUTHORITY=" in output and "PROSPECTIVE_DEVELOP_AUTHORITY=" in output
    assert report["status"] == ("PASS" if red is None else "FAIL")


def test_prepublication_authority_session_is_shared_per_pair_and_not_persisted(
    monkeypatch, tmp_path
):
    from scripts.current_source_authority import (
        AuthorityResult,
        PublicationContext,
        SourceAuthorityEvaluationSession,
    )

    sessions = []

    def evaluate(repo, *, publication_context, session):
        assert repo == tmp_path
        assert type(session) is SourceAuthorityEvaluationSession
        sessions.append(session)
        return AuthorityResult(publication_context, "a" * 40, "b" * 40, (), ())

    monkeypatch.setattr(runner, "evaluate_source_authority", evaluate)

    first = runner._prepublication_authority_results(tmp_path)
    second = runner._prepublication_authority_results(tmp_path)

    assert tuple(result.context for result in first) == tuple(PublicationContext)
    assert tuple(result.context for result in second) == tuple(PublicationContext)
    assert len(sessions) == 4
    assert sessions[0] is sessions[1]
    assert sessions[2] is sessions[3]
    assert sessions[0] is not sessions[2]


def test_prepublication_authority_reuses_captured_feature_range_and_rejects_drift(
    monkeypatch, tmp_path
):
    from scripts.current_source_authority import AuthorityResult, PublicationContext

    route = PublicationRange(
        base="c" * 40,
        head="a" * 40,
        tree="b" * 40,
        branch=runner.ARCH152_PM2D_B1_BRANCH,
        source="LOCAL_LIVE_FEATURE",
        changed_paths=(runner.ARCH152_PM2D_B1_SOURCE_PATHS[0],),
    )
    substituted = replace(route, base="d" * 40)
    calls = []

    def evaluate(_repo, *, publication_context, session, **kwargs):
        calls.append((publication_context, kwargs))
        if publication_context is PublicationContext.FEATURE:
            assert kwargs == {
                "changed_paths": route.changed_paths,
                "publication_range_record": route.to_record(),
            }
            return AuthorityResult(
                publication_context,
                route.head,
                route.tree,
                (runner.ARCH152_PM2D_B1_NAME,),
                (),
                substituted,
            )
        assert kwargs == {}
        return AuthorityResult(publication_context, route.head, route.tree, (), ())

    monkeypatch.setattr(runner, "evaluate_source_authority", evaluate)
    results = runner._prepublication_authority_results(
        tmp_path, feature_publication_range=route
    )

    feature, prospective = results
    assert calls[0][0] is PublicationContext.FEATURE
    assert calls[1][0] is PublicationContext.PROSPECTIVE_DEVELOP
    assert not feature.passed
    assert any(
        "publication range changed during admission" in item
        for item in feature.failures
    )
    assert prospective.passed


def test_prepublication_admission_binds_captured_range_to_feature_callback(
    monkeypatch, tmp_path
):
    from scripts.current_source_authority import AuthorityResult, PublicationContext

    route = PublicationRange(
        base="c" * 40,
        head="a" * 40,
        tree="b" * 40,
        branch=runner.ARCH152_PM2D_B1_BRANCH,
        source="LOCAL_LIVE_FEATURE",
        changed_paths=(runner.ARCH152_PM2D_B1_SOURCE_PATHS[0],),
    )
    source = runner.PrepublicationSource(
        candidate={
            "head": route.head,
            "tree": route.tree,
            "branch": route.branch,
            "porcelain": "",
        },
        base_head="e" * 40,
        base_tree="f" * 40,
        changed_paths=("scripts/checkpoint_runner.py",),
        mode="FULL",
        failures=(),
        feature_publication_range=route,
    )
    monkeypatch.setattr(runner, "_source_gate_phase", lambda: "all")
    monkeypatch.setattr(runner, "_source_gate_shard", lambda: None)
    monkeypatch.setattr(runner, "_prepublication_source", lambda _root: source)
    monkeypatch.setattr(
        runner,
        "check_ruff_version",
        lambda *_args, **_kwargs: {
            "expected": "ruff 0.17.3",
            "actual": "ruff 0.17.3",
            "exit_code": 0,
        },
    )
    monkeypatch.setattr(
        runner, "_arch132_r3n_admission_authority_check", lambda _root: ()
    )
    evaluated = []

    def evaluate(_root, *, publication_context, session, **kwargs):
        evaluated.append((publication_context, session, kwargs))
        if publication_context is PublicationContext.FEATURE:
            assert kwargs == {
                "changed_paths": route.changed_paths,
                "publication_range_record": route.to_record(),
            }
            return AuthorityResult(
                publication_context,
                route.head,
                route.tree,
                (runner.ARCH152_PM2D_B1_NAME,),
                (),
                route,
            )
        assert kwargs == {}
        return AuthorityResult(publication_context, route.head, route.tree, (), ())

    monkeypatch.setattr(runner, "evaluate_source_authority", evaluate)
    captured = []

    def verify(spec, **kwargs):
        captured.append((spec, kwargs))
        return True, tmp_path / "report.json"

    monkeypatch.setattr(runner, "verify_checkpoint", verify)
    monkeypatch.setattr(
        runner,
        "_docs_only_prepublication_admission",
        lambda **_kwargs: pytest.fail("FULL admission took the docs-only path"),
    )

    assert runner.prepublication_admission(
        repo_root=tmp_path, evidence_root=tmp_path / "evidence"
    ) == (True, tmp_path / "report.json")
    spec, kwargs = captured[0]
    assert kwargs["feature_publication_range"] == route
    assert (
        spec.authority_check.func is runner._arch134_r3n_prepublication_authority_check
    )
    assert spec.authority_check.keywords == {"feature_publication_range": route}
    assert spec.authority_check(tmp_path) == ()
    assert [item[0] for item in evaluated] == list(runner.PublicationContext)
    assert evaluated[0][1] is evaluated[1][1]


@pytest.mark.parametrize(
    "failure", ["range", "branch", "tree", "dirty", "live_base", "authority_source"]
)
def test_docs_only_admission_rejects_range_and_identity_drift(
    monkeypatch, tmp_path, failure
):
    root, context, contexts, steps, sessions = _docs_admission_execution_fixture(
        monkeypatch
    )
    execute = runner._execute_step

    def changed(step, **kwargs):
        result = execute(step, **kwargs)
        if failure == "range":
            return replace(result, exit_code=1)
        if failure == "branch":
            context["branch"] = "feature/test-suite-another"
        elif failure == "dirty":
            context["porcelain"] = " M docs/example.md"
        elif failure == "live_base":
            context["remote_head"] = "d" * 40
        elif failure == "tree":
            before = runner._git_state(root)
            monkeypatch.setattr(
                runner, "_git_state", lambda _: {**before, "tree": "d" * 40}
            )
        elif failure == "authority_source":
            evaluate = runner.evaluate_source_authority
            monkeypatch.setattr(
                runner,
                "evaluate_source_authority",
                lambda *a, **k: replace(evaluate(*a, **k), head="d" * 40),
            )
        return result

    monkeypatch.setattr(runner, "_execute_step", changed)
    passed, path = runner.prepublication_admission(
        repo_root=root, evidence_root=tmp_path / "evidence"
    )
    report = json.loads(path.read_text())
    assert not passed and report["status"] == "FAIL"
    if failure == "range":
        assert contexts == []
        assert sessions == []
    elif failure != "authority_source":
        assert report["identity_stable"] is False
    if sessions:
        assert len(contexts) == len(sessions) == 2
        assert sessions[0] is sessions[1]
    assert len(steps) == 1 and report["executed_tests"] == []


@pytest.mark.parametrize(
    "paths", [("src/example.py",), ("docs/example.md", "src/example.py")]
)
def test_full_public_admission_retains_ordinary_complete_verifier(
    monkeypatch, tmp_path, paths
):
    root, context = _r3n_admission_fixture(monkeypatch)
    context["changed"] = paths
    captured = []

    def verify(spec, **kwargs):
        captured.append(spec)
        version = kwargs.pop("ruff_version")
        assert version["expected"] == version["actual"] == "ruff 0.17.3"
        assert version["exit_code"] == 0
        assert kwargs == {
            "repo_root": root,
            "evidence_root": tmp_path,
            "feature_publication_range": None,
        }
        assert spec.tests == runner.ARCH132_R3N_ADMISSION_TESTS
        assert spec.ruff_paths == (".",)
        assert (
            spec.authority_check is runner._arch134_r3n_prepublication_authority_check
        )
        return True, tmp_path / "report.json"

    monkeypatch.setattr(runner, "verify_checkpoint", verify)
    monkeypatch.setattr(
        runner,
        "_docs_only_prepublication_admission",
        lambda **_: pytest.fail("FULL took docs-only route"),
    )
    assert runner.prepublication_admission(repo_root=root, evidence_root=tmp_path) == (
        True,
        tmp_path / "report.json",
    )
    assert len(captured) == 1


@pytest.mark.parametrize("range_drift", [False, True])
def test_r3n_report_binds_verified_feature_range_and_rechecks_live_ref(
    monkeypatch, tmp_path, range_drift
):
    from scripts.current_source_authority import AuthorityResult, PublicationContext

    root = tmp_path / "repo"
    root.mkdir()
    state = {
        "head": "a" * 40,
        "tree": "b" * 40,
        "branch": runner.ARCH152_PM2D_B1_BRANCH,
        "porcelain": "",
    }
    route = PublicationRange(
        base="c" * 40,
        head=state["head"],
        tree=state["tree"],
        branch=runner.ARCH152_PM2D_B1_BRANCH,
        source="LOCAL_LIVE_FEATURE",
        changed_paths=(runner.ARCH152_PM2D_B1_SOURCE_PATHS[0],),
    )
    monkeypatch.setattr(runner, "_git_state", lambda _root: state.copy())
    monkeypatch.setattr(runner, "_source_gate_phase", lambda: "static")
    monkeypatch.setattr(runner, "_source_gate_shard", lambda: None)
    monkeypatch.setattr(runner, "_source_pytest_basetemp", lambda: tmp_path / "pytest")
    monkeypatch.setattr(runner, "range_from_record", lambda _root, _value: route)
    changed_route = replace(route, base="d" * 40)
    live_routes = iter((route, changed_route if range_drift else route))
    monkeypatch.setattr(
        runner,
        "local_feature_range",
        lambda *_args, **_kwargs: next(live_routes),
    )
    steps = (
        runner.Step("git_diff_check", ("git", "diff", "--check")),
        runner.Step("ruff_check", ("ruff", "check")),
        runner.Step("ruff_format", ("ruff", "format", "--check")),
    )
    monkeypatch.setattr(runner, "build_verification_steps", lambda *_, **__: steps)
    monkeypatch.setattr(
        runner,
        "run_verification_steps",
        lambda selected, execute: tuple(execute(step, False) for step in selected),
    )
    monkeypatch.setattr(
        runner, "_execute_step", lambda step, **_: _outcome(step.name, 0)
    )
    monkeypatch.setattr(
        runner,
        "evaluate_source_authority",
        lambda *_args, **_kwargs: AuthorityResult(
            PublicationContext.FEATURE,
            state["head"],
            state["tree"],
            (),
            (),
            route,
        ),
    )
    spec = runner.CheckpointSpec(
        name=runner.ARCH132_R3N_ADMISSION_NAME,
        description="test admission",
        tests=("tests/runtime/checkpoint_runner/test_ci.py",),
        ruff_paths=(".",),
        authority_check=lambda _: (),
    )

    passed, report_path = runner.verify_checkpoint(
        spec,
        repo_root=root,
        evidence_root=tmp_path / "evidence",
        ruff_version={"expected": "ruff 0.17.3", "actual": "ruff 0.17.3"},
        feature_publication_range=route,
    )

    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert passed is (not range_drift)
    if range_drift:
        assert report["identity_stable"] is False
        assert report["feature_publication_range"] is None
        assert any(
            "feature publication range changed during admission" in item
            for item in report["authority_failures"]
        )
    else:
        assert report["feature_publication_range"] == route.to_record()


def test_full_admission_executes_combined_checks_both_authorities_and_test_bundle(
    monkeypatch, tmp_path
):
    from scripts.current_source_authority import AuthorityResult

    root, _ = _r3n_admission_fixture(monkeypatch)
    contexts = []
    commands = []

    sessions = []

    def evaluate(repo, *, publication_context, checkpoints=None, session=None):
        if checkpoints is not None:
            assert len(checkpoints) == 1
            assert session is None
            failures = checkpoints[0].authority_check(repo)
        else:
            assert session is not None
            contexts.append(publication_context)
            sessions.append(session)
            failures = ()
        return AuthorityResult(
            publication_context, "a" * 40, "c" * 40, ("current",), failures
        )

    def execute(step, **kwargs):
        commands.append(step)
        return replace(_outcome(step.name, 0), argv=step.argv)

    monkeypatch.setattr(runner, "evaluate_source_authority", evaluate)
    monkeypatch.setattr(runner, "_execute_step", execute)
    monkeypatch.setattr(runner, "_source_pytest_basetemp", lambda: tmp_path / "pytest")
    passed, path = runner.prepublication_admission(
        repo_root=root, evidence_root=tmp_path / "evidence"
    )
    assert passed
    assert [step.name for step in commands] == [
        "git_diff_check",
        "ruff_check",
        "ruff_format",
        "pytest",
    ]
    assert contexts == list(runner.PublicationContext)
    assert len(sessions) == 2 and sessions[0] is sessions[1]
    report = json.loads(path.read_text())
    assert report["mode"] == "FULL"
    assert report["executed_tests"] == list(
        runner._prepublication_admission_tests(("scripts/checkpoint_runner.py",))
    )
    assert report["authority_checked"] and report["identity_stable"]


def test_docs_only_admission_real_git_range_never_launches_python(
    monkeypatch, tmp_path
):
    from scripts.current_source_authority import AuthorityResult

    from scripts import run_test_certification as certification

    root = tmp_path / "source"
    root.mkdir()

    def git(*args):
        return subprocess.run(
            ("git", *args), cwd=root, capture_output=True, text=True, check=True
        ).stdout.strip()

    git("init")
    git("config", "user.name", "Admission Test")
    git("config", "user.email", "admission@example.invalid")
    git("remote", "add", "origin", "https://github.com/callmedraken/ai-trading-bot.git")
    (root / "docs").mkdir()
    doc = root / "docs/example.md"
    doc.write_text("base\n")
    git("add", "--", "docs/example.md")
    git("commit", "-m", "base")
    base = git("rev-parse", "HEAD")
    base_tree = git("rev-parse", "HEAD^{tree}")
    git("checkout", "-b", "feature/test-suite-docs-regression")
    doc.write_text("candidate\n")
    git("add", "--", "docs/example.md")
    git("commit", "-m", "docs")
    head, tree = git("rev-parse", "HEAD"), git("rev-parse", "HEAD^{tree}")
    monkeypatch.setattr(runner, "_REPOSITORY_ROOT", root)
    monkeypatch.setattr(runner, "_remote_branch_head", lambda repo, branch: base)
    monkeypatch.setattr(
        runner,
        "_arch132_r3n_admission_authority_check",
        lambda repo: runner._prepublication_source(repo).failures,
    )
    contexts = []

    sessions = []

    def evaluate(repo, *, publication_context, session):
        assert session is not None
        contexts.append(publication_context)
        sessions.append(session)
        return AuthorityResult(publication_context, head, tree, ("current",), ())

    monkeypatch.setattr(runner, "evaluate_source_authority", evaluate)

    def forbidden(*a, **k):
        pytest.fail("docs-only attempted Python verification or protected dispatch")

    for name in (
        "verify_checkpoint",
        "build_verification_steps",
        "_source_pytest_basetemp",
        "preflight_checkpoint",
        "execute_checkpoint",
    ):
        monkeypatch.setattr(runner, name, forbidden)
    monkeypatch.setattr(certification, "main", forbidden)
    original_run = runner.subprocess.run
    calls = []

    def read_only(argv, **kwargs):
        assert argv[0] == "git" and argv[1] in {
            "rev-parse",
            "status",
            "remote",
            "merge-base",
            "diff",
        }
        if argv[1] == "remote":
            assert tuple(argv[2:]) == ("get-url", "origin")
        calls.append(tuple(argv))
        return original_run(argv, **kwargs)

    monkeypatch.setattr(runner.subprocess, "run", read_only)
    passed, path = runner.prepublication_admission(
        repo_root=root, evidence_root=tmp_path / "evidence"
    )
    report = json.loads(path.read_text())
    assert passed and report["identity_stable"]
    assert report["base"] == {"head": base, "tree": base_tree}
    assert (
        report["started_from"]["head"] == head
        and report["started_from"]["tree"] == tree
    )
    assert report["changed_paths"] == ["docs/example.md"]
    assert report["executed_tests"] == [] and contexts == list(
        runner.PublicationContext
    )
    assert len(sessions) == 2 and sessions[0] is sessions[1]
    assert ("git", "diff", "--check", base, head, "--") in calls


@pytest.mark.parametrize("failure", ["empty", "unknown", "origin"])
def test_public_admission_does_not_retry_rejected_source_as_full(
    monkeypatch, tmp_path, failure
):
    root, context = _r3n_admission_fixture(monkeypatch)
    if failure == "empty":
        context["changed"] = ()
    elif failure == "unknown":
        monkeypatch.setattr(runner, "classify_changed_paths", lambda _: "UNKNOWN")
    else:
        context["origin"] = "https://github.com/other/repository.git"
    monkeypatch.setattr(
        runner,
        "verify_checkpoint",
        lambda *a, **k: pytest.fail("rejected source retried as FULL"),
    )
    with pytest.raises(RuntimeError, match="general admission source rejected"):
        runner.prepublication_admission(
            repo_root=root, evidence_root=tmp_path / "evidence"
        )


@pytest.mark.parametrize("actual", ["ruff 0.15.21", "unavailable", "ruff 0.17.30"])
def test_full_admission_rejects_ruff_mismatch_before_verification(
    monkeypatch, tmp_path, actual
):
    root, _ = _r3n_admission_fixture(monkeypatch)
    monkeypatch.setattr(
        runner,
        "check_ruff_version",
        lambda *args: {"exit_code": 1, "expected": "ruff 0.17.3", "actual": actual},
    )
    monkeypatch.setattr(
        runner,
        "verify_checkpoint",
        lambda *args, **kwargs: pytest.fail("expensive gate started"),
    )
    with pytest.raises(RuntimeError, match=f"expected ruff 0.17.3; current {actual}"):
        runner.prepublication_admission(repo_root=root, evidence_root=tmp_path)


def _distributed_reuse_fixture():
    from copy import deepcopy

    args, responses, run, jobs, runs_path, jobs_path = _reuse_fixture()
    old_head = args["head"]
    historical_head = "01b837b6646d443a4bab118d47133be29c2aa5a8"
    historical_tree = "321a25e2279cb5b22e1d7634fe0f76990df12644"
    args["head"] = historical_head
    args["tree"] = historical_tree
    args["repo_root"] = Path(runner.__file__).resolve().parents[1]
    run["head_sha"] = historical_head
    for job in jobs:
        job["head_sha"] = historical_head
    prefix = "repos/callmedraken/ai-trading-bot"
    responses.pop(f"{prefix}/git/commits/{old_head}", None)
    responses[f"{prefix}/git/commits/{historical_head}"] = {
        "sha": historical_head,
        "tree": {"sha": historical_tree},
    }
    response_runs_path = next(
        key
        for key in responses
        if key.startswith(f"{prefix}/actions/workflows/456/runs?")
    )
    responses.pop(response_runs_path)
    runs_path = (
        f"{prefix}/actions/workflows/456/runs?head_sha={historical_head}"
        "&event=push&per_page=100"
    )
    responses[runs_path] = {"total_count": 1, "workflow_runs": [run]}
    ref = responses[f"{prefix}/git/ref/heads/develop"]
    ref["object"]["sha"] = historical_head
    responses[f"{prefix}/actions/runs/100"]["head_sha"] = historical_head
    canonical = jobs[2]
    lanes = []
    for index, name in enumerate(HISTORICAL_FULL_JOB_NAMES, start=1):
        job = deepcopy(canonical)
        job["id"] = 1000 + index
        job["name"] = name
        lanes.append(job)
    canonical["conclusion"] = "skipped"
    canonical["steps"] = []
    jobs.extend(lanes)
    responses[jobs_path]["total_count"] = len(jobs)
    return args, responses, run, jobs, runs_path, jobs_path


def test_historical_full_reuse_retains_all_seven_source_proven_jobs():
    args, _, _, jobs, _, _ = _distributed_reuse_fixture()
    result = runner.find_reusable_ci_certification(runner._checkpoint_specs(), **args)
    assert result["reuse"] is True
    assert result["jobs"] == jobs
    assert result["full_lane_jobs"] == list(HISTORICAL_FULL_JOB_NAMES)


@pytest.mark.parametrize("mutation", ["duplicate", "non_positive"])
def test_exact_full_reuse_requires_distinct_positive_lane_job_ids(mutation):
    args, _responses, _run, jobs, _runs_path, _jobs_path = _distributed_reuse_fixture()
    lane_jobs = [job for job in jobs if job["name"] in HISTORICAL_FULL_JOB_NAMES]
    if mutation == "duplicate":
        lane_jobs[-1]["id"] = lane_jobs[0]["id"]
    else:
        lane_jobs[-1]["id"] = 0

    result = runner.find_reusable_ci_certification(runner._checkpoint_specs(), **args)
    assert result["reuse"] is False


@pytest.mark.parametrize(
    "selected_checkpoint",
    [runner.ARCH152_PM1_NAME, runner.ARCH152_PM2D_B1_NAME],
)
@pytest.mark.parametrize("attempt", [1, 2])
def test_current_b1_full_retry_projection_uses_exact_route_proof(
    monkeypatch, selected_checkpoint, attempt
):
    args, responses, run, jobs, _runs_path, _jobs_path = _distributed_reuse_fixture()
    branch = runner.ARCH152_PM2D_B1_BRANCH
    run["head_branch"] = branch
    detail = responses[f"repos/{runner.SOURCE_REPOSITORY}/actions/runs/{run['id']}"]
    detail["head_branch"] = branch
    run["run_attempt"] = attempt
    detail["run_attempt"] = attempt
    jobs[2]["name"] = runner.REVIEWED_SKIPPED_CERTIFICATION_JOB
    if attempt == 2:
        initial_jobs_path = (
            f"repos/{runner.SOURCE_REPOSITORY}/actions/runs/{run['id']}/"
            "attempts/1/jobs?per_page=100"
        )
        current_jobs_path = initial_jobs_path.replace("/attempts/1/", "/attempts/2/")
        responses[current_jobs_path] = responses.pop(initial_jobs_path)
        for job in jobs:
            job["run_attempt"] = 2
    invocations = []
    route = {
        "artifact_id": 7001,
        "range": {
            "head": args["head"],
            "tree": args["tree"],
            "branch": branch,
            "base": "c" * 40,
            "source": "GITHUB_PUSH",
            "changed_paths": ["src/route-owned.py"],
        },
        "checkpoint": selected_checkpoint,
        "profile": "full",
    }

    def verify_route(lookup, **kwargs):
        invocations.append((lookup, kwargs))
        return route

    monkeypatch.setattr(runner, "verify_source_static_publication_route", verify_route)
    result = runner.find_reusable_ci_certification(runner._checkpoint_specs(), **args)

    assert result["reuse"] is True
    assert result["profile"] == "full"
    assert len(invocations) == 1
    assert invocations[0][1]["run"]["run_attempt"] == attempt


def test_current_b1_retry_projection_rejects_missing_route_artifact(monkeypatch):
    args, responses, run, _jobs, _runs_path, _jobs_path = _distributed_reuse_fixture()
    branch = runner.ARCH152_PM2D_B1_BRANCH
    run["head_branch"] = branch
    responses[f"repos/{runner.SOURCE_REPOSITORY}/actions/runs/{run['id']}"][
        "head_branch"
    ] = branch
    monkeypatch.setattr(
        runner,
        "verify_source_static_publication_route",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            ValueError("source-static artifact is missing")
        ),
    )

    result = runner.find_reusable_ci_certification(runner._checkpoint_specs(), **args)

    assert result["reuse"] is False


@pytest.mark.parametrize(
    "mutation",
    [
        "missing",
        "duplicate",
        "malformed",
        "extra",
        "failure",
        "timeout",
        "over_budget",
        "missing_hygiene",
        "missing_functional",
        "attempt_two",
        "job_attempt",
        "job_sha",
        "job_run",
        "route_executed",
        "wrong_profile",
        "duplicate_id",
        "missing_id",
        "static_failed",
        "active_failed",
        "gate_failed",
        "truncated",
        "tree",
        "branch",
        "event",
    ],
)
def test_current_full_reuse_rejects_incomplete_or_ambiguous_evidence(mutation):
    from copy import deepcopy

    args, responses, run, jobs, runs_path, jobs_path = _distributed_reuse_fixture()
    lane = jobs[-1]
    if mutation == "missing":
        jobs.pop()
    elif mutation == "duplicate":
        jobs.append(deepcopy(lane))
    elif mutation == "malformed":
        lane["name"] = "certification-full (broad-07)"
    elif mutation == "extra":
        extra = deepcopy(lane)
        extra["name"] = "certification-full (broad-8)"
        jobs.append(extra)
    elif mutation in ("failure", "timeout"):
        lane["conclusion"] = "failure" if mutation == "failure" else "timed_out"
    elif mutation == "over_budget":
        lane["steps"][-1]["conclusion"] = "failure"
    elif mutation in ("missing_hygiene", "missing_functional"):
        lane["steps"].pop(-1 if mutation == "missing_hygiene" else 0)
    elif mutation == "attempt_two":
        run["run_attempt"] = responses[
            "repos/callmedraken/ai-trading-bot/actions/runs/100"
        ]["run_attempt"] = 2
    elif mutation in ("job_attempt", "job_sha", "job_run"):
        lane[
            {"job_attempt": "run_attempt", "job_sha": "head_sha", "job_run": "run_id"}[
                mutation
            ]
        ] = 2
    elif mutation == "route_executed":
        jobs[2]["conclusion"] = "success"
    elif mutation == "wrong_profile":
        jobs[2]["name"] = jobs[2]["name"].replace(" / full)", " / robinhood)")
    elif mutation in ("static_failed", "active_failed", "gate_failed"):
        jobs[{"static_failed": 0, "active_failed": 1, "gate_failed": 4}[mutation]][
            "conclusion"
        ] = "failure"
    elif mutation == "tree":
        responses[f"repos/callmedraken/ai-trading-bot/git/commits/{args['head']}"][
            "tree"
        ]["sha"] = "c" * 40
    elif mutation == "branch":
        run["head_branch"] = "feature/research-unknown"
    elif mutation == "event":
        run["event"] = "workflow_dispatch"
    elif mutation == "duplicate_id":
        lane["id"] = jobs[-2]["id"]
    elif mutation == "missing_id":
        del lane["id"]
    responses[jobs_path]["total_count"] = 101 if mutation == "truncated" else len(jobs)
    assert (
        runner.find_reusable_ci_certification(runner._checkpoint_specs(), **args)[
            "reuse"
        ]
        is False
    )


def test_current_full_reuse_rejects_old_shared_runner_topology():
    args, *_ = _reuse_fixture()
    assert (
        runner.find_reusable_ci_certification(runner._checkpoint_specs(), **args)[
            "reuse"
        ]
        is False
    )


def test_current_full_reuse_accepts_exact_literal_skipped_job_name():
    args, _, _, jobs, _, _ = _distributed_reuse_fixture()
    jobs[2]["name"] = runner.REVIEWED_SKIPPED_CERTIFICATION_JOB
    result = runner.find_reusable_ci_certification(runner._checkpoint_specs(), **args)
    assert result["reuse"] is True
    assert result["jobs"] == jobs


def test_skipped_full_matrix_does_not_require_topology_source_for_robinhood(
    monkeypatch,
):
    from scripts import distributed_full

    args, _, _, _, _, _ = _reuse_fixture("robinhood")
    monkeypatch.setattr(
        distributed_full,
        "checked_full_topology_for_source",
        lambda *_args, **_kwargs: pytest.fail(
            "skipped FULL matrix read source topology"
        ),
    )
    result = runner.find_reusable_ci_certification(runner._checkpoint_specs(), **args)
    assert result["reuse"] is True


def test_current_distributed_full_workflow_is_exact_and_isolated():
    from scripts.distributed_full import (
        FULL_DETACHED_BRANCH_BOOTSTRAP,
        predecessor_workflow,
    )

    root = Path(runner.__file__).resolve().parents[1]
    workflow = (root / ".github/workflows/checkpoint-source-gates.yml").read_text()
    assert runner._arch134_current_batch_workflow_is_reviewed(workflow)
    matrix = workflow.split("  certification-full:\n", 1)[1].split(
        "  source-gates:\n", 1
    )[0]
    assert "    needs: source-static\n" in matrix
    assert "    runs-on: windows-latest\n" in matrix
    assert "      fail-fast: false\n" in matrix
    assert (
        "        lane: ["
        + ", ".join(str(index) for index in range(1, len(FULL_LANE_NAMES) + 1))
        + "]\n"
    ) in matrix
    assert "          ref: ${{ github.sha }}" in matrix
    assert (
        "".join(
            "          " + line + "\n"
            for line in FULL_DETACHED_BRANCH_BOOTSTRAP.splitlines()
        )
        in matrix
    )
    assert "([string](git branch --show-current)).Trim()" not in matrix
    assert "              --lane $env:FULL_LANE `" in matrix
    artifact = "canonical-certification-full-broad-${{ matrix.lane }}"
    assert matrix.count("name: " + artifact) == 1
    assert len(
        {
            artifact.replace("${{ matrix.lane }}", str(i))
            for i in range(1, len(FULL_LANE_NAMES) + 1)
        }
    ) == len(FULL_LANE_NAMES)
    assert FULL_TOPOLOGY_VERSION == "distributed-full-v2"
    assert "if ($Wall -ge 300) {" in matrix
    predecessor = predecessor_workflow(
        runner._project_current_pm_sync_workflow_to_predecessor(workflow)
    )
    assert "certification-full" not in predecessor
    assert not runner._arch134_current_batch_workflow_is_reviewed(predecessor)


def test_p4_workflow_projection_preserves_historical_owner_and_fails_closed():
    root = Path(runner.__file__).resolve().parents[1]
    workflow_path = root / ".github/workflows/checkpoint-source-gates.yml"
    workflow = workflow_path.read_text(encoding="utf-8")
    source = (root / "scripts/checkpoint_runner.py").read_text(encoding="utf-8")
    functions = {
        node.name: node
        for node in ast.parse(source).body
        if isinstance(node, ast.FunctionDef)
    }
    names = (
        "_arch134_current_batch_workflow_is_reviewed",
        "_arch134_readonly_diagnostic_batch_workflow_successor",
    )
    for name in names:
        expected = runner.ARCH134_READONLY_DIAGNOSTIC_NEW_AST_PINS[name]
        assert ownership.current_owner(name) == "checkpoint_runner"
        assert ownership.classify_path(name) is ownership.PinClass.CURRENT_MUTABLE
        assert ownership.ast_matches(root, name, functions[name], expected)

    p4_row = "              " + runner.ARCH147_P4_NAME + " `\n"
    assert workflow.count(p4_row) == 1
    predicates = (
        runner._arch134_current_batch_workflow_is_reviewed,
        runner._batch_workflow_is_reviewed,
    )
    for predicate in predicates:
        assert predicate(workflow)
        assert not predicate(workflow.replace(p4_row, "", 1))
        assert not predicate(workflow.replace(p4_row, p4_row + p4_row, 1))
        assert not predicate(
            workflow.replace(
                p4_row,
                "              " + runner.ARCH147_P4_NAME + "\n",
                1,
            )
        )


def test_p4_gui_dependency_is_installed_in_supported_execution_jobs():
    root = Path(runner.__file__).resolve().parents[1]
    workflow = (root / ".github/workflows/checkpoint-source-gates.yml").read_text(
        encoding="utf-8"
    )

    def job_section(name: str) -> str:
        start_marker = f"  {name}:\n"
        start = workflow.index(start_marker)
        remainder = workflow[start + len(start_marker) :]
        next_job = re.search(r"\n  [a-z][a-z0-9-]*:\n", remainder)
        if next_job is None:
            return workflow[start:]
        return workflow[start : start + len(start_marker) + next_job.start()]

    def installed_packages(section: str) -> set[str]:
        packages: set[str] = set()
        for match in re.finditer(
            r"(?ms)^\s*python -m pip install --disable-pip-version-check `\n"
            r"(?P<arguments>(?:\s+\"[^\"]+\"(?: `)?\n)+)",
            section,
        ):
            packages.update(re.findall(r"\"([^\"]+)\"", match.group("arguments")))
        return packages

    gui_jobs = (
        "active-tests",
        "full-tests",
        "certification-tests",
        "certification-full",
    )
    for job in gui_jobs:
        assert "PySide6>=6.10.1,<6.11" in installed_packages(job_section(job))

    assert "PySide6>=6.10.1,<6.11" not in installed_packages(
        job_section("source-static")
    )


@pytest.mark.parametrize(
    "old,new",
    [
        (
            "lane: [1, 2, 3, 4, 5, 6, 7, 8, 9]",
            "lane: [1, 2, 3, 4, 5, 6, 7, 8, 8]",
        ),
        ("fail-fast: false", "fail-fast: true"),
        ("--lane $env:FULL_LANE", "--lane 1"),
        ("--ci-source-static", "--plan"),
        ("ref: ${{ github.sha }}", "ref: ${{ github.ref_name }}"),
        (
            "$CurrentBranchLines = @(git branch --show-current)",
            "$CurrentBranchLines = git branch --show-current",
        ),
        (
            "if ($CurrentBranchLines.Count -eq 0)",
            "if ($CurrentBranchLines.Count -eq 1)",
        ),
        (
            "elseif ($CurrentBranchLines.Count -eq 1)",
            "elseif ($CurrentBranchLines.Count -ge 1)",
        ),
        ("throw 'Ambiguous certification checkout branch output'", "# accept"),
        ("throw 'Failed to inspect certification checkout branch'", "# accept"),
        ("if ($CurrentBranch -ne '')", "if ($false)"),
        (
            "name: canonical-certification-full-broad-${{ matrix.lane }}",
            "name: canonical-certification-full",
        ),
        (
            "SOURCE_STATIC_RESULT: ${{ needs.source-static.result }}",
            "SOURCE_STATIC_RESULT: success",
        ),
        ('test "$FULL_CERT_RESULT" = "success"', "true"),
    ],
)
def test_current_distributed_workflow_mutations_fail_closed(old, new):
    root = Path(runner.__file__).resolve().parents[1]
    workflow = (root / ".github/workflows/checkpoint-source-gates.yml").read_text()
    assert old in workflow
    assert not runner._arch134_current_batch_workflow_is_reviewed(
        workflow.replace(old, new)
    )


@pytest.mark.parametrize(
    "matrix_result,passed",
    [
        ("success", True),
        ("failure", False),
        ("cancelled", False),
        ("timed_out", False),
        ("skipped", False),
    ],
)
def test_actual_full_aggregate_requires_every_matrix_lane(matrix_result, passed):
    import os
    import shutil
    import textwrap

    root = Path(runner.__file__).resolve().parents[1]
    workflow = (root / ".github/workflows/checkpoint-source-gates.yml").read_text()
    script = textwrap.dedent(
        workflow.split("  source-gates:\n", 1)[1].split("        run: |\n", 1)[1]
    )
    bash = (
        str(Path(shutil.which("git")).resolve().parents[1] / "bin/bash.exe")
        if os.name == "nt"
        else shutil.which("bash")
    )
    env = {
        **os.environ,
        "STATIC_RESULT": "success",
        "MODE": "FULL",
        "ROUTE": "ACTIVE",
        "CERT_PROFILE": "full",
        "REUSE": "false",
        "REUSE_CLASS": "",
        "CHECKPOINT": "",
        "ACTIVE_RESULT": "success",
        "ACTIVE_COVERAGE_RESULT": "skipped",
        "FULL_RESULT": "skipped",
        "CERT_RESULT": "skipped",
        "FULL_CERT_RESULT": matrix_result,
        "EVENT": "push",
        "REF": "refs/heads/feature/research-example",
    }
    result = subprocess.run(
        (bash, "-c", script), env=env, capture_output=True, text=True
    )
    assert (result.returncode == 0) == passed, result.stderr


@pytest.mark.skipif(os.name != "nt", reason="requires real Windows PowerShell 5.1")
def test_full_detached_bootstrap_native_empty_stdout(tmp_path):
    from scripts.distributed_full import FULL_DETACHED_BRANCH_BOOTSTRAP

    powershell = shutil.which("powershell.exe")
    assert powershell is not None, "Windows admission requires powershell.exe"
    git = shutil.which("git")
    assert git is not None, "Windows admission requires real Git"
    repo = tmp_path / "repo"
    repo.mkdir()
    # Discard ambient repository selectors so both the real temporary repository
    # and the intentional non-repository failure exercise their own cwd.
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.upper().startswith("GIT_")
    }
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)

    def run_git(*args):
        return subprocess.run(
            (git, *args),
            cwd=repo,
            env=env,
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        ).stdout.strip()

    run_git("init")
    run_git("config", "user.name", "Native bootstrap regression")
    run_git("config", "user.email", "native-bootstrap@example.invalid")
    run_git("config", "commit.gpgsign", "false")
    (repo / "tracked.txt").write_text("native regression\n", encoding="utf-8")
    run_git("add", "--", "tracked.txt")
    run_git("commit", "-m", "native regression")
    head = run_git("rev-parse", "HEAD")
    branch = run_git("branch", "--show-current")
    assert branch

    script = tmp_path / "bootstrap.ps1"
    script.write_text(
        "Set-StrictMode -Version Latest\n$ErrorActionPreference = 'Stop'\n"
        "if ($PSVersionTable.PSVersion.Major -ne 5) {\n"
        "    throw 'Expected Windows PowerShell 5.1'\n}\n"
        + FULL_DETACHED_BRANCH_BOOTSTRAP
        + "if ($CurrentBranch -cne '') { throw 'Expected exact empty identity' }\n"
        + "if ($CurrentBranchLines.Count -ne 0) {\n"
        + "    throw 'Expected zero native lines'\n}\n"
        + "Write-Output 'DETACHED_NATIVE_EMPTY_PASS'\n",
        encoding="utf-8",
    )

    def run_ps(cwd, path=script):
        return subprocess.run(
            (powershell, "-NoProfile", "-NonInteractive", "-File", str(path)),
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )

    attached = run_ps(repo)
    assert attached.returncode != 0
    assert f"Certification branch mismatch: {branch}" in attached.stderr
    assert "DETACHED_NATIVE_EMPTY_PASS" not in attached.stdout

    run_git("checkout", "--detach", head)
    assert run_git("rev-parse", "HEAD") == head
    assert run_git("branch", "--show-current") == ""
    legacy = tmp_path / "legacy.ps1"
    legacy.write_text(
        "$ErrorActionPreference = 'Stop'\n"
        "$CurrentBranch = ([string](git branch --show-current)).Trim()\n",
        encoding="utf-8",
    )
    failed_legacy = run_ps(repo, legacy)
    assert failed_legacy.returncode != 0
    assert "null-valued expression" in failed_legacy.stderr

    detached = run_ps(repo)
    assert detached.returncode == 0, detached.stderr
    assert detached.stdout.strip() == "DETACHED_NATIVE_EMPTY_PASS"

    # Real native Git failure: the cwd is outside any repository, not a fake
    # executable, a supplied $null, or a substituted native command.
    outside = tmp_path / "not-a-repository"
    outside.mkdir()
    failed = run_ps(outside)
    assert failed.returncode != 0
    assert "Failed to inspect certification checkout branch" in failed.stderr
    assert "DETACHED_NATIVE_EMPTY_PASS" not in failed.stdout


def _current_canonical_attempt_fixture(profile, attempt):
    fixture = (
        _current_distributed_reuse_fixture()
        if profile == "full"
        else _reuse_fixture(profile)
    )
    args, responses, run, jobs, runs_path, jobs_path = fixture
    if profile == "robinhood":
        jobs.append(
            {
                "name": "certification-full (broad-" + "$" + "{{ matrix.lane }})",
                "status": "completed",
                "conclusion": "skipped",
                "steps": [],
                "run_id": run["id"],
                "head_sha": args["head"],
                "run_attempt": attempt,
            }
        )
    run["run_attempt"] = attempt
    responses["repos/callmedraken/ai-trading-bot/actions/runs/100"]["run_attempt"] = (
        attempt
    )
    for job in jobs:
        job["run_attempt"] = attempt
        # Carried jobs keep original timestamps in the current-attempt view.
        job["started_at"] = "2026-10-28T01:00:00Z"
        job["completed_at"] = "2026-10-28T01:01:00Z"
    page = responses.pop(jobs_path)
    jobs_path = jobs_path.replace("/attempts/1/", f"/attempts/{attempt}/")
    page["total_count"] = len(jobs)
    responses[jobs_path] = page
    return args, responses, run, jobs, runs_path, jobs_path


def _current_distributed_reuse_fixture():
    from copy import deepcopy

    args, responses, run, jobs, runs_path, jobs_path = _distributed_reuse_fixture()
    old_head = args["head"]
    head = "e" * 40
    tree = "f" * 40
    args["head"] = head
    args["tree"] = tree
    args["_full_topology_git_output"] = _current_topology_git_output(head, tree)
    run["head_sha"] = head
    for job in jobs:
        job["head_sha"] = head
    prefix = "repos/callmedraken/ai-trading-bot"
    responses.pop(f"{prefix}/git/commits/{old_head}", None)
    responses[f"{prefix}/git/commits/{head}"] = {
        "sha": head,
        "tree": {"sha": tree},
    }
    old_runs_path = next(
        key
        for key in responses
        if key.startswith(f"{prefix}/actions/workflows/456/runs?")
    )
    responses.pop(old_runs_path)
    runs_path = old_runs_path.replace(old_head, head)
    responses[runs_path] = {"total_count": 1, "workflow_runs": [run]}
    responses[f"{prefix}/actions/runs/{run['id']}"]["head_sha"] = head
    responses[f"{prefix}/git/ref/heads/develop"]["object"]["sha"] = head

    canonical = next(
        job for job in jobs if job["name"].startswith("certification-tests (")
    )
    canonical["conclusion"] = "skipped"
    canonical["steps"] = []
    jobs[:] = [
        job for job in jobs if not job["name"].startswith("certification-full (")
    ]
    for index, name in enumerate(FULL_JOB_NAMES, start=1):
        lane = deepcopy(canonical)
        lane.update(
            {
                "id": 2000 + index,
                "name": name,
                "conclusion": "success",
                "steps": [
                    {
                        "name": "Run canonical certification profile",
                        "status": "completed",
                        "conclusion": "success",
                    },
                    {
                        "name": "Enforce canonical certification hygiene budget",
                        "status": "completed",
                        "conclusion": "success",
                    },
                ],
            }
        )
        jobs.append(lane)
    skipped_ac = deepcopy(canonical)
    skipped_ac.update(
        {
            "id": 2999,
            "name": "active-coverage-from-full",
            "status": "completed",
            "conclusion": "skipped",
            "steps": [],
        }
    )
    jobs.append(skipped_ac)
    responses[jobs_path]["total_count"] = len(jobs)
    return args, responses, run, jobs, runs_path, jobs_path


def _current_topology_git_output(head, tree):
    source = (
        "FULL_TOPOLOGY_VERSION = 'distributed-full-v2'\n"
        "FULL_LANE_COUNT = 9\n"
        "FULL_LANE_NAMES = tuple(\n"
        "    f'broad-{index}' for index in range(1, FULL_LANE_COUNT + 1)\n"
        ")\n"
    )
    root = Path(runner.__file__).resolve().parents[1]
    workflow = (root / ".github/workflows/checkpoint-source-gates.yml").read_text(
        encoding="utf-8"
    )

    def read(_repo, *args):
        if args == ("show", "-s", "--format=%T", head):
            return tree
        if args == ("show", f"{head}:scripts/run_test_certification.py"):
            return source
        if args == ("show", f"{head}:.github/workflows/checkpoint-source-gates.yml"):
            return workflow
        raise AssertionError(args)

    return read


@pytest.mark.parametrize("profile", ["full", "robinhood"])
@pytest.mark.parametrize("attempt", [1, 2])
def test_current_canonical_reuse_accepts_original_or_one_reviewed_retry(
    profile, attempt
):
    from copy import deepcopy

    args, responses, run, jobs, _, _ = _current_canonical_attempt_fixture(
        profile, attempt
    )
    preserved = deepcopy(responses)
    result = runner.find_reusable_ci_certification(runner._checkpoint_specs(), **args)
    assert result["reuse"] is True
    assert result["run_attempt"] == attempt and result["run"] == run
    assert result["jobs"] == jobs
    assert all(job["run_attempt"] == attempt for job in result["jobs"])
    assert responses == preserved
    assert all(job["started_at"] == "2026-10-28T01:00:00Z" for job in result["jobs"])
    if profile == "full":
        assert result["full_lane_jobs"] == list(FULL_JOB_NAMES)
        assert result["full_topology_version"] == FULL_TOPOLOGY_VERSION
        assert len(
            [job for job in result["jobs"] if job["name"] in FULL_JOB_NAMES]
        ) == len(FULL_JOB_NAMES)
        assert (
            next(job for job in result["jobs"] if job["name"] == "full-tests")[
                "conclusion"
            ]
            == "skipped"
        )


def test_current_nine_lane_source_rejects_historical_seven_job_page():
    args, responses, _run, jobs, _runs_path, jobs_path = (
        _current_distributed_reuse_fixture()
    )
    current_lanes = [job for job in jobs if job["name"] in FULL_JOB_NAMES]
    for job in current_lanes[-2:]:
        jobs.remove(job)
    responses[jobs_path]["total_count"] = len(jobs)
    result = runner.find_reusable_ci_certification(runner._checkpoint_specs(), **args)
    assert result["reuse"] is False


@pytest.mark.parametrize("profile", ["full", "robinhood"])
@pytest.mark.parametrize(
    "mutation",
    [
        "sha",
        "ref",
        "workflow",
        "repository",
        "event",
        "tree",
        "missing_static",
        "failed_static",
        "missing_lane",
        "failed_lane",
        "malformed_lane",
        "duplicate_lane",
        "hygiene",
        "active",
        "gate",
        "job_attempt",
        "detail_attempt",
        "attempt_three",
    ],
)
def test_current_reviewed_retry_rejects_incomplete_or_wrong_provenance(
    profile, mutation
):
    from copy import deepcopy

    args, responses, run, jobs, _, jobs_path = _current_canonical_attempt_fixture(
        profile, 2
    )
    prefix = "repos/callmedraken/ai-trading-bot"
    detail = responses[f"{prefix}/actions/runs/100"]
    lane = next(
        job
        for job in jobs
        if (
            job["name"].startswith("certification-full (broad-")
            if profile == "full"
            else job["name"].startswith("certification-tests (")
        )
    )
    if mutation in {"sha", "ref", "workflow", "event", "repository"}:
        key, value = {
            "sha": ("head_sha", "c" * 40),
            "ref": ("head_branch", "feature/research-wrong"),
            "workflow": ("workflow_id", 999),
            "event": ("event", "workflow_dispatch"),
            "repository": ("repository", {"id": 999, "full_name": "other/repo"}),
        }[mutation]
        run[key] = detail[key] = value
    elif mutation == "tree":
        responses[f"{prefix}/git/commits/{args['head']}"]["tree"]["sha"] = "c" * 40
    elif mutation == "missing_static":
        jobs.remove(next(job for job in jobs if job["name"] == "source-static"))
    elif mutation in {"failed_static", "active", "gate"}:
        name = {
            "failed_static": "source-static",
            "active": "active-tests",
            "gate": "source-gates",
        }[mutation]
        next(job for job in jobs if job["name"] == name)["conclusion"] = "failure"
    elif mutation == "missing_lane":
        jobs.remove(lane)
    elif mutation == "failed_lane":
        lane["conclusion"] = "failure"
    elif mutation == "malformed_lane":
        lane["name"] += " malformed"
    elif mutation == "duplicate_lane":
        jobs.append(deepcopy(lane))
    elif mutation == "hygiene":
        lane["steps"][-1]["conclusion"] = "failure"
    elif mutation == "job_attempt":
        lane["run_attempt"] = 1
    elif mutation == "detail_attempt":
        detail["run_attempt"] = 1
    elif mutation == "attempt_three":
        run["run_attempt"] = detail["run_attempt"] = 3
        for job in jobs:
            job["run_attempt"] = 3
        responses[jobs_path.replace("/attempts/2/", "/attempts/3/")] = responses.pop(
            jobs_path
        )
        jobs_path = jobs_path.replace("/attempts/2/", "/attempts/3/")
    responses[jobs_path]["total_count"] = len(jobs)
    assert (
        runner.find_reusable_ci_certification(runner._checkpoint_specs(), **args)[
            "reuse"
        ]
        is False
    )
