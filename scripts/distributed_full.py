"Current distributed FULL workflow and exact integration-reuse adapter."

import ast
import re
from collections.abc import Callable
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from typing import Any

from scripts.run_test_certification import (
    FULL_LANE_COUNT,
    FULL_LANE_NAMES,
    FULL_TOPOLOGY_VERSION,
)

FULL_JOB_NAMES = tuple(f"certification-full ({lane})" for lane in FULL_LANE_NAMES)
HISTORICAL_FULL_TOPOLOGY_VERSION = "unversioned-seven-lane"
HISTORICAL_FULL_LANE_NAMES = tuple(f"broad-{index}" for index in range(1, 8))
HISTORICAL_FULL_JOB_NAMES = tuple(
    f"certification-full ({lane})" for lane in HISTORICAL_FULL_LANE_NAMES
)
SKIPPED_FULL_JOB = "certification-full (broad-${{ matrix.lane }})"
WORKFLOW_PATH = ".github/workflows/checkpoint-source-gates.yml"
CERTIFICATION_SOURCE_PATH = "scripts/run_test_certification.py"

# Windows PowerShell 5.1 represents zero native stdout lines as $null. Capture
# the line vector explicitly and keep the detached-only condition in this owner.
FULL_DETACHED_BRANCH_BOOTSTRAP = """$CurrentBranchLines = @(git branch --show-current)
if ($LASTEXITCODE -ne 0) {
    throw 'Failed to inspect certification checkout branch'
}
if ($CurrentBranchLines.Count -eq 0) {
    $CurrentBranch = ''
}
elseif ($CurrentBranchLines.Count -eq 1) {
    $CurrentBranch = ([string]$CurrentBranchLines[0]).Trim()
}
else {
    throw 'Ambiguous certification checkout branch output'
}
if ($CurrentBranch -ne '') {
    throw "Certification branch mismatch: $CurrentBranch"
}
"""


def full_matrix_job(
    predecessor: str, *, lane_names: tuple[str, ...] = FULL_LANE_NAMES
) -> str:
    "Derive isolated FULL execution from the shared canonical toolchain/steps."
    job = predecessor.replace(
        (
            "    name: certification-tests (${{ needs.source-static."
            "outputs.checkpoint }} / ${{ needs.source-static.outputs"
            ".certification_profile }})"
        ),
        "    name: certification-full (broad-${{ matrix.lane }})",
    ).replace(
        "needs.source-static.outputs.certification_profile != ''",
        "needs.source-static.outputs.certification_profile == 'full'",
    )
    job = job.replace(
        "    steps:\n",
        (
            "    strategy:\n      fail-fast: false\n      matrix:\n    "
            "    lane: ["
            + ", ".join(str(index) for index in range(1, len(lane_names) + 1))
            + "]\n\n    steps:\n"
        ),
        1,
    )
    job = job.replace(
        "          fetch-depth: 0",
        "          fetch-depth: 0\n          ref: ${{ github.sha }}",
        1,
    )
    job = job.replace(
        (
            "          CERT_PROFILE: ${{ needs.source-static.outputs"
            ".certification_profile }}"
        ),
        (
            "          CERT_PROFILE: full\n          FULL_LANE: ${{ m"
            "atrix.lane }}\n          SOURCE_STATIC_RESULT: ${{ needs"
            ".source-static.result }}\n          SOURCE_STATIC_HEAD: "
            "${{ github.sha }}"
        ),
    )
    job = job.replace(
        "              --profile $env:CERT_PROFILE `",
        (
            "              --profile $env:CERT_PROFILE `\n           "
            "   --lane $env:FULL_LANE `\n              --ci-source-st"
            "atic `"
        ),
    )
    job = job.replace(
        "          $CurrentBranch = (git branch --show-current).Trim()\n", ""
    )
    job = job.replace(
        (
            "          if ($CurrentBranch -ne $env:EXPECTED_BRANCH) {\n"
            '            throw "Certification branch mismatch: $CurrentBranch"\n'
            "          }\n"
        ),
        "".join(
            "          " + line + "\n"
            for line in FULL_DETACHED_BRANCH_BOOTSTRAP.splitlines()
        ),
    )
    job = job.replace(
        (
            "canonical-certification-${{ needs.source-static.outputs"
            ".certification_profile }}"
        ),
        "canonical-certification-full-broad-${{ matrix.lane }}",
    )
    # Missing/partial evidence is never a successful hygiene assertion.
    job = job.replace("            exit 0\n", "            exit 86\n")
    job = job.replace("if-no-files-found: ignore", "if-no-files-found: error")
    job = job.replace(
        "          $Wall = [double]$Summary.wall_seconds",
        (
            "          if ($Summary.status -ne 'passed' -or $Summary"
            ".executed_lanes.Count -ne 1 -or $Summary.executed_lanes"
            "[0] -ne 'broad-${{ matrix.lane }}') { exit 86 }\n       "
            "   $Wall = [double]$Summary.wall_seconds"
        ),
    )
    return "  certification-full:\n" + job


def full_aggregate(predecessor: str) -> str:
    "Require the selected canonical route and skip the irrelevant route."
    result = predecessor.replace(
        "full-tests, certification-tests]",
        "full-tests, certification-tests, certification-full]",
    )
    result = result.replace(
        "          REUSE:",
        (
            "          FULL_CERT_RESULT: ${{ needs.certification-ful"
            "l.result }}\n          REUSE:"
        ),
    )
    result = result.replace(
        '            test "$CERT_RESULT" = "skipped"',
        (
            '            test "$CERT_RESULT" = "skipped"\n           '
            ' test "$FULL_CERT_RESULT" = "skipped"'
        ),
    )
    result = result.replace(
        '            test "$CERT_RESULT" = "success"',
        (
            '            if [ "$CERT_PROFILE" = "full" ]; then\n     '
            '         test "$CERT_RESULT" = "skipped"\n              '
            'test "$FULL_CERT_RESULT" = "success"\n            elif ['
            ' "$CERT_PROFILE" = "robinhood" ]; then\n              te'
            'st "$CERT_RESULT" = "success"\n              test "$FULL'
            '_CERT_RESULT" = "skipped"\n            else\n            '
            "  exit 1\n            fi"
        ),
    )
    return result


def _predecessor_workflow(workflow: str, *, lane_names: tuple[str, ...]) -> str:
    "Validate one exact FULL matrix then reconstruct input to the older owner."
    if "  certification-full:\n" not in workflow:
        return workflow
    before, _, rest = workflow.partition("  certification-tests:\n")
    robinhood, _, rest = rest.partition("  certification-full:\n")
    matrix, _, aggregate = rest.partition("  source-gates:\n")
    old = robinhood.replace(
        "needs.source-static.outputs.certification_profile == 'robinhood'",
        "needs.source-static.outputs.certification_profile != ''",
    )
    # Reconstruct the aggregate by reversing only the exact additive changes.
    original = "  source-gates:\n" + aggregate
    original = original.replace(
        "full-tests, certification-tests, certification-full]",
        "full-tests, certification-tests]",
    )
    original = original.replace(
        ("          FULL_CERT_RESULT: ${{ needs.certification-full.result }}\n"), ""
    )
    original = original.replace(
        (
            '            test "$CERT_RESULT" = "skipped"\n           '
            ' test "$FULL_CERT_RESULT" = "skipped"'
        ),
        '            test "$CERT_RESULT" = "skipped"',
    )
    start = original.find('            if [ "$CERT_PROFILE" = "full" ]; then\n')
    if start >= 0:
        end = original.find("            fi\n", start)
        original = (
            original[:start]
            + '            test "$CERT_RESULT" = "success"\n'
            + original[end + len("            fi\n") :]
        )
    if "  certification-full:\n" + matrix != full_matrix_job(
        old, lane_names=lane_names
    ) or "  source-gates:\n" + aggregate != full_aggregate(original):
        raise ValueError("Distributed FULL topology drift")
    return before + "  certification-tests:\n" + old + original


def predecessor_workflow(workflow: str) -> str:
    """Project the current v2 FULL workflow to its frozen predecessor owner."""
    return _predecessor_workflow(workflow, lane_names=FULL_LANE_NAMES)


def historical_predecessor_workflow(workflow: str) -> str:
    """Project an independently proven historical seven-lane workflow."""
    return _predecessor_workflow(workflow, lane_names=HISTORICAL_FULL_LANE_NAMES)


def _top_level_assignment(tree: ast.Module, name: str) -> ast.expr | None:
    matches: list[ast.expr] = []
    for node in tree.body:
        if isinstance(node, ast.Assign):
            if any(
                isinstance(target, ast.Name) and target.id == name
                for target in node.targets
            ):
                matches.append(node.value)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            if node.target.id == name and node.value is not None:
                matches.append(node.value)
    if len(matches) > 1:
        raise ValueError("duplicate certification topology declaration")
    return matches[0] if matches else None


def _lane_names_from_source(
    node: ast.expr | None, lane_count: int
) -> tuple[str, ...] | None:
    if node is None:
        return None
    try:
        value = ast.literal_eval(node)
    except (ValueError, TypeError):
        value = None
    if type(value) in (tuple, list) and all(type(item) is str for item in value):
        return tuple(value)

    # The current runner declares its lane keys from the frozen count. Parse
    # only that small expression shape; never execute source from a candidate.
    expected = (
        ast.parse("tuple(f'broad-{index}' for index in range(1, FULL_LANE_COUNT + 1))")
        .body[0]
        .value
    )
    if ast.dump(node, include_attributes=False) == ast.dump(
        expected, include_attributes=False
    ):
        return tuple(f"broad-{index}" for index in range(1, lane_count + 1))
    return None


def _legacy_runner_proves_seven(tree: ast.Module, source: str) -> bool:
    """Recognize the immutable pre-count runner's explicit seven-lane contract."""
    has_seven_range = any(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "range"
        and len(node.args) == 2
        and all(isinstance(arg, ast.Constant) for arg in node.args)
        and node.args[0].value == 1
        and node.args[1].value == 8
        for node in ast.walk(tree)
    )
    return has_seven_range and "1..7" in source


def _source_full_topology(
    runner_source: str, workflow_source: str
) -> tuple[str, ...] | None:
    """Return lanes only when source stamp and the same-source workflow agree."""
    try:
        runner_tree = ast.parse(runner_source)
        version_node = _top_level_assignment(runner_tree, "FULL_TOPOLOGY_VERSION")
        count_node = _top_level_assignment(runner_tree, "FULL_LANE_COUNT")
        names_node = _top_level_assignment(runner_tree, "FULL_LANE_NAMES")
        if count_node is None:
            if (
                version_node is not None
                or names_node is not None
                or not _legacy_runner_proves_seven(runner_tree, runner_source)
            ):
                return None
            lane_count = len(HISTORICAL_FULL_LANE_NAMES)
        else:
            lane_count = ast.literal_eval(count_node)
        if type(lane_count) is not int or lane_count < 1:
            return None
        lane_names = _lane_names_from_source(names_node, lane_count)
        matrix = re.findall(r"(?m)^        lane: \[([0-9, ]+)\]$", workflow_source)
        if len(matrix) != 1:
            return None
        matrix_lanes = tuple(f"broad-{value.strip()}" for value in matrix[0].split(","))
        if matrix[0] != ", ".join(str(index) for index in range(1, lane_count + 1)):
            return None
        projected_workflow = _project_pm_sync_route_for_topology(workflow_source)
        if version_node is not None:
            version = ast.literal_eval(version_node)
            if (
                type(version) is str
                and version == FULL_TOPOLOGY_VERSION
                and lane_count == FULL_LANE_COUNT
                and lane_names == FULL_LANE_NAMES
                and matrix_lanes == FULL_LANE_NAMES
                and _workflow_full_matrix_matches(
                    projected_workflow, lane_names=FULL_LANE_NAMES
                )
            ):
                return FULL_LANE_NAMES
            return None
        # Before v2, immutable source has no topology stamp. Accept that shape
        # only when its own runner explicitly says seven and its own workflow
        # has the matching reviewed seven-lane matrix.
        if (
            lane_count == len(HISTORICAL_FULL_LANE_NAMES)
            and (
                count_node is None
                or lane_names is None
                or lane_names == HISTORICAL_FULL_LANE_NAMES
            )
            and matrix_lanes == HISTORICAL_FULL_LANE_NAMES
            and _workflow_full_matrix_matches(
                projected_workflow, lane_names=HISTORICAL_FULL_LANE_NAMES
            )
        ):
            return HISTORICAL_FULL_LANE_NAMES
        return None
    except (SyntaxError, ValueError, TypeError):
        return None


def _project_pm_sync_route_for_topology(workflow: str) -> str:
    """Strip the current PM adapter before checking its shared FULL job block."""
    try:
        from scripts.checkpoint_runner import (
            _project_current_pm_sync_workflow_to_predecessor,
        )

        return _project_current_pm_sync_workflow_to_predecessor(workflow)
    except (ValueError, ImportError):
        # Immutable sources before the PM adapter retain their own exact matrix.
        return workflow


def _workflow_full_matrix_matches(
    workflow: str, *, lane_names: tuple[str, ...]
) -> bool:
    """Check the exact distributed job and aggregate after the route projection."""
    try:
        _predecessor_workflow(workflow, lane_names=lane_names)
    except (IndexError, ValueError, TypeError):
        return False
    return True


def checked_full_topology_for_source(
    repo_root: Path,
    source_head: str,
    *,
    expected_tree: str | None = None,
    git_output: Callable[..., str] | None = None,
) -> tuple[str, ...] | None:
    """Read topology provenance from the certified commit, not the live tree."""
    if (
        type(source_head) is not str
        or re.fullmatch(r"[0-9a-f]{40}", source_head) is None
    ):
        return None
    if git_output is None:
        from scripts.checkpoint_runner import _git_output

        git_output = _git_output
    try:
        source_tree = git_output(repo_root, "show", "-s", "--format=%T", source_head)
        if re.fullmatch(r"[0-9a-f]{40}", source_tree) is None or (
            expected_tree is not None and expected_tree != source_tree
        ):
            return None
        runner_source = git_output(
            repo_root, "show", f"{source_head}:{CERTIFICATION_SOURCE_PATH}"
        )
        workflow_source = git_output(
            repo_root, "show", f"{source_head}:{WORKFLOW_PATH}"
        )
        return _source_full_topology(runner_source, workflow_source)
    except (OSError, RuntimeError, ValueError, TypeError):
        return None


def current_source_topology_failures(
    repo_root: Path, *, workflow: str | None = None
) -> tuple[str, ...]:
    """Validate the current source stamp and exact nine-lane workflow matrix."""
    try:
        runner_source = (repo_root / CERTIFICATION_SOURCE_PATH).read_text(
            encoding="utf-8"
        )
        workflow_source = (
            workflow
            if workflow is not None
            else (repo_root / WORKFLOW_PATH).read_text(encoding="utf-8")
        )
        if _source_full_topology(runner_source, workflow_source) != FULL_LANE_NAMES:
            return ("current FULL source/workflow topology drift",)
        predecessor_workflow(_project_pm_sync_route_for_topology(workflow_source))
    except (OSError, UnicodeError, ValueError, TypeError):
        return ("current FULL source/workflow topology drift",)
    return ()


def _find_reusable_topology(predecessor: Callable, specs: Any, **kwargs: Any) -> dict:
    "Prove source-bound FULL jobs before the unchanged run/repository proof."
    lookup = kwargs["lookup"]
    repo_root = kwargs.pop("_full_topology_repo_root", None)
    topology_git_output = kwargs.pop("_full_topology_git_output", None)
    if repo_root is None:
        repo_root = Path(__file__).resolve().parents[1]
    originals = {}
    runs = {}
    topology_by_run: dict[int, tuple[str, ...]] = {}

    def adapted(path: str) -> object:
        value = lookup(path)
        if not path.endswith("/jobs?per_page=100"):
            if type(value) is dict and "head_branch" in value and "id" in value:
                runs[value["id"]] = value
            return value
        if type(value) is not dict or type(value.get("jobs")) is not list:
            raise ValueError("Malformed job page")
        jobs = value["jobs"]
        if value.get("total_count") != len(jobs) or len(jobs) > 100:
            raise ValueError("Incomplete job page")
        names = [job["name"] for job in jobs]
        if len(set(names)) != len(names):
            raise ValueError("Duplicate job identity")
        canonical = [
            job for job in jobs if job["name"].startswith("certification-full")
        ]
        if not canonical:
            # ROBINHOOD/broad evidence remains on its existing projection.
            if any(
                name.startswith("certification-tests (") and name.endswith(" / full)")
                for name in names
            ):
                raise ValueError("Missing distributed FULL jobs")
            return value
        if len(canonical) == 1 and canonical[0]["name"] == SKIPPED_FULL_JOB:
            job = canonical[0]
            if (
                job["status"] != "completed"
                or job["conclusion"] != "skipped"
                or job.get("steps") not in (None, [])
                or any(name.endswith(" / full)") for name in names)
            ):
                raise ValueError("Skipped FULL matrix provenance drift")
            bindings = [value for value in jobs if value is not job]
            if not bindings or not all(
                job[key] == bindings[0][key]
                for key in ("run_id", "run_attempt", "head_sha")
            ):
                raise ValueError("Skipped FULL matrix identity mismatch")
            originals[path] = jobs
            normalized = [value for value in jobs if value is not job]
            return {**value, "jobs": normalized, "total_count": len(normalized)}
        run_ids = {job.get("run_id") for job in jobs if type(job) is dict}
        if len(run_ids) != 1 or type(next(iter(run_ids))) is not int:
            raise ValueError("FULL job page has mixed run identities")
        run_id = next(iter(run_ids))
        source_run = runs.get(run_id)
        if type(source_run) is not dict or type(source_run.get("head_sha")) is not str:
            raise ValueError("FULL job source identity is unavailable")
        from scripts.checkpoint_runner import SOURCE_REPOSITORY

        source_commit = lookup(
            f"repos/{SOURCE_REPOSITORY}/git/commits/{source_run['head_sha']}"
        )
        source_tree = (
            source_commit.get("tree", {}).get("sha")
            if type(source_commit) is dict and type(source_commit.get("tree")) is dict
            else None
        )
        if (
            type(source_commit) is not dict
            or source_commit.get("sha") != source_run["head_sha"]
            or type(source_tree) is not str
        ):
            raise ValueError("FULL source commit tree is unavailable")
        lane_names = checked_full_topology_for_source(
            repo_root,
            source_run["head_sha"],
            expected_tree=source_tree,
            git_output=topology_git_output,
        )
        if lane_names is None:
            raise ValueError("FULL source/workflow topology is unproven")
        topology_by_run[run_id] = lane_names
        expected_full_jobs = tuple(
            f"certification-full ({lane})" for lane in lane_names
        )
        normalized = [deepcopy(job) for job in jobs if job not in canonical]
        if set(job["name"] for job in canonical) == set(expected_full_jobs):
            skipped = [
                job
                for job in normalized
                if job["name"].startswith("certification-tests (")
            ]
            if (
                len(skipped) != 1
                or skipped[0]["conclusion"] != "skipped"
                or skipped[0]["status"] != "completed"
                or skipped[0].get("steps") != []
            ):
                raise ValueError("Irrelevant canonical route was not skipped")
            binding = skipped[0]
            from scripts.checkpoint_runner import (
                ARCH152_PM2D_B1_BRANCH,
                REVIEWED_SKIPPED_CERTIFICATION_JOB,
                resolve_ci_certification_profile,
                resolve_ci_checkpoint,
            )

            run = runs[binding["run_id"]]
            if run.get("head_branch") == ARCH152_PM2D_B1_BRANCH:
                route = run.get("_source_static_publication_route")
                if type(route) is not dict:
                    raise ValueError("Missing exact B1 source-static route proof")
                checkpoint = route.get("checkpoint")
            else:
                checkpoint = resolve_ci_checkpoint(specs, run["head_branch"], "push")
            expected = f"certification-tests ({checkpoint} / full)"
            if resolve_ci_certification_profile(checkpoint) != "full" or binding[
                "name"
            ] not in {expected, REVIEWED_SKIPPED_CERTIFICATION_JOB}:
                raise ValueError("Wrong canonical profile")
            ids = [job.get("id") for job in canonical]
            if any(type(value) is not int or value <= 0 for value in ids) or len(
                set(ids)
            ) != len(expected_full_jobs):
                raise ValueError("FULL lanes require distinct job IDs")
            for job in canonical:
                if not (
                    job["status"] == "completed"
                    and job["conclusion"] == "success"
                    and job["run_attempt"] == 1
                    and all(
                        job[key] == binding[key]
                        for key in ("run_id", "run_attempt", "head_sha")
                    )
                ):
                    raise ValueError("Incomplete FULL lane success")
                steps = job["steps"]
                step_map = {step["name"]: step for step in steps}
                if len(step_map) != len(steps) or not all(
                    step_map.get(name, {}).get("status") == "completed"
                    and step_map[name].get("conclusion") == "success"
                    for name in (
                        "Run canonical certification profile",
                        "Enforce canonical certification hygiene budget",
                    )
                ):
                    raise ValueError("Missing FULL functional/hygiene success")
            combined = deepcopy(canonical[0])
            combined["name"] = expected
            normalized.remove(binding)
            normalized.append(combined)
        else:
            raise ValueError("Missing, malformed or extra FULL lane identity")
        originals[path] = jobs
        return {**value, "jobs": normalized, "total_count": len(normalized)}

    result = predecessor(specs, **{**kwargs, "lookup": adapted})
    if result.get("reuse"):
        path = (
            f"repos/{result['repository']}/actions/runs/{result['run_id']}"
            "/attempts/1/jobs?per_page=100"
        )
        if path in originals:
            result["jobs"] = originals[path]
            if result.get("profile") == "full":
                lane_names = topology_by_run.get(result["run_id"])
                if lane_names is not None:
                    result["full_lane_jobs"] = [
                        f"certification-full ({lane})" for lane in lane_names
                    ]
                    result["full_topology_version"] = (
                        FULL_TOPOLOGY_VERSION
                        if lane_names == FULL_LANE_NAMES
                        else HISTORICAL_FULL_TOPOLOGY_VERSION
                    )
    return result


def find_reusable(predecessor: Callable, specs: Any, **kwargs: Any) -> dict:
    """Validate one reviewed canonical retry without repinning historical policy.

    Attempt 2 is invoked only by the operator after independent review. This
    read-only adapter does not decide retry eligibility or launch retries.
    The historical evaluator consumes a projection of the *current attempt's*
    complete job view. Only attempt numbers are projected after consistency
    checks; all repository/workflow/source/topology/step checks still apply.
    Original run/job metadata is returned as evidence, including carried jobs'
    original timestamps. No attempt-1 API evidence is modified or replaced.
    """
    from scripts.checkpoint_runner import (
        ARCH152_PM1_NAME,
        ARCH152_PM2D_B1_BRANCH,
        ARCH152_PM2D_B1_NAME,
        ARCH152_PM_PAR2_NAME,
        SOURCE_REPOSITORY,
        _github_ci_metadata,
        _github_ci_source_static_lookup,
        resolve_ci_certification_profile,
        resolve_ci_checkpoint,
        verify_source_static_publication_route,
    )

    lookup = kwargs["lookup"]
    repo_root = kwargs.get("repo_root", Path(__file__).resolve().parents[1])
    predecessor_kwargs = {
        key: value for key, value in kwargs.items() if key != "repo_root"
    }
    runs = {}
    details = {}
    job_views = {}
    route_proofs = {}
    route_choice: str | None = None
    route_aware_specs = dict(specs)

    def bind_route_checkpoint(checkpoint: str) -> None:
        nonlocal route_choice
        if route_choice is not None and route_choice != checkpoint:
            raise ValueError("Ambiguous B1 source-static route checkpoints")
        if checkpoint not in {
            ARCH152_PM1_NAME,
            ARCH152_PM2D_B1_NAME,
            ARCH152_PM_PAR2_NAME,
        }:
            raise ValueError("Unsupported B1 source-static checkpoint")
        route_choice = checkpoint
        others = tuple(
            name
            for name in (
                ARCH152_PM1_NAME,
                ARCH152_PM2D_B1_NAME,
                ARCH152_PM_PAR2_NAME,
            )
            if name != checkpoint
        )
        for other in others:
            route_aware_specs[other] = replace(
                route_aware_specs[other],
                remote_branch=f"route-proof-disabled/{other}",
            )

    def project_run(run):
        branch = run.get("head_branch")
        route = None
        if branch == ARCH152_PM2D_B1_BRANCH:
            run_id = run.get("id")
            head = run.get("head_sha")
            repository = run.get("repository")
            head_repository = run.get("head_repository")
            repository_id = repository.get("id") if type(repository) is dict else None
            if (
                type(run_id) is not int
                or type(head) is not str
                or type(repository) is not dict
                or repository.get("full_name") != SOURCE_REPOSITORY
                or type(repository_id) is not int
                or type(head_repository) is not dict
                or head_repository.get("full_name") != SOURCE_REPOSITORY
                or head_repository.get("id") != repository_id
            ):
                raise ValueError("Invalid B1 feature-run identity")
            cache_key = (
                run_id,
                run.get("run_attempt"),
                head,
                branch,
                repository_id,
            )
            route = route_proofs.get(cache_key)
            if route is None:
                route_lookup = (
                    _github_ci_source_static_lookup
                    if lookup is _github_ci_metadata
                    else lookup
                )
                commit = lookup(f"repos/{SOURCE_REPOSITORY}/git/commits/{head}")
                if (
                    type(commit) is not dict
                    or commit.get("sha") != head
                    or type(commit.get("tree")) is not dict
                    or type(commit["tree"].get("sha")) is not str
                ):
                    raise ValueError("B1 feature commit identity is unavailable")
                route = verify_source_static_publication_route(
                    route_lookup,
                    repo_root=repo_root,
                    repository=SOURCE_REPOSITORY,
                    repository_id=repository_id,
                    run=run,
                )
                if route["range"]["tree"] != commit["tree"]["sha"]:
                    raise ValueError("B1 source-static route tree mismatch")
                route_proofs[cache_key] = route
            run = {**run, "_source_static_publication_route": route}
            checkpoint = route["checkpoint"]
            bind_route_checkpoint(checkpoint)
        else:
            checkpoint = resolve_ci_checkpoint(specs, branch, "push")
        if (
            type(run.get("run_attempt")) is int
            and run["run_attempt"] == 2
            and resolve_ci_certification_profile(checkpoint) in {"full", "robinhood"}
        ):
            return {**run, "run_attempt": 1}
        return run

    def current_attempt_view(path: str) -> object:
        if "/attempts/1/jobs?" in path:
            run_id = int(path.split("/actions/runs/", 1)[1].split("/", 1)[0])
            run = runs[run_id]
            attempt = run["run_attempt"]
            if type(attempt) is not int or attempt not in (1, 2):
                raise ValueError("Canonical attempts are limited to 1 and 2")
            actual_path = path.replace("/attempts/1/", f"/attempts/{attempt}/")
            value = lookup(actual_path)
            if type(value) is not dict or type(value.get("jobs")) is not list:
                raise ValueError("Malformed current-attempt job view")
            jobs = value["jobs"]
            if any(
                type(job) is not dict
                or type(job.get("run_attempt")) is not int
                or job["run_attempt"] != attempt
                or job.get("run_id") != run_id
                or job.get("head_sha") != run["head_sha"]
                for job in jobs
            ):
                raise ValueError("Current-attempt job provenance mismatch")
            job_views[run_id] = jobs
            return {**value, "jobs": [{**job, "run_attempt": 1} for job in jobs]}

        value = lookup(path)
        if type(value) is dict and type(value.get("workflow_runs")) is list:
            for run in value["workflow_runs"]:
                runs[run["id"]] = run
            return {
                **value,
                "workflow_runs": [project_run(run) for run in value["workflow_runs"]],
            }
        if type(value) is dict and "head_branch" in value and "id" in value:
            listed = runs[value["id"]]
            if (
                type(value.get("run_attempt")) is not int
                or value["run_attempt"] != listed["run_attempt"]
            ):
                raise ValueError("Run attempt changed during proof")
            details[value["id"]] = value
            return project_run(value)
        return value

    try:
        result = _find_reusable_topology(
            predecessor,
            route_aware_specs,
            **{
                **predecessor_kwargs,
                "lookup": current_attempt_view,
                "_full_topology_repo_root": repo_root,
            },
        )
    except (KeyError, ValueError, TypeError, IndexError):
        return {"reuse": False, "reason": "provenance_not_proven"}
    if result.get("reuse"):
        run_id = result["run_id"]
        result["run_attempt"] = details[run_id]["run_attempt"]
        result["run"] = details[run_id]
        result["jobs"] = job_views[run_id]
        if details[run_id].get("head_branch") == ARCH152_PM2D_B1_BRANCH:
            key = (
                run_id,
                details[run_id].get("run_attempt"),
                details[run_id].get("head_sha"),
                details[run_id].get("head_branch"),
                details[run_id].get("repository", {}).get("id"),
            )
            proof = route_proofs.get(key)
            if type(proof) is not dict:
                return {"reuse": False, "reason": "provenance_not_proven"}
            result["publication_route"] = proof
    return result
