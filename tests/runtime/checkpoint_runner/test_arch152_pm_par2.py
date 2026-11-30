from __future__ import annotations

import json
import subprocess
import sys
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
    )
    return completed.stdout.strip()


def _par3_range(root: Path, paths: tuple[str, ...]) -> current.PublicationRange:
    _git(root, "init", "--quiet")
    _git(root, "config", "user.email", "par3@example.invalid")
    _git(root, "config", "user.name", "PAR3 tests")
    _git(root, "checkout", "-b", runner.ARCH152_PM_PAR2_BRANCH)
    (root / "README.md").write_text("base\n", encoding="utf-8")
    _git(root, "add", "README.md")
    _git(root, "commit", "--quiet", "-m", "base")
    base = _git(root, "rev-parse", "HEAD")
    for relative in paths:
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        contents = (
            "def test_par3_fixture():\n    assert True\n"
            if relative.startswith("tests/")
            else "PAR3 fixture\n"
        )
        target.write_text(contents, encoding="utf-8")
    _git(root, "add", "--", *paths)
    _git(root, "commit", "--quiet", "-m", "PAR3 completion")
    changed_paths = tuple(_git(root, "diff", "--name-only", base, "HEAD").splitlines())
    return current.range_from_git_objects(
        root,
        {
            "base": base,
            "head": _git(root, "rev-parse", "HEAD"),
            "tree": _git(root, "rev-parse", "HEAD^{tree}"),
            "branch": runner.ARCH152_PM_PAR2_BRANCH,
            "source": "LOCAL_LIVE_FEATURE",
            "changed_paths": list(changed_paths),
        },
    )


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


def test_feature_par3_authority_expands_to_the_predecessor_union(
    monkeypatch, tmp_path: Path
):
    route = _par3_range(
        tmp_path,
        (
            "src/trading_bot/portfolio_manager/account_reconciliation.py",
            "tests/portfolio_manager/test_account_reconciliation.py",
        ),
    )
    monkeypatch.setattr(runner, "ARCH152_PM_PAR3_BASE", route.base)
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
