from __future__ import annotations

import atexit
import json
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import replace
from pathlib import Path
from xml.etree import ElementTree

import pytest

from scripts import checkpoint_runner as runner
from scripts import current_source_authority as current

from .helpers import _outcome


def _git(root: Path, *arguments: str) -> str:
    completed = subprocess.run(
        ("git", *arguments),
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "GIT_AUTHOR_DATE": "2026-12-01T00:00:00+00:00",
            "GIT_COMMITTER_DATE": "2026-12-01T00:00:00+00:00",
        },
    )
    return completed.stdout.strip()


_PAR3_TEMPLATE_ROOT: Path | None = None
_PAR3_BASE_TEMPLATE: Path | None = None
_PAR3_RANGE_TEMPLATES: dict[
    tuple[tuple[str, ...], tuple[str, ...]], tuple[Path, dict[str, object]]
] = {}


def _par3_template_root() -> Path:
    global _PAR3_TEMPLATE_ROOT
    if _PAR3_TEMPLATE_ROOT is None:
        root = Path(tempfile.mkdtemp(prefix="wsA-par3-templates-"))
        atexit.register(shutil.rmtree, root, True)
        _PAR3_TEMPLATE_ROOT = root
    return _PAR3_TEMPLATE_ROOT


def _par3_base_template() -> Path:
    global _PAR3_BASE_TEMPLATE
    if _PAR3_BASE_TEMPLATE is None:
        base_dir = _par3_template_root() / "base"
        base_dir.mkdir(parents=True, exist_ok=True)
        _git(base_dir, "init", "--quiet")
        _git(base_dir, "config", "user.email", "par3@example.invalid")
        _git(base_dir, "config", "user.name", "PAR3 tests")
        _git(
            base_dir,
            "remote",
            "add",
            "origin",
            "https://github.com/callmedraken/ai-trading-bot.git",
        )
        _git(base_dir, "checkout", "-b", runner.ARCH152_PM_PAR2_BRANCH)
        (base_dir / "README.md").write_text("base\n", encoding="utf-8")
        _git(base_dir, "add", "README.md")
        _git(base_dir, "commit", "--quiet", "-m", "base")
        _PAR3_BASE_TEMPLATE = base_dir
    return _PAR3_BASE_TEMPLATE


def _par3_range(
    root: Path,
    paths: tuple[str, ...],
    *,
    prior_paths: tuple[str, ...] = (),
) -> current.PublicationRange:
    key = (tuple(paths), tuple(prior_paths))
    cached = _PAR3_RANGE_TEMPLATES.get(key)
    if cached is None:
        template_dir = _par3_template_root() / f"range-{len(_PAR3_RANGE_TEMPLATES)}"
        shutil.copytree(_par3_base_template(), template_dir)
        if prior_paths:
            for relative in prior_paths:
                target = template_dir / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text("prior publication fixture\n", encoding="utf-8")
            _git(template_dir, "add", "--", *prior_paths)
            _git(template_dir, "commit", "--quiet", "-m", "prior publication")
        base = _git(template_dir, "rev-parse", "HEAD")
        for relative in paths:
            target = template_dir / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            contents = (
                "def test_par3_fixture():\n    assert True\n"
                if relative.startswith("tests/")
                else "PAR3 fixture\n"
            )
            target.write_text(contents, encoding="utf-8")
        _git(template_dir, "add", "--", *paths)
        _git(template_dir, "commit", "--quiet", "-m", "PAR3 completion")
        changed_paths = tuple(
            _git(template_dir, "diff", "--name-only", base, "HEAD").splitlines()
        )
        record = {
            "base": base,
            "head": _git(template_dir, "rev-parse", "HEAD"),
            "tree": _git(template_dir, "rev-parse", "HEAD^{tree}"),
            "branch": runner.ARCH152_PM_PAR2_BRANCH,
            "source": "LOCAL_LIVE_FEATURE",
            "changed_paths": list(changed_paths),
        }
        _PAR3_RANGE_TEMPLATES[key] = (template_dir, record)
        cached = (template_dir, record)
    template_dir, record = cached
    shutil.copytree(template_dir, root, dirs_exist_ok=True)
    return current.PublicationRange(
        base=str(record["base"]),
        head=str(record["head"]),
        tree=str(record["tree"]),
        branch=str(record["branch"]),
        source=str(record["source"]),
        changed_paths=tuple(record["changed_paths"]),
    )


def _par8_r_c1_range(root: Path, monkeypatch) -> current.PublicationRange:
    route = _par3_range(
        root, tuple(sorted(runner.ARCH152_PM_PAR8_R_C1_CORRECTION_PATHS))
    )
    monkeypatch.setattr(runner, "ARCH152_PM_PAR3_BASE", route.base)
    monkeypatch.setattr(runner, "ARCH152_PM_PAR8_R_C1_PREDECESSOR", route.base)
    return route


def _par8_r_c2_range(
    root: Path,
    monkeypatch,
    *,
    paths: tuple[str, ...] | None = None,
) -> current.PublicationRange:
    route = _par3_range(
        root,
        paths
        if paths is not None
        else tuple(sorted(runner.ARCH152_PM_PAR8_R_C2_CORRECTION_PATHS)),
    )
    monkeypatch.setattr(runner, "ARCH152_PM_PAR3_BASE", route.base)
    monkeypatch.setattr(runner, "ARCH152_PM_PAR8_R_C2_PREDECESSOR", route.base)
    return route


_PAR5_C1_PUBLICATION_PATHS = (
    "docs/architecture/132-tiered-certification-profiles.md",
    "docs/validation/arch146-b-historical-research-acquisition-custody-plan.md",
    "scripts/run_test_certification.py",
    "tests/scripts/certification_runner/fixtures/full_timing_calibration_pm_par5_c1.json",
    "tests/scripts/certification_runner/test_lanes.py",
)
_PM_SYNC_C1_T1_PUBLICATION_PATHS = (
    "docs/architecture/132-tiered-certification-profiles.md",
    "scripts/checkpoint_runner.py",
    "scripts/run_test_certification.py",
    "tests/runtime/checkpoint_runner/test_arch152_pm_par2.py",
    "tests/scripts/certification_runner/fixtures/full_timing_calibration_pm_sync_c1_t1.json",
    "tests/scripts/certification_runner/test_lanes.py",
)
_PM_SYNC_C1_T1_UNRELATED_FIXTURE_PATH = (
    "tests/scripts/certification_runner/fixtures/"
    "full_timing_calibration_unreviewed.json"
)
_PM_SYNC_C1_T2_PUBLICATION_PATHS = (
    "AGENTS.md",
    ".github/workflows/checkpoint-source-gates.yml",
    "docs/AI_DEVELOPMENT_WORKFLOW.md",
    "docs/architecture/132-tiered-certification-profiles.md",
    "docs/architecture/134-current-authority-historical-decoupling.md",
    "scripts/checkpoint_runner.py",
    "scripts/current_source_authority.py",
    "scripts/develop_reuse_successor.py",
    "scripts/distributed_full.py",
    "scripts/run_test_certification.py",
    "scripts/source_authority.py",
    "tests/runtime/checkpoint_runner/helpers.py",
    "tests/runtime/checkpoint_runner/test_arch152_pm_par2.py",
    "tests/runtime/checkpoint_runner/test_ci.py",
    "tests/runtime/checkpoint_runner/test_develop_reuse_successor.py",
    "tests/runtime/checkpoint_runner/test_source_authority.py",
    "tests/scripts/certification_runner/fixtures/"
    "full_timing_calibration_pm_sync_c1_t2.json",
    "tests/scripts/certification_runner/helpers.py",
    "tests/scripts/certification_runner/test_children.py",
    "tests/scripts/certification_runner/test_lanes.py",
    "tests/scripts/certification_runner/test_results.py",
)
_PAR5_C2_PUBLICATION_PATHS = (
    "scripts/checkpoint_runner.py",
    "tests/runtime/checkpoint_runner/test_arch152_pm_par2.py",
    "tests/scripts/certification_runner/test_lanes.py",
    "docs/validation/arch152-pm-par5-c2-exact-routing-admission-fixture-portability.md",
)
_R1_PM_COMBINED_PATHS = (
    ".github/workflows/checkpoint-source-gates.yml",
    "docs/AI_DEVELOPMENT_WORKFLOW.md",
    "docs/architecture/132-tiered-certification-profiles.md",
    "docs/architecture/152-pm-completion-c-brokerage-containment.md",
    "docs/validation/arch152-pm-completion-c-brokerage-containment.md",
    "scripts/checkpoint_runner.py",
    "scripts/develop_reuse_successor.py",
    "src/trading_bot/portfolio_manager/metadata_observation.py",
    "src/trading_bot/portfolio_manager/qualification_attempt.py",
    "src/trading_bot/portfolio_manager/windows_metadata_native.py",
    "src/trading_bot/portfolio_manager/windows_metadata_supervisor.py",
    "src/trading_bot/portfolio_manager/windows_metadata_transport.py",
    "src/trading_bot/portfolio_manager/windows_metadata_worker.py",
    "src/trading_bot/portfolio_manager/windows_metadata_worker_entry.py",
    "tests/portfolio_manager/test_metadata_observation.py",
    "tests/portfolio_manager/test_windows_metadata_native.py",
    "tests/portfolio_manager/test_windows_metadata_supervisor.py",
    "tests/portfolio_manager/test_windows_metadata_transport.py",
    "tests/portfolio_manager/test_windows_metadata_worker.py",
    "tests/runtime/checkpoint_runner/test_ci.py",
    "tests/runtime/checkpoint_runner/test_develop_reuse_successor.py",
    "tests/runtime/checkpoint_runner/test_source_authority.py",
)


def test_pm_sync_c1_t1_exact_range_selects_current_pm_full_and_scope(
    monkeypatch, tmp_path: Path
):
    exact_root = tmp_path / "t1-exact-range"
    exact_root.mkdir()
    route = _par3_range(exact_root, _PM_SYNC_C1_T1_PUBLICATION_PATHS)
    monkeypatch.setattr(runner, "ARCH152_PM_PAR3_BASE", route.base)

    assert set(route.changed_paths) == set(_PM_SYNC_C1_T1_PUBLICATION_PATHS)
    assert (
        "tests/scripts/certification_runner/fixtures/"
        "full_timing_calibration_pm_sync_c1_t1.json"
        in runner.ARCH152_PM_PAR3_ROUTE_PATHS
    )
    assert runner._arch152_pm_par3_completion_range_is_verified(
        exact_root, route, route.changed_paths
    )
    specs = runner._checkpoint_specs()
    checkpoint = runner.resolve_ci_checkpoint(
        specs,
        runner.ARCH152_PM_PAR2_BRANCH,
        "push",
        changed_paths=route.changed_paths,
        publication_range=route,
        repo_root=exact_root,
    )
    assert checkpoint == runner.ARCH152_PM_PAR2_NAME
    assert runner.resolve_ci_certification_profile(checkpoint) == "full"

    proof = runner._prepublication_pm_route_proof(
        exact_root,
        candidate=runner._git_state(exact_root),
        feature_publication_range=route,
    )
    assert proof is not None
    assert proof["status"] == "PASS"
    assert proof["route"] == "ACTIVE"
    assert proof["checkpoint"] == runner.ARCH152_PM_PAR2_NAME
    assert proof["profile"] == "full"
    assert proof["changed_paths"] == list(route.changed_paths)

    monkeypatch.setattr(
        runner,
        "_ci_changes",
        lambda _repo, _head: {
            "base": route.base,
            "changed_paths": list(route.changed_paths),
            "publication_route": {
                "checkpoint": runner.ARCH152_PM_PAR2_NAME,
                "range": route.to_record(),
            },
        },
    )
    spec = specs[runner.ARCH152_PM_PAR2_NAME]
    feature_tests = runner._active_checkpoint_tests(
        spec, repo_root=exact_root, phase="tests"
    )
    prospective_tests = runner._prepublication_admission_tests(
        route.changed_paths,
        repo_root=exact_root,
        publication_range=route,
    )
    for selected in (feature_tests, prospective_tests):
        assert "tests/runtime/checkpoint_runner/test_arch152_pm_par2.py" in selected
        assert "tests/scripts/certification_runner/test_lanes.py" in selected
        assert set(runner.ARCH152_PM_PAR2_TEST_PATHS) <= set(selected)

    unrelated_root = tmp_path / "t1-unrelated-fixture-range"
    unrelated_root.mkdir()
    unrelated = _par3_range(
        unrelated_root,
        (*_PM_SYNC_C1_T1_PUBLICATION_PATHS, _PM_SYNC_C1_T1_UNRELATED_FIXTURE_PATH),
    )
    monkeypatch.setattr(runner, "ARCH152_PM_PAR3_BASE", unrelated.base)
    assert not runner._arch152_pm_par3_completion_range_is_verified(
        unrelated_root, unrelated, unrelated.changed_paths
    )
    assert (
        runner.resolve_ci_checkpoint(
            runner._checkpoint_specs(),
            runner.ARCH152_PM_PAR2_BRANCH,
            "push",
            changed_paths=unrelated.changed_paths,
            publication_range=unrelated,
            repo_root=unrelated_root,
        )
        is None
    )


def test_pm_sync_c1_t2_exact_range_selects_current_pm_full_and_scope(
    monkeypatch, tmp_path: Path
):
    exact_root = tmp_path / "t2-exact-range"
    exact_root.mkdir()
    route = _par3_range(exact_root, _PM_SYNC_C1_T2_PUBLICATION_PATHS)
    monkeypatch.setattr(runner, "ARCH152_PM_PAR3_BASE", route.base)

    assert set(route.changed_paths) == set(_PM_SYNC_C1_T2_PUBLICATION_PATHS)
    assert (
        "tests/scripts/certification_runner/fixtures/"
        "full_timing_calibration_pm_sync_c1_t2.json"
        in runner.ARCH152_PM_PAR3_ROUTE_PATHS
    )
    assert runner._arch152_pm_par3_completion_range_is_verified(
        exact_root, route, route.changed_paths
    )
    checkpoint = runner.resolve_ci_checkpoint(
        runner._checkpoint_specs(),
        runner.ARCH152_PM_PAR2_BRANCH,
        "push",
        changed_paths=route.changed_paths,
        publication_range=route,
        repo_root=exact_root,
    )
    assert checkpoint == runner.ARCH152_PM_PAR2_NAME
    assert runner.resolve_ci_certification_profile(checkpoint) == "full"

    proof = runner._prepublication_pm_route_proof(
        exact_root,
        candidate=runner._git_state(exact_root),
        feature_publication_range=route,
    )
    assert proof is not None
    assert proof["status"] == "PASS"
    assert proof["route"] == "ACTIVE"
    assert proof["checkpoint"] == runner.ARCH152_PM_PAR2_NAME
    assert proof["profile"] == "full"
    assert proof["changed_paths"] == list(route.changed_paths)

    specs = runner._checkpoint_specs()
    selected = runner._active_checkpoint_tests(
        specs[runner.ARCH152_PM_PAR2_NAME], repo_root=exact_root, phase="tests"
    )
    assert "tests/runtime/checkpoint_runner/test_arch152_pm_par2.py" in selected
    assert "tests/scripts/certification_runner/test_lanes.py" in selected
    assert set(runner.ARCH152_PM_PAR2_TEST_PATHS) <= set(selected)


@pytest.mark.parametrize(
    "paths", (_PAR5_C1_PUBLICATION_PATHS, _PAR5_C2_PUBLICATION_PATHS)
)
def test_par5_c1_and_c2_exact_git_ranges_select_mapped_full(
    monkeypatch, tmp_path: Path, paths: tuple[str, ...]
):
    repo = tmp_path / "publication-range"
    repo.mkdir()
    route = _par3_range(repo, paths)
    monkeypatch.setattr(runner, "ARCH152_PM_PAR3_BASE", route.base)

    assert runner._arch152_pm_par3_completion_range_is_verified(
        repo, route, route.changed_paths
    )
    checkpoint = runner.resolve_ci_checkpoint(
        runner._checkpoint_specs(),
        runner.ARCH152_PM_PAR2_BRANCH,
        "push",
        changed_paths=route.changed_paths,
        publication_range=route,
        repo_root=repo,
    )
    assert checkpoint == runner.ARCH152_PM_PAR2_NAME
    assert runner.resolve_ci_certification_profile(checkpoint) == "full"


def test_par8_r_c1_owner_is_bound_to_the_reviewed_predecessor():
    assert (
        runner.ARCH152_PM_PAR8_R_C1_PREDECESSOR
        == "57cd473c70136590705a8b1b5aa702061f80d90d"
    )


def test_par8_r_c1_exact_range_uses_pm_composite_and_scoped_fixture_coverage(
    monkeypatch, tmp_path: Path
):
    route = _par8_r_c1_range(tmp_path, monkeypatch)
    specs = runner._checkpoint_specs()
    checkpoint = runner.resolve_ci_checkpoint(
        specs,
        runner.ARCH152_PM_PAR2_BRANCH,
        "push",
        changed_paths=route.changed_paths,
        publication_range=route,
        repo_root=tmp_path,
    )
    assert checkpoint == runner.ARCH152_PM_PAR2_NAME
    assert runner.resolve_ci_certification_profile(checkpoint) == "full"
    spec = specs[runner.ARCH152_PM_PAR2_NAME]
    assert spec.preflight is None
    assert spec.execute is None
    assert spec.remote_head_env is None

    proof = runner._prepublication_pm_route_proof(
        tmp_path,
        candidate=runner._git_state(tmp_path),
        feature_publication_range=route,
    )
    assert proof is not None and proof["status"] == "PASS"
    assert proof["checkpoint"] == runner.ARCH152_PM_PAR2_NAME
    assert proof["profile"] == "full"

    hosted_record = route.to_record()
    hosted_record["source"] = "GITHUB_PUSH"
    hosted_route = current.range_from_git_objects(tmp_path, hosted_record)
    monkeypatch.setattr(
        runner,
        "_ci_changes",
        lambda _repo, _head: {
            "base": route.base,
            "changed_paths": list(route.changed_paths),
            "publication_route": {
                "checkpoint": runner.ARCH152_PM_PAR2_NAME,
                "range": hosted_route.to_record(),
            },
        },
    )
    active = runner._active_checkpoint_tests(spec, repo_root=tmp_path, phase="tests")
    prepublication = runner._prepublication_admission_tests(
        route.changed_paths, repo_root=tmp_path, publication_range=route
    )
    assert runner.ARCH152_PM_PAR8_R_C1_FIXTURE_PATH in active
    assert runner.ARCH152_PM_PAR8_R_C1_FIXTURE_PATH in prepublication
    assert set(runner.ARCH152_PM_PAR2_TEST_PATHS) <= set(active)
    assert set(runner.ARCH152_PM_PAR2_TEST_PATHS) <= set(prepublication)
    assert runner.ARCH152_PM_PAR8_R_C1_FIXTURE_PATH not in spec.tests


def test_par8_r_c1_route_preserves_ordinary_pm_completion_behavior(
    monkeypatch, tmp_path: Path
):
    exact_root = tmp_path / "exact"
    exact_root.mkdir()
    exact = _par8_r_c1_range(exact_root, monkeypatch)
    ordinary_root = tmp_path / "ordinary"
    ordinary_root.mkdir()
    ordinary = _par3_range(
        ordinary_root,
        (
            "src/trading_bot/portfolio_manager/account_reconciliation.py",
            "tests/portfolio_manager/test_account_reconciliation.py",
        ),
        prior_paths=("README-ordinary-base.md",),
    )
    monkeypatch.setattr(runner, "ARCH152_PM_PAR3_BASE", ordinary.base)
    monkeypatch.setattr(runner, "ARCH152_PM_PAR8_R_C1_PREDECESSOR", ordinary.base)

    assert runner._arch152_pm_par3_completion_range_is_verified(
        ordinary_root, ordinary, ordinary.changed_paths
    )
    assert not runner._arch152_pm_par8_r_c1_corrective_range_is_verified(
        ordinary_root, ordinary, ordinary.changed_paths
    )
    specs = runner._checkpoint_specs()
    assert (
        runner.resolve_ci_checkpoint(
            specs,
            runner.ARCH152_PM_PAR2_BRANCH,
            "push",
            changed_paths=ordinary.changed_paths,
            publication_range=ordinary,
            repo_root=ordinary_root,
        )
        == runner.ARCH152_PM_PAR2_NAME
    )
    monkeypatch.setattr(
        runner,
        "_ci_changes",
        lambda _repo, _head: {
            "base": ordinary.base,
            "changed_paths": list(ordinary.changed_paths),
            "publication_route": {
                "checkpoint": runner.ARCH152_PM_PAR2_NAME,
                "range": ordinary.to_record(),
            },
        },
    )
    spec = specs[runner.ARCH152_PM_PAR2_NAME]
    active = runner._active_checkpoint_tests(
        spec, repo_root=ordinary_root, phase="tests"
    )
    prepublication = runner._prepublication_admission_tests(
        ordinary.changed_paths,
        repo_root=ordinary_root,
        publication_range=ordinary,
    )
    assert runner.ARCH152_PM_PAR8_R_C1_FIXTURE_PATH not in active
    assert runner.ARCH152_PM_PAR8_R_C1_FIXTURE_PATH not in prepublication
    assert not set(runner.ARCH152_PM_PAR8_R_C2_FIXTURE_PATHS).intersection(active)
    assert not set(runner.ARCH152_PM_PAR8_R_C2_FIXTURE_PATHS).intersection(
        prepublication
    )

    # The correction route is tied to its exact direct-child predecessor.
    assert exact.base != ordinary.base


@pytest.mark.parametrize(
    "mutation", ("base", "head", "branch", "source", "tree", "paths")
)
def test_par8_r_c1_route_rejects_unverified_range_identity(
    monkeypatch, tmp_path: Path, mutation: str
):
    route = _par8_r_c1_range(tmp_path, monkeypatch)
    record = route.to_record()
    paths = route.changed_paths
    if mutation == "base":
        record["base"] = "0" * 40
    elif mutation == "head":
        record["head"] = route.base
    elif mutation == "branch":
        record["branch"] = "feature/unreviewed"
    elif mutation == "source":
        record["source"] = "CALLER_ASSERTION"
    elif mutation == "tree":
        record["tree"] = "0" * 40
    else:
        record["changed_paths"] = [*record["changed_paths"], "scripts/unexpected.py"]
        paths = (*paths, "scripts/unexpected.py")

    assert not runner._arch152_pm_par8_r_c1_corrective_range_is_verified(
        tmp_path, record, paths
    )


def test_par8_r_c1_route_rejects_non_direct_child_candidate(
    monkeypatch, tmp_path: Path
):
    route = _par8_r_c1_range(tmp_path, monkeypatch)
    changed = tmp_path / "docs/validation/arch152-pm-par8-risk-preview-c1.md"
    changed.write_text(
        changed.read_text(encoding="utf-8") + "follow-up\n", encoding="utf-8"
    )
    _git(tmp_path, "add", "--", changed.relative_to(tmp_path).as_posix())
    _git(tmp_path, "commit", "--quiet", "-m", "non-direct child")
    record = route.to_record()
    record["head"] = _git(tmp_path, "rev-parse", "HEAD")
    record["tree"] = _git(tmp_path, "rev-parse", "HEAD^{tree}")
    descendant = current.range_from_git_objects(tmp_path, record)

    assert not runner._arch152_pm_par8_r_c1_corrective_range_is_verified(
        tmp_path, descendant, descendant.changed_paths
    )


def test_par8_r_c1_local_and_hosted_routes_agree_on_git_publication_identity(
    monkeypatch, tmp_path: Path
):
    local_route = _par8_r_c1_range(tmp_path, monkeypatch)
    hosted_record = local_route.to_record()
    hosted_record["source"] = "GITHUB_PUSH"
    hosted_route = current.range_from_git_objects(tmp_path, hosted_record)
    event_path = tmp_path.parent / "par8-event.json"
    event_path.write_text("{}", encoding="utf-8")
    hosted_run = {"run_id": 52, "run_attempt": 1, "repository_id": 7}
    monkeypatch.setattr(runner, "hosted_push_range", lambda *_a, **_k: hosted_route)
    monkeypatch.setattr(
        runner, "_hosted_publication_identity", lambda _route: hosted_run
    )
    for key, value in {
        "GITHUB_EVENT_PATH": str(event_path),
        "GITHUB_EVENT_NAME": "push",
        "GITHUB_REF": f"refs/heads/{runner.ARCH152_PM_PAR2_BRANCH}",
        "GITHUB_REF_NAME": runner.ARCH152_PM_PAR2_BRANCH,
        "GITHUB_SHA": hosted_route.head,
        "GITHUB_REPOSITORY": runner.SOURCE_REPOSITORY,
        "GITHUB_REPOSITORY_ID": "7",
        "GITHUB_SERVER_URL": "https://github.com",
        "GITHUB_RUN_ID": "52",
        "GITHUB_RUN_ATTEMPT": "1",
    }.items():
        monkeypatch.setenv(key, value)

    passed, report_path = runner.verify_ci_changes(
        repo_root=tmp_path, evidence_root=tmp_path.parent / f"{tmp_path.name}-evidence"
    )
    assert passed
    report = json.loads(report_path.read_text(encoding="utf-8"))
    hosted_report_range = current.range_from_git_objects(
        tmp_path, report["publication_route"]["range"]
    )
    assert runner.resolve_hosted_source_gate_route(tmp_path, report_path) == {
        "route": "ACTIVE",
        "checkpoint": runner.ARCH152_PM_PAR2_NAME,
        "profile": "full",
    }
    assert (
        local_route.base,
        local_route.head,
        local_route.tree,
        local_route.branch,
        local_route.changed_paths,
    ) == (
        hosted_report_range.base,
        hosted_report_range.head,
        hosted_report_range.tree,
        hosted_report_range.branch,
        hosted_report_range.changed_paths,
    )


def test_par8_r_c2_owner_is_bound_to_the_reviewed_predecessor():
    assert runner.ARCH152_PM_PAR8_R_C2_PREDECESSOR == (
        "766eddd2a4593b85fd942f84d833046f91f0e5fb"
    )


def test_par8_r_c2_exact_range_selects_pm_full_and_all_fixture_coverage(
    monkeypatch, tmp_path: Path
):
    route = _par8_r_c2_range(tmp_path, monkeypatch)
    assert route.base == runner.ARCH152_PM_PAR8_R_C2_PREDECESSOR
    assert set(runner.ARCH152_PM_PAR8_R_C2_FIXTURE_PATHS) == {
        "tests/review_paper/test_arch133_closed_descendant_rename_qualification.py",
        "tests/review_paper/test_arch133_fresh_activation_reprovision.py",
        "tests/review_paper/test_arch133_fresh_activation_reprovision_corrected.py",
        "tests/review_paper/test_arch133_reprovision_reconciliation.py",
        "tests/review_paper/test_arch133_reprovision_recovery.py",
        "tests/review_paper/test_arch133_windows_rename_qualification.py",
    }
    assert runner.ARCH152_PM_PAR8_R_C2_CORRECTION_PATHS == frozenset(
        {
            "docs/validation/arch152-pm-par8-risk-preview-c2.md",
            "scripts/checkpoint_runner.py",
            "tests/review_paper/test_arch133_closed_descendant_rename_qualification.py",
            "tests/review_paper/test_arch133_fresh_activation_reprovision.py",
            "tests/review_paper/test_arch133_fresh_activation_reprovision_corrected.py",
            "tests/review_paper/test_arch133_reprovision_reconciliation.py",
            "tests/review_paper/test_arch133_reprovision_recovery.py",
            "tests/runtime/checkpoint_runner/test_arch152_pm_par2.py",
        }
    )
    assert set(route.changed_paths) == runner.ARCH152_PM_PAR8_R_C2_CORRECTION_PATHS
    assert runner._arch152_pm_par8_r_c2_corrective_range_is_verified(
        tmp_path, route, route.changed_paths
    )

    specs = runner._checkpoint_specs()
    checkpoint = runner.resolve_ci_checkpoint(
        specs,
        runner.ARCH152_PM_PAR2_BRANCH,
        "push",
        changed_paths=route.changed_paths,
        publication_range=route,
        repo_root=tmp_path,
    )
    assert checkpoint == runner.ARCH152_PM_PAR2_NAME
    assert runner.resolve_ci_certification_profile(checkpoint) == "full"
    spec = specs[runner.ARCH152_PM_PAR2_NAME]
    assert spec.preflight is None
    assert spec.execute is None
    assert spec.remote_head_env is None

    proof = runner._prepublication_pm_route_proof(
        tmp_path,
        candidate=runner._git_state(tmp_path),
        feature_publication_range=route,
    )
    assert proof is not None and proof["status"] == "PASS"
    assert proof["checkpoint"] == runner.ARCH152_PM_PAR2_NAME
    assert proof["profile"] == "full"

    monkeypatch.setattr(
        runner,
        "_ci_changes",
        lambda _repo, _head: {
            "base": route.base,
            "changed_paths": list(route.changed_paths),
            "publication_route": {
                "checkpoint": runner.ARCH152_PM_PAR2_NAME,
                "range": route.to_record(),
            },
        },
    )
    active = runner._active_checkpoint_tests(spec, repo_root=tmp_path, phase="tests")
    prepublication = runner._prepublication_admission_tests(
        route.changed_paths, repo_root=tmp_path, publication_range=route
    )
    assert set(runner.ARCH152_PM_PAR8_R_C2_FIXTURE_PATHS) <= set(active)
    assert set(runner.ARCH152_PM_PAR8_R_C2_FIXTURE_PATHS) <= set(prepublication)
    assert set(runner.ARCH152_PM_PAR2_TEST_PATHS) <= set(active)
    assert set(runner.ARCH152_PM_PAR2_TEST_PATHS) <= set(prepublication)
    assert runner.ARCH152_PM_PAR8_R_C2_FIXTURE_PATHS[0] not in spec.tests


def test_par8_r_c2_local_and_hosted_sources_resolve_the_same_exact_range(
    monkeypatch, tmp_path: Path
):
    local = _par8_r_c2_range(tmp_path, monkeypatch)
    hosted_record = local.to_record()
    hosted_record["source"] = "GITHUB_PUSH"
    hosted = current.range_from_git_objects(tmp_path, hosted_record)

    def identities(item):
        return (
            item.base,
            item.head,
            item.tree,
            item.branch,
            item.changed_paths,
        )

    assert identities(local) == identities(hosted)

    for source_range in (local, hosted):
        assert runner._arch152_pm_par3_completion_range_is_verified(
            tmp_path, source_range, source_range.changed_paths
        )
        assert (
            runner.resolve_ci_checkpoint(
                runner._checkpoint_specs(),
                runner.ARCH152_PM_PAR2_BRANCH,
                "push",
                changed_paths=source_range.changed_paths,
                publication_range=source_range,
                repo_root=tmp_path,
            )
            == runner.ARCH152_PM_PAR2_NAME
        )

    event_path = tmp_path.parent / f"{tmp_path.name}-event.json"
    event_path.write_text("{}", encoding="utf-8")
    hosted_run = {"run_id": 52, "run_attempt": 1, "repository_id": 7}
    monkeypatch.setattr(runner, "hosted_push_range", lambda *_a, **_k: hosted)
    monkeypatch.setattr(
        runner, "_hosted_publication_identity", lambda _route: hosted_run
    )
    for key, value in {
        "GITHUB_EVENT_PATH": str(event_path),
        "GITHUB_EVENT_NAME": "push",
        "GITHUB_REF": f"refs/heads/{runner.ARCH152_PM_PAR2_BRANCH}",
        "GITHUB_REF_NAME": runner.ARCH152_PM_PAR2_BRANCH,
        "GITHUB_SHA": hosted.head,
        "GITHUB_REPOSITORY": runner.SOURCE_REPOSITORY,
        "GITHUB_REPOSITORY_ID": "7",
        "GITHUB_SERVER_URL": "https://github.com",
        "GITHUB_RUN_ID": "52",
        "GITHUB_RUN_ATTEMPT": "1",
    }.items():
        monkeypatch.setenv(key, value)

    passed, report_path = runner.verify_ci_changes(
        repo_root=tmp_path,
        evidence_root=tmp_path.parent / f"{tmp_path.name}-hosted-evidence",
    )
    assert passed
    assert runner.resolve_hosted_source_gate_route(tmp_path, report_path) == {
        "route": "ACTIVE",
        "checkpoint": runner.ARCH152_PM_PAR2_NAME,
        "profile": "full",
    }
    report = json.loads(report_path.read_text(encoding="utf-8"))
    hosted_report_range = current.range_from_git_objects(
        tmp_path, report["publication_route"]["range"]
    )
    assert identities(local) == identities(hosted_report_range)


@pytest.mark.parametrize(
    "mutation",
    ("base", "head", "branch", "source", "tree", "paths", "predecessor", "ancestry"),
)
def test_par8_r_c2_rejects_claimed_or_git_identity_drift(
    monkeypatch, tmp_path: Path, mutation: str
):
    route = _par8_r_c2_range(tmp_path, monkeypatch)
    record = route.to_record()
    paths = route.changed_paths
    if mutation == "base":
        record["base"] = "0" * 40
    elif mutation == "head":
        record["head"] = route.base
    elif mutation == "branch":
        record["branch"] = "feature/unreviewed"
    elif mutation == "source":
        record["source"] = "CALLER_ASSERTION"
    elif mutation == "tree":
        record["tree"] = "0" * 40
    elif mutation == "paths":
        record["changed_paths"] = [*record["changed_paths"], "scripts/unexpected.py"]
        paths = (*paths, "scripts/unexpected.py")
    elif mutation == "predecessor":
        monkeypatch.setattr(runner, "ARCH152_PM_PAR8_R_C2_PREDECESSOR", "0" * 40)
    else:
        monkeypatch.setattr(runner, "ARCH152_PM_PAR3_BASE", "0" * 40)

    assert not runner._arch152_pm_par8_r_c2_corrective_range_is_verified(
        tmp_path, record, paths
    )


def test_par8_r_c2_exception_cannot_be_used_from_an_unrelated_branch(
    monkeypatch, tmp_path: Path
):
    route = _par8_r_c2_range(tmp_path, monkeypatch)
    _git(tmp_path, "checkout", "-b", "feature/unrelated")
    assert not runner._arch152_pm_par8_r_c2_corrective_range_is_verified(
        tmp_path, route, route.changed_paths
    )
    assert (
        runner.resolve_ci_checkpoint(
            runner._checkpoint_specs(),
            "feature/unrelated",
            "push",
            changed_paths=route.changed_paths,
            publication_range=route,
            repo_root=tmp_path,
        )
        is None
    )


@pytest.mark.parametrize("extra", [False, True])
def test_par8_r_c2_rejects_missing_and_additional_changed_paths(
    monkeypatch, tmp_path: Path, extra: bool
):
    paths = set(runner.ARCH152_PM_PAR8_R_C2_CORRECTION_PATHS)
    if extra:
        paths.add("src/trading_bot/unapproved_c2_path.py")
    else:
        paths.remove(
            "tests/review_paper/test_arch133_closed_descendant_rename_qualification.py"
        )
    route = _par8_r_c2_range(tmp_path, monkeypatch, paths=tuple(sorted(paths)))
    assert not runner._arch152_pm_par8_r_c2_corrective_range_is_verified(
        tmp_path, route, route.changed_paths
    )


def test_par8_r_c2_rejects_non_direct_child_candidate(monkeypatch, tmp_path: Path):
    route = _par8_r_c2_range(tmp_path, monkeypatch)
    _git(tmp_path, "commit", "--quiet", "--allow-empty", "-m", "extra child")
    record = route.to_record()
    record["head"] = _git(tmp_path, "rev-parse", "HEAD")
    record["tree"] = _git(tmp_path, "rev-parse", "HEAD^{tree}")
    descendant = current.range_from_git_objects(tmp_path, record)
    assert not runner._arch152_pm_par8_r_c2_corrective_range_is_verified(
        tmp_path, descendant, descendant.changed_paths
    )


def test_par8_r_c2_rejects_merge_commit_topology(monkeypatch, tmp_path: Path):
    route = _par8_r_c2_range(tmp_path, monkeypatch)
    base_tree = _git(tmp_path, "rev-parse", f"{route.base}^{{tree}}")
    second_parent = _git(
        tmp_path,
        "commit-tree",
        base_tree,
        "-p",
        route.base,
        "-m",
        "empty second-parent fixture",
    )
    merge_head = _git(
        tmp_path,
        "commit-tree",
        route.tree,
        "-p",
        route.base,
        "-p",
        second_parent,
        "-m",
        "merge topology fixture",
    )
    _git(tmp_path, "reset", "--hard", merge_head)
    record = route.to_record()
    record["head"] = merge_head
    merged = current.range_from_git_objects(tmp_path, record)
    assert not runner._arch152_pm_par8_r_c2_corrective_range_is_verified(
        tmp_path, merged, merged.changed_paths
    )


def test_par5_prepublication_route_proof_binds_exact_c2_range(monkeypatch, tmp_path):
    repo = tmp_path / "route-proof"
    repo.mkdir()
    prior = "src/trading_bot/portfolio_manager/prior_feature.py"
    route = _par3_range(repo, _PAR5_C2_PUBLICATION_PATHS, prior_paths=(prior,))
    monkeypatch.setattr(runner, "ARCH152_PM_PAR3_BASE", route.base)
    candidate = runner._git_state(repo)
    proof = runner._prepublication_pm_route_proof(
        repo, candidate=candidate, feature_publication_range=route
    )
    initial = _git(repo, "rev-list", "--max-parents=0", "HEAD")
    cumulative = tuple(_git(repo, "diff", "--name-only", initial, "HEAD").splitlines())

    assert prior in cumulative and prior not in route.changed_paths
    assert proof is not None
    assert proof["status"] == "PASS"
    assert proof["route"] == "ACTIVE"
    assert proof["checkpoint"] == runner.ARCH152_PM_PAR2_NAME
    assert proof["profile"] == "full"
    assert proof["branch"] == runner.ARCH152_PM_PAR2_BRANCH
    assert proof["origin"] == "https://github.com/callmedraken/ai-trading-bot.git"
    assert proof["live_feature_tip"] == route.base
    assert proof["candidate_head"] == route.head
    assert proof["candidate_tree"] == route.tree
    assert proof["changed_paths"] == list(route.changed_paths)
    assert proof["publication_range"] == route.to_record()


@pytest.mark.parametrize("wrong", ("missing_fixture", "checkpoint", "profile"))
def test_par5_route_rejection_stops_admission_before_verification(
    monkeypatch, tmp_path: Path, wrong: str
):
    repo = tmp_path / "route-stop-repo"
    repo.mkdir()
    route = _par3_range(repo, _PAR5_C1_PUBLICATION_PATHS)
    monkeypatch.setattr(runner, "ARCH152_PM_PAR3_BASE", route.base)
    if wrong == "missing_fixture":
        fixture = (
            "tests/scripts/certification_runner/fixtures/"
            "full_timing_calibration_pm_par5_c1.json"
        )
        monkeypatch.setattr(
            runner,
            "ARCH152_PM_PAR3_ROUTE_PATHS",
            tuple(
                path for path in runner.ARCH152_PM_PAR3_ROUTE_PATHS if path != fixture
            ),
        )
    elif wrong == "checkpoint":
        monkeypatch.setattr(
            runner,
            "resolve_ci_checkpoint",
            lambda *_args, **_kwargs: runner.ARCH152_PM1_NAME,
        )
    else:
        monkeypatch.setattr(
            runner,
            "resolve_ci_certification_profile",
            lambda _checkpoint: "robinhood",
        )

    candidate = runner._git_state(repo)
    proof = runner._prepublication_pm_route_proof(
        repo, candidate=candidate, feature_publication_range=route
    )
    assert proof is not None and proof["status"] == "FAIL"
    source = runner.PrepublicationSource(
        candidate=candidate,
        base_head=route.base,
        base_tree=_git(repo, "rev-parse", f"{route.base}^{{tree}}"),
        changed_paths=route.changed_paths,
        mode="FULL",
        failures=(),
        feature_publication_range=route,
        feature_publication_route=proof,
    )
    monkeypatch.setattr(runner, "_source_gate_phase", lambda: "all")
    monkeypatch.setattr(runner, "_source_gate_shard", lambda: None)
    monkeypatch.setattr(runner, "_prepublication_source", lambda _repo: source)
    monkeypatch.setattr(runner, "local_feature_range", lambda *_a, **_k: route)
    monkeypatch.setattr(
        runner,
        "verify_checkpoint",
        lambda *_args, **_kwargs: pytest.fail("rejected route reached verification"),
    )
    monkeypatch.setattr(
        runner,
        "check_ruff_version",
        lambda *_args, **_kwargs: pytest.fail("rejected route reached Ruff check"),
    )

    passed, report_path = runner.prepublication_admission(
        repo_root=repo, evidence_root=tmp_path / "evidence"
    )
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert not passed and report["status"] == "FAIL"
    assert report["feature_publication_route"]["status"] == "FAIL"
    assert report["authority_checked"] is False
    assert report["executed_tests"] == []
    assert report["commands"] == []


def test_par5_docs_only_local_route_preserves_fast_path(monkeypatch, tmp_path: Path):
    repo = tmp_path / "docs-only-route"
    repo.mkdir()
    route = _par3_range(repo, ("docs/validation/future-closeout.md",))
    monkeypatch.setattr(runner, "ARCH152_PM_PAR3_BASE", route.base)
    proof = runner._prepublication_pm_route_proof(
        repo, candidate=runner._git_state(repo), feature_publication_range=route
    )
    assert proof is not None
    assert proof["status"] == "PASS"
    assert proof["route"] == "DOCS_ONLY"
    assert proof["checkpoint"] is None and proof["profile"] is None
    source = runner.PrepublicationSource(
        candidate=runner._git_state(repo),
        base_head=route.base,
        base_tree=_git(repo, "rev-parse", f"{route.base}^{{tree}}"),
        changed_paths=route.changed_paths,
        mode="DOCS_ONLY",
        failures=(),
        feature_publication_range=route,
        feature_publication_route=proof,
    )
    monkeypatch.setattr(runner, "_source_gate_phase", lambda: "all")
    monkeypatch.setattr(runner, "_source_gate_shard", lambda: None)
    monkeypatch.setattr(runner, "_prepublication_source", lambda _repo: source)
    observed = []
    monkeypatch.setattr(
        runner,
        "_docs_only_prepublication_admission",
        lambda **kwargs: (
            observed.append(kwargs) or (True, tmp_path / "docs-report.json")
        ),
    )

    assert runner.prepublication_admission(
        repo_root=repo, evidence_root=tmp_path / "evidence"
    ) == (True, tmp_path / "docs-report.json")
    assert observed[0]["source"].feature_publication_route == proof


@pytest.mark.parametrize("drift", ("head", "tree", "paths", "branch"))
def test_prepublication_pm_route_proof_rejects_publication_identity_drift(
    monkeypatch, tmp_path: Path, drift: str
):
    repo = tmp_path / "mismatched-route"
    repo.mkdir()
    route = _par3_range(repo, _PAR5_C2_PUBLICATION_PATHS)
    monkeypatch.setattr(runner, "ARCH152_PM_PAR3_BASE", route.base)
    candidate = runner._git_state(repo)
    altered_candidate = candidate.copy()
    altered_route = route
    if drift == "head":
        altered_candidate["head"] = "0" * 40
    elif drift == "tree":
        altered_candidate["tree"] = "0" * 40
    elif drift == "paths":
        altered_route = replace(route, changed_paths=("src/unowned/future.py",))
    else:
        altered_route = replace(route, branch="feature/unrelated")

    proof = runner._prepublication_pm_route_proof(
        repo, candidate=altered_candidate, feature_publication_range=altered_route
    )

    assert proof is not None and proof["status"] == "FAIL"


def test_par5_admission_uses_exact_range_paths_for_route_test_selection(
    monkeypatch, tmp_path: Path
):
    repo = tmp_path / "admission-range"
    repo.mkdir()
    prior = runner.ARCH152_PM2D_B1_SOURCE_PATHS[0]
    route = _par3_range(repo, _PAR5_C2_PUBLICATION_PATHS, prior_paths=(prior,))
    monkeypatch.setattr(runner, "ARCH152_PM_PAR3_BASE", route.base)
    candidate = runner._git_state(repo)
    proof = runner._prepublication_pm_route_proof(
        repo, candidate=candidate, feature_publication_range=route
    )
    initial = _git(repo, "rev-list", "--max-parents=0", "HEAD")
    cumulative = tuple(_git(repo, "diff", "--name-only", initial, "HEAD").splitlines())
    source = runner.PrepublicationSource(
        candidate=candidate,
        base_head=initial,
        base_tree=_git(repo, "rev-parse", f"{initial}^{{tree}}"),
        changed_paths=cumulative,
        mode="FULL",
        failures=(),
        feature_publication_range=route,
        feature_publication_route=proof,
    )
    monkeypatch.setattr(runner, "_source_gate_phase", lambda: "all")
    monkeypatch.setattr(runner, "_source_gate_shard", lambda: None)
    monkeypatch.setattr(runner, "_prepublication_source", lambda _repo: source)
    monkeypatch.setattr(
        runner,
        "check_ruff_version",
        lambda *_args, **_kwargs: {
            "expected": "ruff 0.17.3",
            "actual": "ruff 0.17.3",
            "exit_code": 0,
        },
    )
    selected = []

    def admission_tests(paths, **kwargs):
        selected.append((tuple(paths), kwargs))
        return ("tests/runtime/checkpoint_runner/test_arch152_pm_par2.py",)

    captured = []

    def verify(spec, **kwargs):
        captured.append((spec, kwargs))
        return True, tmp_path / "admission-report.json"

    monkeypatch.setattr(runner, "_prepublication_admission_tests", admission_tests)
    monkeypatch.setattr(runner, "verify_checkpoint", verify)
    passed, _ = runner.prepublication_admission(
        repo_root=repo, evidence_root=tmp_path / "evidence"
    )

    assert passed
    assert selected[0][0] == route.changed_paths
    assert selected[0][0] != cumulative
    assert prior in cumulative and prior not in selected[0][0]
    assert captured[0][0].tests == (
        "tests/runtime/checkpoint_runner/test_arch152_pm_par2.py",
    )
    assert captured[0][1]["feature_publication_range"] == route
    assert captured[0][1]["feature_publication_route"] == proof


def test_par5_source_static_report_survives_hosted_route_consumer(
    monkeypatch, tmp_path: Path
):
    repo = tmp_path / "hosted-c2-range"
    repo.mkdir()
    _git(repo, "init", "--quiet")
    _git(repo, "config", "user.email", "par5@example.invalid")
    _git(repo, "config", "user.name", "PAR5 route test")
    _git(
        repo,
        "remote",
        "add",
        "origin",
        "https://github.com/callmedraken/ai-trading-bot.git",
    )
    _git(repo, "checkout", "-b", runner.ARCH152_PM_PAR2_BRANCH)
    (repo / "README.md").write_text("base\n", encoding="utf-8")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "--quiet", "-m", "base")
    base = _git(repo, "rev-parse", "HEAD")
    for relative in _PAR5_C2_PUBLICATION_PATHS:
        target = repo / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("C2 route fixture\n", encoding="utf-8")
    _git(repo, "add", "--", *_PAR5_C2_PUBLICATION_PATHS)
    _git(repo, "commit", "--quiet", "-m", "C2 route fixture")
    head = _git(repo, "rev-parse", "HEAD")
    tree = _git(repo, "rev-parse", "HEAD^{tree}")
    monkeypatch.setattr(runner, "ARCH152_PM_PAR3_BASE", base)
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
    event_path = tmp_path / "c2-event.json"
    event_path.write_text(json.dumps(event), encoding="utf-8")
    for key, value in {
        "GITHUB_EVENT_PATH": str(event_path),
        "GITHUB_EVENT_NAME": "push",
        "GITHUB_REF": ref,
        "GITHUB_REF_NAME": runner.ARCH152_PM_PAR2_BRANCH,
        "GITHUB_SHA": head,
        "GITHUB_REPOSITORY": runner.SOURCE_REPOSITORY,
        "GITHUB_REPOSITORY_ID": "7",
        "GITHUB_SERVER_URL": "https://github.com",
        "GITHUB_RUN_ID": "42360000002",
        "GITHUB_RUN_ATTEMPT": "1",
    }.items():
        monkeypatch.setenv(key, value)

    passed, report_path = runner.verify_ci_changes(
        repo_root=repo, evidence_root=tmp_path / "evidence"
    )
    assert passed
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["status"] == "PASS"
    assert report["reason"] == "non-docs or empty diff"
    assert report["publication_route"]["checkpoint"] == runner.ARCH152_PM_PAR2_NAME
    assert report["publication_route"]["profile"] == "full"
    assert report["publication_route"]["range"]["changed_paths"] == sorted(
        _PAR5_C2_PUBLICATION_PATHS
    )
    assert runner.resolve_hosted_source_gate_route(repo, report_path) == {
        "route": "ACTIVE",
        "checkpoint": runner.ARCH152_PM_PAR2_NAME,
        "profile": "full",
    }


def test_verified_pm_route_rejection_has_distinct_diagnostic_and_falls_back_full(
    monkeypatch, tmp_path: Path
):
    repo = tmp_path / "hosted-unknown-range"
    repo.mkdir()
    route = _par3_range(repo, ("src/unowned/future_module.py",))
    monkeypatch.setattr(runner, "ARCH152_PM_PAR3_BASE", route.base)
    event_path = tmp_path / "unknown-event.json"
    event_path.write_text("{}", encoding="utf-8")
    for key, value in {
        "GITHUB_EVENT_PATH": str(event_path),
        "GITHUB_EVENT_NAME": "push",
        "GITHUB_REF": f"refs/heads/{runner.ARCH152_PM_PAR2_BRANCH}",
        "GITHUB_REF_NAME": runner.ARCH152_PM_PAR2_BRANCH,
        "GITHUB_SHA": route.head,
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(runner, "hosted_push_range", lambda *_a, **_k: route)
    monkeypatch.setattr(
        runner,
        "_hosted_publication_identity",
        lambda _route: {"head": route.head},
    )

    passed, report_path = runner.verify_ci_changes(
        repo_root=repo, evidence_root=tmp_path / "evidence"
    )
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert passed and report["status"] == "PASS"
    assert report["mode"] == "FULL"
    assert report["base"] == route.base
    assert report["changed_paths"] == list(route.changed_paths)
    assert report["reason"] == "verified publication range has no eligible checkpoint"
    assert "publication_route" not in report
    assert runner.resolve_hosted_source_gate_route(repo, report_path) == {
        "route": "FULL",
        "checkpoint": None,
        "profile": None,
    }


def test_par2_route_requires_the_complete_mixed_campaign_path_set():
    specs = runner._checkpoint_specs()
    markers = tuple(
        dict.fromkeys(
            (
                *runner.ARCH152_PM_PAR2_WORKSTREAM_SOURCE_PATHS,
                *runner.ARCH152_PM_PAR2_WORKSTREAM_TEST_PATHS,
                *runner.ARCH152_PM_PAR2_CAMPAIGN_PATHS,
            )
        )
    )

    assert (
        runner.resolve_ci_checkpoint(
            specs,
            runner.ARCH152_PM_PAR2_BRANCH,
            "push",
            changed_paths=markers,
        )
        == runner.ARCH152_PM_PAR2_NAME
    )
    assert (
        runner.resolve_ci_checkpoint(
            specs,
            runner.ARCH152_PM_PAR2_BRANCH,
            "push",
            changed_paths=markers[:-1],
        )
        == runner.ARCH152_PM_PAR2_NAME
    )
    assert (
        runner.resolve_ci_checkpoint(
            specs,
            runner.ARCH152_PM_PAR2_BRANCH,
            "push",
            changed_paths=(*markers, "src/trading_bot/portfolio_manager/../bad.py"),
        )
        is None
    )


def test_par2_route_preserves_pm1_and_b1_precedence_for_partial_ranges():
    specs = runner._checkpoint_specs()
    assert (
        runner.resolve_ci_checkpoint(
            specs,
            runner.ARCH152_PM_PAR2_BRANCH,
            "push",
            changed_paths=runner.ARCH152_PM1_SOURCE_PATHS,
        )
        == runner.ARCH152_PM1_NAME
    )
    assert (
        runner.resolve_ci_checkpoint(
            specs,
            runner.ARCH152_PM_PAR2_BRANCH,
            "push",
            changed_paths=runner.ARCH152_PM2D_B1_SOURCE_PATHS,
        )
        == runner.ARCH152_PM2D_B1_NAME
    )
    assert (
        runner.resolve_ci_checkpoint(
            specs,
            runner.ARCH152_PM_PAR2_BRANCH,
            "push",
            changed_paths=(
                "src/trading_bot/portfolio_manager/application.py",
                "src/trading_bot/portfolio_manager/application_service.py",
                "src/trading_bot/portfolio_manager/window.py",
            ),
        )
        == runner.ARCH152_PM1_NAME
    )
    assert (
        runner.resolve_ci_checkpoint(
            specs,
            runner.ARCH152_PM_PAR2_BRANCH,
            "push",
            changed_paths=None,
        )
        is None
    )


def test_par3_route_requires_a_verified_descendant_range_and_uses_par2(
    monkeypatch, tmp_path: Path
):
    specs = runner._checkpoint_specs()
    account_source = "src/trading_bot/portfolio_manager/future_runtime.py"
    account_test = "tests/portfolio_manager/test_future_runtime.py"
    route = _par3_range(tmp_path, (account_source, account_test))
    monkeypatch.setattr(runner, "ARCH152_PM_PAR3_BASE", route.base)
    assert (
        runner.resolve_ci_checkpoint(
            specs,
            runner.ARCH152_PM_PAR2_BRANCH,
            "push",
            changed_paths=route.changed_paths,
        )
        is None
    )
    assert (
        runner.resolve_ci_checkpoint(
            specs,
            runner.ARCH152_PM_PAR2_BRANCH,
            "push",
            changed_paths=route.changed_paths,
            publication_range=route,
            repo_root=tmp_path,
        )
        == runner.ARCH152_PM_PAR2_NAME
    )
    assert (
        runner.resolve_ci_checkpoint(
            specs,
            runner.ARCH152_PM_PAR2_BRANCH,
            "push",
            changed_paths=(*route.changed_paths, "README.md"),
            publication_range=route,
            repo_root=tmp_path,
        )
        is None
    )
    monkeypatch.setattr(runner, "ARCH152_PM_PAR3_BASE", route.head)
    assert (
        runner.resolve_ci_checkpoint(
            specs,
            runner.ARCH152_PM_PAR2_BRANCH,
            "push",
            changed_paths=route.changed_paths,
            publication_range=route,
            repo_root=tmp_path,
        )
        is None
    )


def test_par3_route_owns_exact_reuse_helper_without_allowing_generic_scripts(
    monkeypatch, tmp_path: Path
):
    paths = (
        "scripts/develop_reuse_successor.py",
        "src/trading_bot/portfolio_manager/qualification_attempt.py",
        "tests/portfolio_manager/test_metadata_observation.py",
    )
    route = _par3_range(tmp_path, paths)
    monkeypatch.setattr(runner, "ARCH152_PM_PAR3_BASE", route.base)

    assert "scripts/develop_reuse_successor.py" in runner.ARCH152_PM_PAR3_ROUTE_PATHS
    assert (
        runner.resolve_ci_checkpoint(
            runner._checkpoint_specs(),
            runner.ARCH152_PM_PAR2_BRANCH,
            "push",
            changed_paths=route.changed_paths,
            publication_range=route,
            repo_root=tmp_path,
        )
        == runner.ARCH152_PM_PAR2_NAME
    )

    unrelated = tmp_path / "unrelated"
    unrelated.mkdir()
    generic_route = _par3_range(unrelated, ("scripts/unrelated_helper.py",))
    monkeypatch.setattr(runner, "ARCH152_PM_PAR3_BASE", generic_route.base)
    assert (
        runner.resolve_ci_checkpoint(
            runner._checkpoint_specs(),
            runner.ARCH152_PM_PAR2_BRANCH,
            "push",
            changed_paths=generic_route.changed_paths,
            publication_range=generic_route,
            repo_root=unrelated,
        )
        is None
    )

    combined = tmp_path / "combined"
    combined.mkdir()
    combined_route = _par3_range(combined, (*paths, "scripts/unrelated_helper.py"))
    monkeypatch.setattr(runner, "ARCH152_PM_PAR3_BASE", combined_route.base)
    assert (
        runner.resolve_ci_checkpoint(
            runner._checkpoint_specs(),
            runner.ARCH152_PM_PAR2_BRANCH,
            "push",
            changed_paths=combined_route.changed_paths,
            publication_range=combined_route,
            repo_root=combined,
        )
        is None
    )


def test_r1_combined_route_and_feature_proof_accept_the_full_reuse_range(
    monkeypatch, tmp_path: Path
):
    repo = tmp_path / "combined-r1-range"
    repo.mkdir()
    selection_test = "tests/runtime/checkpoint_runner/test_arch152_pm_par2.py"
    helper_path = "tests/runtime/checkpoint_runner/helpers.py"
    paths = (*_R1_PM_COMBINED_PATHS, selection_test, helper_path)
    route = _par3_range(repo, paths)
    monkeypatch.setattr(runner, "ARCH152_PM_PAR3_BASE", route.base)

    from scripts import source_authority

    assert len(_R1_PM_COMBINED_PATHS) == 22
    assert len(paths) == 24
    assert set(route.changed_paths) == set(paths)
    assert set(_R1_PM_COMBINED_PATHS) <= set(route.changed_paths)
    assert source_authority.current_owner(helper_path) == "checkpoint_runner"
    assert helper_path in runner.ARCH152_PM_PAR3_ROUTE_PATHS
    assert selection_test in runner.ARCH152_PM_PAR3_ROUTE_PATHS

    specs = runner._checkpoint_specs()
    checkpoint = runner.resolve_ci_checkpoint(
        specs,
        runner.ARCH152_PM_PAR2_BRANCH,
        "push",
        changed_paths=route.changed_paths,
        publication_range=route,
        repo_root=repo,
    )
    assert checkpoint == runner.ARCH152_PM_PAR2_NAME
    assert runner.resolve_ci_certification_profile(checkpoint) == "full"

    proof = runner._prepublication_pm_route_proof(
        repo,
        candidate=runner._git_state(repo),
        feature_publication_range=route,
    )
    assert proof is not None
    assert proof["status"] == "PASS"
    assert proof["route"] == "ACTIVE"
    assert proof["checkpoint"] == checkpoint
    assert proof["profile"] == "full"
    assert proof["publication_range"] == route.to_record()

    monkeypatch.setattr(
        runner,
        "_ci_changes",
        lambda _repo, _head: {
            "base": route.base,
            "changed_paths": list(route.changed_paths),
            "publication_route": {
                "checkpoint": checkpoint,
                "range": route.to_record(),
            },
        },
    )
    spec = specs[runner.ARCH152_PM_PAR2_NAME]
    active = runner._active_checkpoint_tests(spec, repo_root=repo, phase="tests")
    prepublication = runner._prepublication_admission_tests(
        route.changed_paths,
        repo_root=repo,
        publication_range=route,
    )
    reuse_test = "tests/runtime/checkpoint_runner/test_develop_reuse_successor.py"
    assert reuse_test in runner.ARCH152_PM_PAR2_TESTS
    assert active.count(reuse_test) == 1
    assert prepublication.count(reuse_test) == 1

    assert (
        runner.resolve_ci_checkpoint(
            specs,
            runner.ARCH152_PM_PAR2_BRANCH,
            "push",
            changed_paths=route.changed_paths,
            repo_root=repo,
        )
        is None
    )
    forged = route.to_record()
    forged["changed_paths"] = [*forged["changed_paths"], "scripts/forged.py"]
    assert (
        runner.resolve_ci_checkpoint(
            specs,
            runner.ARCH152_PM_PAR2_BRANCH,
            "push",
            changed_paths=forged["changed_paths"],
            publication_range=forged,
            repo_root=repo,
        )
        is None
    )
    assert (
        runner.resolve_ci_checkpoint(
            specs,
            runner.ARCH152_PM_PAR2_BRANCH,
            "push",
            changed_paths=(*route.changed_paths, "README.md"),
            publication_range=route,
            repo_root=repo,
        )
        is None
    )
    monkeypatch.setattr(runner, "ARCH152_PM_PAR3_BASE", route.head)
    assert (
        runner.resolve_ci_checkpoint(
            specs,
            runner.ARCH152_PM_PAR2_BRANCH,
            "push",
            changed_paths=route.changed_paths,
            publication_range=route,
            repo_root=repo,
        )
        is None
    )


@pytest.mark.parametrize(
    ("path", "expected"),
    (
        (
            "src/trading_bot/portfolio_manager/backend_only.py",
            runner.ARCH152_PM_PAR2_NAME,
        ),
        ("tests/runtime/checkpoint_runner/test_unrelated_runtime.py", None),
        ("tests/runtime/checkpoint_runner/unrelated_helper.py", None),
        ("scripts/unrelated_helper.py", None),
    ),
    ids=(
        "ordinary-backend",
        "unrelated-runtime-test",
        "unrelated-helper",
        "arbitrary-script",
    ),
)
def test_r1_route_preserves_backend_scope_and_excludes_unrelated_paths(
    monkeypatch, tmp_path: Path, path: str, expected: str | None
):
    route = _par3_range(tmp_path, (path,))
    monkeypatch.setattr(runner, "ARCH152_PM_PAR3_BASE", route.base)

    checkpoint = runner.resolve_ci_checkpoint(
        runner._checkpoint_specs(),
        runner.ARCH152_PM_PAR2_BRANCH,
        "push",
        changed_paths=route.changed_paths,
        publication_range=route,
        repo_root=tmp_path,
    )

    assert checkpoint == expected
    if expected is not None:
        assert runner.resolve_ci_certification_profile(checkpoint) == "full"
    else:
        assert path not in runner.ARCH152_PM_PAR3_ROUTE_PATHS


def test_pm_docs_only_range_bypasses_unknown_narrow_source_routing(
    monkeypatch, tmp_path: Path
):
    route = _par3_range(tmp_path, ("docs/validation/future-closeout.md",))
    event_path = tmp_path / "event.json"
    event_path.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event_path))
    monkeypatch.setenv("GITHUB_EVENT_NAME", "push")
    monkeypatch.setenv("GITHUB_REF_NAME", runner.ARCH152_PM_PAR2_BRANCH)
    git_state = {
        "head": route.head,
        "tree": route.tree,
        "branch": route.branch,
        "porcelain": "",
    }
    monkeypatch.setattr(runner, "_git_state", lambda _repo: git_state.copy())
    monkeypatch.setattr(runner, "hosted_push_range", lambda *_a, **_k: route)
    monkeypatch.setattr(
        runner, "_hosted_publication_identity", lambda _route: {"head": route.head}
    )
    monkeypatch.setattr(
        runner,
        "resolve_ci_checkpoint",
        lambda *_a, **_k: pytest.fail("docs-only input used a source checkpoint route"),
    )

    classification = runner._ci_changes(tmp_path, route.head)

    assert classification["mode"] == "DOCS_ONLY"
    assert classification["publication_route"]["checkpoint"] is None
    assert classification["publication_route"]["profile"] is None
    git_state = runner._git_state(tmp_path)
    report = {
        "schema": runner.SCHEMA,
        "kind": "ci_change_classification",
        "status": "PASS",
        "identity_stable": True,
        "mode": "DOCS_ONLY",
        "base": route.base,
        "changed_paths": list(route.changed_paths),
        "source_before": git_state,
        "source_after": git_state,
        "publication_route": classification["publication_route"],
    }
    report_path = tmp_path / "classification.json"
    report_path.write_text(json.dumps(report), encoding="utf-8")
    monkeypatch.setattr(runner, "range_from_record", lambda *_a, **_k: route)

    decision = runner.resolve_hosted_source_gate_route(tmp_path, report_path)

    assert decision == {
        "route": "DOCS_ONLY",
        "checkpoint": None,
        "profile": None,
    }


@pytest.mark.parametrize(
    "paths",
    (
        (
            "src/trading_bot/portfolio_manager/account_reconciliation.py",
            "tests/portfolio_manager/test_account_reconciliation.py",
        ),
        _PAR5_C2_PUBLICATION_PATHS,
        tuple(sorted(runner.ARCH152_PM_PAR8_R_C1_CORRECTION_PATHS)),
    ),
    ids=("pm-source", "c2-route", "par8-r-c1"),
)
def test_feature_par3_authority_expands_to_the_predecessor_union(
    monkeypatch, tmp_path: Path, paths: tuple[str, ...]
):
    route = _par3_range(tmp_path, paths)
    monkeypatch.setattr(runner, "ARCH152_PM_PAR3_BASE", route.base)
    if set(paths) == runner.ARCH152_PM_PAR8_R_C1_CORRECTION_PATHS:
        monkeypatch.setattr(runner, "ARCH152_PM_PAR8_R_C1_PREDECESSOR", route.base)
    state = runner._git_state(tmp_path)
    registered = runner._checkpoint_specs()
    selected = {
        name: replace(registered[name], authority_check=lambda _repo: ())
        for name in (
            runner.ARCH152_PM1_NAME,
            runner.ARCH152_PM2D_B1_NAME,
            runner.ARCH152_PM_PAR2_NAME,
        )
    }
    monkeypatch.setattr(runner, "_checkpoint_specs", lambda: selected)
    monkeypatch.setattr(current, "current_authority_check", lambda _repo: ())
    monkeypatch.setattr(current, "local_feature_range", lambda *_a, **_k: route)

    result = current.evaluate_source_authority(
        tmp_path, publication_context=current.PublicationContext.FEATURE
    )

    assert result.passed
    assert result.checkpoints == (
        runner.ARCH152_PM1_NAME,
        runner.ARCH152_PM2D_B1_NAME,
        runner.ARCH152_PM_PAR2_NAME,
    )
    assert state["branch"] == runner.ARCH152_PM_PAR2_BRANCH


def test_par3_active_and_prepublication_selection_include_current_pm_inventory(
    monkeypatch, tmp_path: Path
):
    paths = (
        "src/trading_bot/portfolio_manager/account_reconciliation.py",
        "tests/portfolio_manager/test_account_reconciliation.py",
        "tests/portfolio_manager/first/test_growth.py",
        "tests/portfolio_manager/second/test_growth.py",
    )
    route = _par3_range(tmp_path, paths)
    monkeypatch.setattr(runner, "ARCH152_PM_PAR3_BASE", route.base)
    monkeypatch.setattr(
        runner,
        "_ci_changes",
        lambda _repo, _head: {
            "base": route.base,
            "changed_paths": list(route.changed_paths),
            "publication_route": {
                "checkpoint": runner.ARCH152_PM_PAR2_NAME,
                "range": route.to_record(),
            },
        },
    )
    spec = runner._checkpoint_specs()[runner.ARCH152_PM_PAR2_NAME]

    active = runner._active_checkpoint_tests(spec, repo_root=tmp_path, phase="tests")
    prepublication = runner._prepublication_admission_tests(
        route.changed_paths,
        repo_root=tmp_path,
        publication_range=route,
    )
    steps = runner.build_verification_steps(
        spec,
        python_executable="python",
        basetemp=tmp_path / "pytest-temp",
        tests=active,
        ruff_paths=(
            *spec.ruff_paths,
            *runner._current_portfolio_manager_python_paths(tmp_path),
        ),
        pytest_import_mode=runner._portfolio_manager_test_import_mode(active),
    )

    for selected in (active, prepublication):
        assert "tests/portfolio_manager/test_account_reconciliation.py" in selected
        assert "tests/portfolio_manager/first/test_growth.py" in selected
        assert "tests/portfolio_manager/second/test_growth.py" in selected
    assert set(runner.ARCH152_PM_PAR2_TEST_PATHS) <= set(active)
    assert "tests/portfolio_manager/test_account_reconciliation.py" in steps[-1].argv
    assert (
        "src/trading_bot/portfolio_manager/account_reconciliation.py" in steps[1].argv
    )
    assert "--import-mode=importlib" in steps[-1].argv
    assert runner._portfolio_manager_test_import_mode(prepublication) == "importlib"

    growth_modules = (
        "tests/portfolio_manager/first/test_growth.py",
        "tests/portfolio_manager/second/test_growth.py",
    )
    focused_spec = replace(spec, tests=growth_modules, ruff_paths=())
    growth_step = runner.build_verification_steps(
        focused_spec,
        python_executable=sys.executable,
        basetemp=tmp_path / "growth-pytest-temp",
        tests=growth_modules,
        ruff_paths=(),
        pytest_import_mode=runner._portfolio_manager_test_import_mode(prepublication),
        junitxml=tmp_path / "growth-junit.xml",
    )[-1]
    completed = subprocess.run(
        growth_step.argv,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert "2 passed" in completed.stdout
    junit = ElementTree.parse(tmp_path / "growth-junit.xml").getroot()
    assert len(junit.findall(".//testcase")) == 2
    assert not junit.findall(".//failure")
    assert not junit.findall(".//error")


def test_feature_par2_authority_expands_to_the_accepted_predecessor_union(monkeypatch):
    state = {
        "head": "a" * 40,
        "tree": "b" * 40,
        "branch": runner.ARCH152_PM_PAR2_BRANCH,
        "porcelain": "",
    }
    route = current.PublicationRange(
        base="c" * 40,
        head=state["head"],
        tree=state["tree"],
        branch=state["branch"],
        source="LOCAL_LIVE_FEATURE",
        changed_paths=runner.ARCH152_PM_PAR2_UNIQUE_PATHS,
    )
    registered = runner._checkpoint_specs()
    selected = {
        name: replace(registered[name], authority_check=lambda _repo: ())
        for name in (
            runner.ARCH152_PM1_NAME,
            runner.ARCH152_PM2D_B1_NAME,
            runner.ARCH152_PM_PAR2_NAME,
        )
    }
    monkeypatch.setattr(runner, "_git_state", lambda _: state.copy())
    monkeypatch.setattr(current, "current_authority_check", lambda _: ())
    monkeypatch.setattr(runner, "_checkpoint_specs", lambda: selected)
    monkeypatch.setattr(current, "local_feature_range", lambda *_a, **_k: route)
    monkeypatch.setattr(
        runner,
        "resolve_ci_checkpoint",
        lambda *_a, **_k: runner.ARCH152_PM_PAR2_NAME,
    )
    result = current.evaluate_source_authority(
        Path("candidate"), publication_context=current.PublicationContext.FEATURE
    )
    assert result.passed
    assert result.checkpoints == (
        runner.ARCH152_PM1_NAME,
        runner.ARCH152_PM2D_B1_NAME,
        runner.ARCH152_PM_PAR2_NAME,
    )


@pytest.mark.parametrize(
    "failing_name",
    (None, runner.ARCH152_PM1_NAME),
    ids=("all-authorities-pass", "predecessor-authority-fails"),
)
def test_hosted_source_static_par2_verification_checks_predecessor_union(
    monkeypatch, tmp_path: Path, failing_name: str | None
):
    state = {
        "head": "a" * 40,
        "tree": "b" * 40,
        "branch": runner.ARCH152_PM_PAR2_BRANCH,
        "porcelain": "",
    }
    callbacks = []
    registered = runner._checkpoint_specs()

    def inert(name):
        def check(_repo):
            callbacks.append(name)
            return ("inert predecessor failure",) if name == failing_name else ()

        return check

    selected = {
        name: replace(registered[name], authority_check=inert(name))
        for name in (
            runner.ARCH152_PM1_NAME,
            runner.ARCH152_PM2D_B1_NAME,
            runner.ARCH152_PM_PAR2_NAME,
        )
    }
    route = current.PublicationRange(
        base="c" * 40,
        head=state["head"],
        tree=state["tree"],
        branch=state["branch"],
        source="LOCAL_LIVE_FEATURE",
        changed_paths=runner.ARCH152_PM_PAR2_UNIQUE_PATHS,
    )
    monkeypatch.setattr(runner, "_git_state", lambda _repo: state.copy())
    monkeypatch.setattr(runner, "_checkpoint_specs", lambda: selected)
    monkeypatch.setattr(runner, "_source_gate_phase", lambda: "static")
    monkeypatch.setattr(runner, "_source_gate_shard", lambda: None)
    monkeypatch.setattr(current, "current_authority_check", lambda _repo: ())
    monkeypatch.setattr(current, "local_feature_range", lambda *_a, **_k: route)
    monkeypatch.setattr(
        runner,
        "resolve_ci_checkpoint",
        lambda *_a, **_k: runner.ARCH152_PM_PAR2_NAME,
    )
    monkeypatch.setattr(
        runner,
        "build_verification_steps",
        lambda *_a, **_k: tuple(
            runner.Step(name, (sys.executable, "-c", "pass"))
            for name in ("git_diff_check", "ruff_check", "ruff_format")
        ),
    )

    passed, report = runner.verify_checkpoint(
        selected[runner.ARCH152_PM_PAR2_NAME],
        repo_root=Path(__file__).resolve().parents[3],
        evidence_root=tmp_path / "evidence",
    )

    assert passed is (failing_name is None)
    assert report.is_file()
    assert callbacks == [
        runner.ARCH152_PM1_NAME,
        runner.ARCH152_PM2D_B1_NAME,
        runner.ARCH152_PM_PAR2_NAME,
    ]


@pytest.mark.parametrize("shared_path", runner.ARCH152_PM_SHARED_CAMPAIGN_PATHS)
def test_pm1_hosted_tests_add_campaign_regression_for_shared_paths(
    monkeypatch, tmp_path: Path, shared_path: str
):
    campaign_source = tmp_path / runner.ARCH152_PM_CAMPAIGN_SOURCE_PATH
    campaign_test = tmp_path / runner.ARCH152_PM_CAMPAIGN_TEST_PATH
    campaign_source.parent.mkdir(parents=True)
    campaign_source.write_text("# inert campaign source fixture\n", encoding="utf-8")
    campaign_test.parent.mkdir(parents=True)
    campaign_test.write_text("# inert campaign test fixture\n", encoding="utf-8")
    state = {
        "head": "a" * 40,
        "tree": "b" * 40,
        "branch": runner.ARCH152_PM1_BRANCH,
        "porcelain": "",
    }
    calls = []
    monkeypatch.setattr(runner, "_git_state", lambda _repo: state.copy())
    monkeypatch.setattr(runner, "_source_gate_phase", lambda: "tests")
    monkeypatch.setattr(runner, "_source_gate_shard", lambda: None)
    monkeypatch.setattr(
        runner,
        "_ci_changes",
        lambda _repo, _head: {"base": "c" * 40, "changed_paths": [shared_path]},
    )
    monkeypatch.setattr(
        runner,
        "_current_commit_changed_paths",
        lambda _repo: pytest.fail("unverified single-commit paths were used"),
    )
    monkeypatch.setattr(
        runner, "_source_pytest_basetemp", lambda *_a, **_k: tmp_path / "basetemp"
    )
    monkeypatch.setattr(
        runner,
        "_execute_step",
        lambda step, **_kwargs: calls.append(step) or _outcome(step.name, 0),
    )

    passed, report = runner.verify_checkpoint(
        runner._checkpoint_specs()[runner.ARCH152_PM1_NAME],
        repo_root=tmp_path,
        evidence_root=tmp_path / "evidence",
    )

    assert passed
    pytest_step = next(step for step in calls if step.name == "pytest")
    assert runner.ARCH152_PM_CAMPAIGN_TEST_PATH in pytest_step.argv
    payload = json.loads(report.read_text(encoding="utf-8"))
    assert runner.ARCH152_PM_CAMPAIGN_TEST_PATH in payload["executed_tests"]


def test_pm1_hosted_tests_add_campaign_when_event_range_proof_is_unavailable(
    monkeypatch, tmp_path: Path
):
    campaign_source = tmp_path / runner.ARCH152_PM_CAMPAIGN_SOURCE_PATH
    campaign_source.parent.mkdir(parents=True)
    campaign_source.write_text("# current campaign source fixture\n", encoding="utf-8")
    state = {
        "head": "a" * 40,
        "tree": "b" * 40,
        "branch": runner.ARCH152_PM1_BRANCH,
        "porcelain": "",
    }
    calls = []
    monkeypatch.setattr(runner, "_git_state", lambda _repo: state.copy())
    monkeypatch.setattr(runner, "_source_gate_phase", lambda: "tests")
    monkeypatch.setattr(runner, "_source_gate_shard", lambda: None)
    monkeypatch.setattr(
        runner, "_ci_changes", lambda _repo, _head: {"base": None, "changed_paths": []}
    )
    monkeypatch.setattr(
        runner,
        "_current_commit_changed_paths",
        lambda _repo: pytest.fail("unverified single-commit paths were used"),
    )
    monkeypatch.setattr(
        runner, "_source_pytest_basetemp", lambda *_a, **_k: tmp_path / "basetemp"
    )
    monkeypatch.setattr(
        runner,
        "_execute_step",
        lambda step, **_kwargs: calls.append(step) or _outcome(step.name, 0),
    )

    passed, report = runner.verify_checkpoint(
        runner._checkpoint_specs()[runner.ARCH152_PM1_NAME],
        repo_root=tmp_path,
        evidence_root=tmp_path / "evidence",
    )

    assert passed
    pytest_step = next(step for step in calls if step.name == "pytest")
    assert runner.ARCH152_PM_CAMPAIGN_TEST_PATH in pytest_step.argv
    payload = json.loads(report.read_text(encoding="utf-8"))
    assert runner.ARCH152_PM_CAMPAIGN_TEST_PATH in payload["executed_tests"]


@pytest.mark.parametrize("shared_path", runner.ARCH152_PM_SHARED_CAMPAIGN_PATHS)
def test_prepublication_shared_paths_guard_campaign_test_inventory(
    tmp_path: Path, shared_path: str
):
    campaign_source = tmp_path / "candidate" / runner.ARCH152_PM_CAMPAIGN_SOURCE_PATH
    candidate = tmp_path / "candidate"
    campaign_test = candidate / runner.ARCH152_PM_CAMPAIGN_TEST_PATH
    campaign_source.parent.mkdir(parents=True)
    campaign_source.write_text("# inert campaign source fixture\n", encoding="utf-8")
    campaign_test.parent.mkdir(parents=True)
    campaign_test.write_text("# inert campaign test fixture\n", encoding="utf-8")

    selected = runner._prepublication_admission_tests(
        (shared_path,), repo_root=candidate
    )
    missing = runner._prepublication_admission_tests(
        (shared_path,), repo_root=tmp_path / "historical-without-campaign"
    )
    source_without_test = tmp_path / "current-without-campaign-test"
    source_path = source_without_test / runner.ARCH152_PM_CAMPAIGN_SOURCE_PATH
    source_path.parent.mkdir(parents=True)
    source_path.write_text("# current campaign source fixture\n", encoding="utf-8")
    source_missing_test = runner._prepublication_admission_tests(
        (shared_path,), repo_root=source_without_test
    )
    malformed = runner._prepublication_admission_tests(
        (shared_path + "/../",), repo_root=candidate
    )

    assert runner.ARCH152_PM_CAMPAIGN_TEST_PATH in selected
    assert runner.ARCH152_PM_CAMPAIGN_TEST_PATH not in missing
    assert runner.ARCH152_PM_CAMPAIGN_TEST_PATH in source_missing_test
    assert runner.ARCH152_PM_CAMPAIGN_TEST_PATH not in malformed


def test_par2_graph_requires_the_true_multi_parent_campaign_topology(tmp_path: Path):
    _git(tmp_path, "init", "--quiet")
    _git(tmp_path, "config", "user.email", "par2@example.invalid")
    _git(tmp_path, "config", "user.name", "PAR2 tests")
    (tmp_path / "README.md").write_text("base\n", encoding="utf-8")
    _git(tmp_path, "add", "README.md")
    _git(tmp_path, "commit", "--quiet", "-m", "base")
    base = _git(tmp_path, "rev-parse", "HEAD")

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
            *runner.ARCH152_PM_PAR2_CAMPAIGN_PATHS,
            *runner.ARCH152_PM_PAR2_WORKSTREAM_TEST_PATHS[5:],
        ),
    )
    tips: list[str] = []
    for index, paths in enumerate(stream_paths):
        branch = f"par2-stream-{index}"
        _git(tmp_path, "checkout", "-b", branch)
        for relative in paths:
            target = tmp_path / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(f"stream {index}\n", encoding="utf-8")
        _git(tmp_path, "add", "--", *paths)
        _git(tmp_path, "commit", "--quiet", "-m", branch)
        tips.append(_git(tmp_path, "rev-parse", "HEAD"))
        _git(tmp_path, "checkout", "--detach", base)

    _git(tmp_path, "merge", "--no-ff", "--no-edit", *tips)
    assert (
        runner._arch152_pm_par2_graph_failures(
            tmp_path,
            expected_base=base,
            expected_tips=tuple(tips),
        )
        == ()
    )
    assert runner._arch152_pm_par2_graph_failures(
        tmp_path,
        expected_base=base,
        expected_tips=tuple(reversed(tips)),
    )
