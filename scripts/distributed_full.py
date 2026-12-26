"Current distributed FULL workflow and exact integration-reuse adapter."

import argparse
import ast
import hashlib
import io
import json
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Callable, Mapping, Sequence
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
ACTIVE_COVERAGE_SCHEMA = "arch152-active-coverage-from-full/v2"
HISTORICAL_ACTIVE_COVERAGE_SCHEMA = "arch152-active-coverage-from-full/v1"
ACTIVE_COVERAGE_JOB_NAME = "active-coverage-from-full"
ACTIVE_COVERAGE_STEP_NAME = "Verify active coverage from FULL certification"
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


def project_active_coverage_workflow_to_predecessor(workflow: str) -> str:
    """Strip the exact reviewed active-coverage job in either token schema."""
    job_block = (
        "\n".join(
            (
                "  active-coverage-from-full:",
                "    needs: [source-static, certification-full]",
                "    permissions:",
                "      contents: read",
                "      actions: read",
                "    if: needs.source-static.outputs.mode != 'DOCS_ONLY' && "
                "needs.source-static.outputs.route == 'ACTIVE' && "
                "needs.source-static.outputs.certification_profile == 'full' && "
                "needs.source-static.outputs.checkpoint == "
                "'arch152-pm-parallel-portfolio-manager-completion' && "
                "needs.source-static.outputs.reuse_evidence_class != "
                "'pm_feature_synchronization'",
                "    runs-on: windows-latest",
                "    timeout-minutes: 10",
                "",
                "    steps:",
                "      - name: Check out repository",
                "        uses: actions/checkout@v4",
                "        with:",
                "          fetch-depth: 0",
                "          ref: ${{ github.sha }}",
                "",
                "      - name: Set up Python 3.14",
                "        uses: actions/setup-python@v5",
                "        with:",
                '          python-version: "3.14"',
                "",
                "      - name: Install active coverage dependencies",
                "        shell: pwsh",
                "        run: |",
                "          $ErrorActionPreference = 'Stop'",
                "          python -m pip install --upgrade pip",
                (
                    '          python -m pip install "pytest>=8.0,<9.0"'
                    ' "tzdata>=2024.1,<2027.0" "PySide6>=6.10.1,<6.11"'
                    ' "numpy==2.5.1" "scipy==1.18.0"'
                ),
                "",
                "      - name: Download canonical FULL lane artifacts",
                "        uses: actions/download-artifact@v4",
                "        with:",
                "          pattern: canonical-certification-full-broad-*",
                "          path: ${{ runner.temp }}/active-coverage-from-full-lanes",
                "",
                "      - name: Verify active coverage from FULL certification",
                "        env:",
                "          GH_TOKEN: ${{ github.token }}",
                "          EXPECTED_REPOSITORY: ${{ github.repository }}",
                "          EXPECTED_WORKFLOW: ${{ github.workflow }}",
                "          EXPECTED_RUN_ID: ${{ github.run_id }}",
                "          EXPECTED_RUN_ATTEMPT: ${{ github.run_attempt }}",
                "          EXPECTED_HEAD: ${{ github.sha }}",
                "          EXPECTED_BRANCH: ${{ github.ref_name }}",
                "          EXPECTED_CHECKPOINT: "
                "${{ needs.source-static.outputs.checkpoint }}",
                "          SOURCE_STATIC_RESULT: ${{ needs.source-static.result }}",
                "          LANES_DIR: "
                "${{ runner.temp }}/active-coverage-from-full-lanes",
                "          REPORT_PATH: "
                "${{ runner.temp }}/active-coverage-from-full/report.json",
                "        shell: powershell",
                "        run: |",
                "          $ErrorActionPreference = 'Stop'",
                "          & python -B -m scripts.distributed_full "
                "verify-active-coverage `",
                "              --root . `",
                "              --lanes-dir $env:LANES_DIR `",
                "              --output $env:REPORT_PATH `",
                "              --expected-repository $env:EXPECTED_REPOSITORY `",
                "              --expected-workflow $env:EXPECTED_WORKFLOW `",
                "              --expected-run-id $env:EXPECTED_RUN_ID `",
                "              --expected-run-attempt $env:EXPECTED_RUN_ATTEMPT `",
                "              --expected-head $env:EXPECTED_HEAD `",
                "              --expected-branch $env:EXPECTED_BRANCH `",
                "              --expected-checkpoint $env:EXPECTED_CHECKPOINT `",
                "              --source-static-result $env:SOURCE_STATIC_RESULT",
                "          exit $LASTEXITCODE",
                "",
                "      - name: Upload active coverage proof",
                "        if: always()",
                "        uses: actions/upload-artifact@v4",
                "        with:",
                "          name: checkpoint-source-gate-active-coverage-from-full",
                "          path: |",
                "            ${{ runner.temp }}/active-coverage-from-full/report.json",
                "          if-no-files-found: error",
                "",
            )
        )
        + "\n"
    )
    historical_job_block = job_block.replace(
        "          GH_TOKEN: ${{ github.token }}\n", "", 1
    )
    matches = [
        candidate
        for candidate in (job_block, historical_job_block)
        if workflow.count(candidate) == 1
    ]
    if (
        len(matches) != 1
        or sum(
            workflow.count(candidate) for candidate in (job_block, historical_job_block)
        )
        != 1
    ):
        raise ValueError("active-coverage-from-full job block drift")
    projected = workflow.replace(matches[0], "", 1)
    replacements = (
        (
            "    if: needs.source-static.outputs.mode != 'DOCS_ONLY' && "
            "needs.source-static.outputs.route == 'ACTIVE' && "
            "needs.source-static.outputs.reuse_evidence_class != "
            "'pm_feature_synchronization' && "
            "!(needs.source-static.outputs.certification_profile == 'full' && "
            "needs.source-static.outputs.checkpoint == "
            "'arch152-pm-parallel-portfolio-manager-completion')\n",
            "    if: needs.source-static.outputs.mode != 'DOCS_ONLY' && "
            "needs.source-static.outputs.route == 'ACTIVE' && "
            "needs.source-static.outputs.reuse_evidence_class != "
            "'pm_feature_synchronization'\n",
        ),
        (
            "    needs: [source-static, active-tests, active-coverage-from-full, "
            "full-tests, certification-tests, certification-full]\n",
            "    needs: [source-static, active-tests, full-tests, "
            "certification-tests, certification-full]\n",
        ),
        (
            "          ACTIVE_COVERAGE_RESULT: "
            "${{ needs.active-coverage-from-full.result }}\n",
            "",
        ),
        (
            '            test "$ACTIVE_RESULT" = "skipped"\n'
            '            test "$ACTIVE_COVERAGE_RESULT" = "skipped"\n'
            '            test "$FULL_RESULT" = "skipped"\n'
            '            test "$CERT_RESULT" = "skipped"\n'
            '            test "$FULL_CERT_RESULT" = "skipped"\n'
            '          elif [ "$MODE" = "DOCS_ONLY" ]; then\n',
            '            test "$ACTIVE_RESULT" = "skipped"\n'
            '            test "$FULL_RESULT" = "skipped"\n'
            '            test "$CERT_RESULT" = "skipped"\n'
            '            test "$FULL_CERT_RESULT" = "skipped"\n'
            '          elif [ "$MODE" = "DOCS_ONLY" ]; then\n',
        ),
        (
            '          elif [ "$MODE" = "DOCS_ONLY" ]; then\n'
            '            test "$ACTIVE_RESULT" = "skipped"\n'
            '            test "$ACTIVE_COVERAGE_RESULT" = "skipped"\n'
            '            test "$FULL_RESULT" = "skipped"\n'
            '            test "$CERT_RESULT" = "skipped"\n'
            '            test "$FULL_CERT_RESULT" = "skipped"\n',
            '          elif [ "$MODE" = "DOCS_ONLY" ]; then\n'
            '            test "$ACTIVE_RESULT" = "skipped"\n'
            '            test "$FULL_RESULT" = "skipped"\n'
            '            test "$CERT_RESULT" = "skipped"\n'
            '            test "$FULL_CERT_RESULT" = "skipped"\n',
        ),
        (
            '            test -z "$CERT_PROFILE"\n'
            '            test "$ACTIVE_RESULT" = "skipped"\n'
            '            test "$ACTIVE_COVERAGE_RESULT" = "skipped"\n'
            '            test "$FULL_RESULT" = "skipped"\n',
            '            test -z "$CERT_PROFILE"\n'
            '            test "$ACTIVE_RESULT" = "skipped"\n'
            '            test "$FULL_RESULT" = "skipped"\n',
        ),
        (
            '          elif [ "$ROUTE" = "ACTIVE" ] && [ -n "$CERT_PROFILE" ]; then\n'
            '            test "$FULL_RESULT" = "skipped"\n'
            '            if [ "$CERT_PROFILE" = "full" ] && [ "$CHECKPOINT" = '
            '"arch152-pm-parallel-portfolio-manager-completion" ]; then\n'
            '              test "$ACTIVE_RESULT" = "skipped"\n'
            '              test "$ACTIVE_COVERAGE_RESULT" = "success"\n'
            '              test "$CERT_RESULT" = "skipped"\n'
            '              test "$FULL_CERT_RESULT" = "success"\n'
            '            elif [ "$CERT_PROFILE" = "full" ]; then\n'
            '              test "$ACTIVE_RESULT" = "success"\n'
            '              test "$ACTIVE_COVERAGE_RESULT" = "skipped"\n'
            '              test "$CERT_RESULT" = "skipped"\n'
            '              test "$FULL_CERT_RESULT" = "success"\n'
            '            elif [ "$CERT_PROFILE" = "robinhood" ]; then\n'
            '              test "$ACTIVE_RESULT" = "success"\n'
            '              test "$ACTIVE_COVERAGE_RESULT" = "skipped"\n'
            '              test "$CERT_RESULT" = "success"\n'
            '              test "$FULL_CERT_RESULT" = "skipped"\n'
            "            else\n"
            "              exit 1\n"
            "            fi\n",
            '          elif [ "$ROUTE" = "ACTIVE" ] && [ -n "$CERT_PROFILE" ]; then\n'
            '            test "$ACTIVE_RESULT" = "success"\n'
            '            test "$FULL_RESULT" = "skipped"\n'
            '            if [ "$CERT_PROFILE" = "full" ]; then\n'
            '              test "$CERT_RESULT" = "skipped"\n'
            '              test "$FULL_CERT_RESULT" = "success"\n'
            '            elif [ "$CERT_PROFILE" = "robinhood" ]; then\n'
            '              test "$CERT_RESULT" = "success"\n'
            '              test "$FULL_CERT_RESULT" = "skipped"\n'
            "            else\n"
            "              exit 1\n"
            "            fi\n",
        ),
        (
            '          elif [ "$ROUTE" = "ACTIVE" ]; then\n'
            '            test "$ACTIVE_RESULT" = "success"\n'
            '            test "$ACTIVE_COVERAGE_RESULT" = "skipped"\n'
            '            test "$FULL_RESULT" = "success"\n',
            '          elif [ "$ROUTE" = "ACTIVE" ]; then\n'
            '            test "$ACTIVE_RESULT" = "success"\n'
            '            test "$FULL_RESULT" = "success"\n',
        ),
        (
            "          else\n"
            '            test "$ACTIVE_RESULT" = "skipped"\n'
            '            test "$ACTIVE_COVERAGE_RESULT" = "skipped"\n'
            '            test "$FULL_RESULT" = "success"\n',
            "          else\n"
            '            test "$ACTIVE_RESULT" = "skipped"\n'
            '            test "$FULL_RESULT" = "success"\n',
        ),
    )
    for current, predecessor in replacements:
        if projected.count(current) != 1:
            raise ValueError("active-coverage-from-full workflow projection drift")
        projected = projected.replace(current, predecessor, 1)
    return projected


def source_uses_active_coverage_from_full(
    repo_root: Path,
    source_head: str,
    *,
    expected_tree: str | None = None,
    git_output: Callable[..., str] | None = None,
) -> bool:
    """Return True iff the exact source workflow uses active-coverage-from-full."""
    if (
        type(source_head) is not str
        or re.fullmatch(r"[0-9a-f]{40}", source_head) is None
    ):
        return False
    if git_output is None:
        from scripts.checkpoint_runner import _git_output

        git_output = _git_output
    try:
        source_tree = git_output(repo_root, "show", "-s", "--format=%T", source_head)
        if re.fullmatch(r"[0-9a-f]{40}", source_tree) is None or (
            expected_tree is not None and expected_tree != source_tree
        ):
            return False
        workflow_source = git_output(
            repo_root, "show", f"{source_head}:{WORKFLOW_PATH}"
        )
        if f"  {ACTIVE_COVERAGE_JOB_NAME}:\n" not in workflow_source:
            return False
        project_active_coverage_workflow_to_predecessor(workflow_source)
        return True
    except (OSError, RuntimeError, ValueError, TypeError):
        return False


def source_requires_authenticated_active_coverage(
    repo_root: Path,
    source_head: str,
    *,
    expected_tree: str | None = None,
    git_output: Callable[..., str] | None = None,
) -> bool:
    """Select the v2 artifact contract from the exact certified source blob."""
    if not source_uses_active_coverage_from_full(
        repo_root,
        source_head,
        expected_tree=expected_tree,
        git_output=git_output,
    ):
        return False
    if git_output is None:
        from scripts.checkpoint_runner import _git_output

        git_output = _git_output
    try:
        source = git_output(
            repo_root, "show", f"{source_head}:scripts/distributed_full.py"
        )
    except (OSError, RuntimeError, ValueError, TypeError) as error:
        raise ValueError(
            "active-coverage source proof version is unavailable"
        ) from error
    if (
        f'ACTIVE_COVERAGE_SCHEMA = "{ACTIVE_COVERAGE_SCHEMA}"' in source
        and f'ACTIVE_COVERAGE_JOB_NAME = "{ACTIVE_COVERAGE_JOB_NAME}"' in source
    ):
        return True
    if (
        f'ACTIVE_COVERAGE_SCHEMA = "{HISTORICAL_ACTIVE_COVERAGE_SCHEMA}"' in source
        and f'ACTIVE_COVERAGE_JOB_NAME = "{ACTIVE_COVERAGE_JOB_NAME}"' in source
    ):
        return False
    raise ValueError("active-coverage source proof version is unrecognized")


def _project_pm_sync_route_for_topology(workflow: str) -> str:
    """Strip the current PM adapter before checking its shared FULL job block."""
    if f"  {ACTIVE_COVERAGE_JOB_NAME}:\n" in workflow:
        workflow = project_active_coverage_workflow_to_predecessor(workflow)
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
        from scripts.checkpoint_runner import (
            _project_current_bot_scoped_workflow_to_predecessor,
        )

        projected_workflow = _project_current_bot_scoped_workflow_to_predecessor(
            workflow_source
        )
        if _source_full_topology(runner_source, projected_workflow) != FULL_LANE_NAMES:
            return ("current FULL source/workflow topology drift",)
        predecessor_workflow(_project_pm_sync_route_for_topology(projected_workflow))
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
    active_coverage_by_run: dict[int, dict[str, Any]] = {}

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
            ac_jobs = [job for job in jobs if job["name"] == ACTIVE_COVERAGE_JOB_NAME]
            if ac_jobs:
                ac_job = ac_jobs[0]
                if (
                    ac_job["status"] != "completed"
                    or ac_job["conclusion"] != "skipped"
                    or ac_job.get("steps") not in (None, [])
                ):
                    raise ValueError("Skipped active-coverage-from-full drift")
                bindings = [item for item in jobs if item is not ac_job]
                if not bindings or not all(
                    ac_job[key] == bindings[0][key]
                    for key in ("run_id", "run_attempt", "head_sha")
                ):
                    raise ValueError(
                        "Skipped active-coverage-from-full identity mismatch"
                    )
                originals[path] = jobs
                normalized = [item for item in jobs if item is not ac_job]
                return {**value, "jobs": normalized, "total_count": len(normalized)}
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
            ac_jobs = [
                item for item in normalized if item["name"] == ACTIVE_COVERAGE_JOB_NAME
            ]
            if ac_jobs:
                ac_job = ac_jobs[0]
                if (
                    ac_job["status"] != "completed"
                    or ac_job["conclusion"] != "skipped"
                    or ac_job.get("steps") not in (None, [])
                    or not all(
                        ac_job[key] == bindings[0][key]
                        for key in ("run_id", "run_attempt", "head_sha")
                    )
                ):
                    raise ValueError("Skipped active-coverage-from-full drift")
                normalized = [item for item in normalized if item is not ac_job]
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
            uses_active_coverage = source_uses_active_coverage_from_full(
                repo_root,
                source_run["head_sha"],
                expected_tree=source_tree,
                git_output=topology_git_output,
            )
            active_coverage_jobs = [
                job for job in normalized if job["name"] == ACTIVE_COVERAGE_JOB_NAME
            ]
            from scripts.checkpoint_runner import ARCH152_PM_PAR2_NAME

            if uses_active_coverage:
                if len(active_coverage_jobs) != 1:
                    raise ValueError("Missing active-coverage-from-full job")
                ac_job = active_coverage_jobs[0]
                if not all(
                    ac_job.get(key) == binding[key]
                    for key in ("run_id", "run_attempt", "head_sha")
                ):
                    raise ValueError("active-coverage-from-full identity mismatch")
                if checkpoint == ARCH152_PM_PAR2_NAME:
                    active_jobs = [
                        job for job in normalized if job["name"] == "active-tests"
                    ]
                    if (
                        len(active_jobs) != 1
                        or active_jobs[0]["status"] != "completed"
                        or active_jobs[0]["conclusion"] != "skipped"
                        or active_jobs[0].get("steps") != []
                    ):
                        raise ValueError(
                            "active-tests was not skipped on PM FULL route"
                        )
                    ac_steps = ac_job.get("steps")
                    if (
                        ac_job["status"] != "completed"
                        or ac_job["conclusion"] != "success"
                        or type(ac_steps) is not list
                    ):
                        raise ValueError("Incomplete active-coverage-from-full success")
                    ac_step_map = {step["name"]: step for step in ac_steps}
                    if (
                        len(ac_step_map) != len(ac_steps)
                        or ac_step_map.get(ACTIVE_COVERAGE_STEP_NAME, {}).get("status")
                        != "completed"
                        or ac_step_map.get(ACTIVE_COVERAGE_STEP_NAME, {}).get(
                            "conclusion"
                        )
                        != "success"
                    ):
                        raise ValueError(
                            "Missing active-coverage-from-full step success"
                        )
                    requires_authenticated_active_coverage = (
                        source_requires_authenticated_active_coverage(
                            repo_root,
                            source_run["head_sha"],
                            expected_tree=source_tree,
                            git_output=topology_git_output,
                        )
                    )
                    repository_info = source_run.get("repository")
                    repository_id = (
                        repository_info.get("id")
                        if type(repository_info) is dict
                        else None
                    )
                    workflow_id = source_run.get("workflow_id")
                    workflow_name = source_run.get("name")
                    publication_route = source_run.get(
                        "_source_static_publication_route"
                    )
                    actual_attempt = source_run.get(
                        "_actual_run_attempt", source_run.get("run_attempt")
                    )
                    route_range = (
                        publication_route.get("range")
                        if type(publication_route) is dict
                        else None
                    )
                    if (
                        type(repository_info) is not dict
                        or repository_info.get("full_name") != SOURCE_REPOSITORY
                        or type(repository_id) is not int
                        or repository_id <= 0
                        or type(workflow_id) is not int
                        or workflow_id <= 0
                        or type(workflow_name) is not str
                        or not workflow_name
                        or type(publication_route) is not dict
                        or type(route_range) is not dict
                        or route_range.get("head") != source_run["head_sha"]
                        or route_range.get("tree") != source_tree
                        or route_range.get("branch") != source_run["head_branch"]
                        or type(actual_attempt) is not int
                        or actual_attempt not in (1, 2)
                    ):
                        raise ValueError(
                            "Missing active-coverage proof identity for exact reuse"
                        )
                    from scripts.develop_reuse_successor import (
                        _active_coverage_report_from_artifact,
                    )

                    active_coverage_by_run[run_id] = (
                        _active_coverage_report_from_artifact(
                            lookup,
                            prefix=f"repos/{SOURCE_REPOSITORY}",
                            workflow={"id": workflow_id, "name": workflow_name},
                            repository=SOURCE_REPOSITORY,
                            repository_id=repository_id,
                            head=source_run["head_sha"],
                            tree=source_tree,
                            branch=source_run["head_branch"],
                            run_id=run_id,
                            full_lanes=lane_names,
                            require_v2=requires_authenticated_active_coverage,
                            publication_route=publication_route,
                            jobs={job["name"]: job for job in canonical},
                            run_attempt=actual_attempt,
                        )
                    )
                    projected_active = deepcopy(ac_job)
                    projected_active["name"] = "active-tests"
                    projected_active["steps"] = [
                        {
                            "name": "Verify active checkpoint tests",
                            "status": "completed",
                            "conclusion": "success",
                        }
                    ]
                    normalized.remove(active_jobs[0])
                    normalized.remove(ac_job)
                    normalized.append(projected_active)
                else:
                    if (
                        ac_job["status"] != "completed"
                        or ac_job["conclusion"] != "skipped"
                        or ac_job.get("steps") != []
                    ):
                        raise ValueError(
                            "active-coverage-from-full was not skipped on non-PM route"
                        )
                    normalized.remove(ac_job)
            elif active_coverage_jobs:
                raise ValueError("Unexpected active-coverage-from-full job")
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
                if result["run_id"] in active_coverage_by_run:
                    result["active_coverage_evidence"] = active_coverage_by_run[
                        result["run_id"]
                    ]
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
        _HISTORICAL_GITHUB_CI_METADATA,
        ARCH152_PM1_NAME,
        ARCH152_PM2D_B1_BRANCH,
        ARCH152_PM2D_B1_NAME,
        ARCH152_PM_PAR2_NAME,
        SOURCE_REPOSITORY,
        _github_ci_source_static_lookup,
        resolve_ci_certification_profile,
        resolve_ci_checkpoint,
        verify_source_static_publication_route,
    )

    lookup = kwargs["lookup"]
    route_lookup = (
        _github_ci_source_static_lookup
        if lookup is _HISTORICAL_GITHUB_CI_METADATA
        else lookup
    )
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
            return {**run, "run_attempt": 1, "_actual_run_attempt": 2}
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

        if "/actions/artifacts/" in path or path.endswith("/artifacts?per_page=100"):
            return route_lookup(path)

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
    except (
        KeyError,
        ValueError,
        TypeError,
        IndexError,
        zipfile.BadZipFile,
        OSError,
        RuntimeError,
    ):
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


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _junit_classname_to_module(
    classname: str | None,
    file_attr: str | None,
    known_modules: set[str],
) -> str | None:
    if type(file_attr) is str and file_attr.strip():
        normalized = file_attr.strip().replace("\\", "/")
        if normalized in known_modules:
            return normalized
    if type(classname) is not str or not classname.strip():
        return None
    parts = classname.strip().split(".")
    for length in range(len(parts), 0, -1):
        candidate = "/".join(parts[:length]) + ".py"
        if candidate in known_modules:
            return candidate
    return None


def _parse_lane_junit(
    junit_path: Path, known_modules: set[str]
) -> dict[str, dict[str, int]]:
    per_module: dict[str, dict[str, int]] = {}
    for module, _identity, status in _parse_lane_junit_cases(junit_path, known_modules):
        counts = per_module.setdefault(
            module, {"cases": 0, "passed": 0, "skipped": 0, "failed": 0, "errors": 0}
        )
        counts["cases"] += 1
        counts[status] += 1
    return per_module


def _parse_lane_junit_cases(
    junit_path: Path, known_modules: set[str]
) -> list[tuple[str, str, str]]:
    """Return canonical module/nodeid/status records from one JUnit document."""
    try:
        tree = ET.parse(junit_path)
    except (OSError, ET.ParseError) as error:
        raise ValueError(f"Malformed JUnit XML {junit_path.name}: {error}") from None
    root = tree.getroot()
    testcases = list(root.iter("testcase"))
    if not testcases:
        raise ValueError(f"Empty JUnit XML {junit_path.name}")
    records: list[tuple[str, str, str]] = []
    for case in testcases:
        has_failure = case.find("failure") is not None
        has_error = case.find("error") is not None
        has_skipped = case.find("skipped") is not None
        if has_failure or has_error:
            raise ValueError(
                f"JUnit XML {junit_path.name} contains failing or errored testcase"
            )
        module = _junit_classname_to_module(
            case.attrib.get("classname"),
            case.attrib.get("file"),
            known_modules,
        )
        if module is None:
            raise ValueError(
                f"JUnit XML {junit_path.name} testcase cannot be mapped to an "
                f"executed module: {case.attrib.get('classname')!r}"
            )
        classname = case.attrib.get("classname", "")
        class_parts = classname.split(".") if classname else []
        module_parts = module[:-3].split("/")
        suffix = (
            class_parts[len(module_parts) :]
            if class_parts[: len(module_parts)] == module_parts
            else []
        )
        name = case.attrib.get("name")
        if type(name) is not str or not name:
            raise ValueError(f"JUnit XML {junit_path.name} has an unnamed testcase")
        nodeid = module + "::" + "::".join((*suffix, name))
        status = "skipped" if has_skipped else "passed"
        if has_failure:
            status = "failed"
        elif has_error:
            status = "errors"
        records.append((module, nodeid, status))
    return records


def _collect_expected_testcases(
    repo_root: Path, modules: Sequence[str], *, timeout_seconds: float = 120.0
) -> dict[str, tuple[str, ...]]:
    """Collect required nodeids independently of the hosted JUnit execution."""
    if not modules or len(modules) != len(set(modules)):
        raise ValueError("active module inventory must be non-empty and unique")
    command = [
        sys.executable,
        "-B",
        "-m",
        "pytest",
        "--collect-only",
        "-q",
        "-p",
        "no:cacheprovider",
        *modules,
    ]
    try:
        result = subprocess.run(
            command,
            cwd=repo_root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_seconds,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ValueError(
            f"independent active testcase collection failed: {error}"
        ) from None
    if result.returncode != 0 or len(result.stdout.encode("utf-8")) > 50_000_000:
        raise ValueError("independent active testcase collection did not complete")
    expected: dict[str, list[str]] = {module: [] for module in modules}
    for raw_line in result.stdout.splitlines():
        stripped = raw_line.strip()
        if "::" not in stripped:
            continue
        mod_part, rest = stripped.split("::", 1)
        nodeid = f"{mod_part.replace('\\', '/')}::{rest}"
        for module in modules:
            if nodeid.startswith(f"{module}::"):
                expected[module].append(nodeid)
                break
    if any(
        not nodeids or len(nodeids) != len(set(nodeids))
        for nodeids in expected.values()
    ):
        raise ValueError(
            "independent active testcase collection is incomplete or duplicated"
        )
    return {module: tuple(nodeids) for module, nodeids in expected.items()}


def _artifact_record(
    item: Mapping[str, Any],
    *,
    name: str,
    repository_id: int,
    run_id: int,
    run_attempt: int,
    head: str,
    branch: str,
) -> dict[str, Any]:
    artifact_id = item.get("id")
    digest = item.get("digest")
    size = item.get("size_in_bytes")
    workflow_run = item.get("workflow_run")
    if (
        type(artifact_id) is not int
        or artifact_id <= 0
        or item.get("name") != name
        or type(digest) is not str
        or re.fullmatch(r"sha256:[0-9a-f]{64}", digest) is None
        or type(size) is not int
        or size <= 0
        or item.get("expired") is not False
        or type(workflow_run) is not dict
        or workflow_run.get("id") != run_id
        or workflow_run.get("repository_id") != repository_id
        or workflow_run.get("head_repository_id") != repository_id
        or workflow_run.get("head_sha") != head
        or workflow_run.get("head_branch") != branch
    ):
        raise ValueError(f"artifact {name!r} has invalid hosted provenance metadata")
    return {
        "id": artifact_id,
        "name": name,
        "digest": digest,
        "size_in_bytes": size,
        "expired": False,
        "run_id": run_id,
        "run_attempt": run_attempt,
        "repository_id": repository_id,
        "head": head,
        "branch": branch,
    }


def _authenticated_lane_files(
    lookup: Callable[[str], object],
    *,
    prefix: str,
    artifact: Mapping[str, Any],
    lane_dir: Path,
    lane_name: str,
) -> None:
    """Bind extracted lane files to their authoritative GitHub artifact ZIP."""
    archive = lookup(f"{prefix}/actions/artifacts/{artifact['id']}/zip")
    if (
        type(archive) is not bytes
        or len(archive) != artifact["size_in_bytes"]
        or len(archive) > 100_000_000
        or hashlib.sha256(archive).hexdigest()
        != artifact["digest"].removeprefix("sha256:")
    ):
        raise ValueError(f"lane {lane_name} artifact digest or size mismatch")
    required = {"results.json", f"{lane_name}.xml"}
    found: dict[str, bytes] = {}
    try:
        with zipfile.ZipFile(io.BytesIO(archive)) as zipped:
            entries = zipped.infolist()
            if (
                len(entries) > 5_000
                or sum(item.file_size for item in entries) > 150_000_000
            ):
                raise ValueError(f"lane {lane_name} artifact contents exceed bounds")
            seen: set[str] = set()
            for entry in entries:
                path = Path(entry.filename.replace("\\", "/"))
                if (
                    entry.filename in seen
                    or path.is_absolute()
                    or ".." in path.parts
                    or entry.file_size > 50_000_000
                ):
                    raise ValueError(f"lane {lane_name} artifact path is malformed")
                seen.add(entry.filename)
                if entry.is_dir() or path.name not in required:
                    continue
                if path.name in found:
                    raise ValueError(
                        f"lane {lane_name} artifact has duplicate required files"
                    )
                found[path.name] = zipped.read(entry)
    except (OSError, zipfile.BadZipFile, RuntimeError) as error:
        raise ValueError(
            f"lane {lane_name} artifact archive is malformed: {error}"
        ) from None
    if set(found) != required:
        raise ValueError(f"lane {lane_name} artifact lacks required files")
    for name, payload in found.items():
        local_path = lane_dir / name
        if not local_path.is_file() or local_path.read_bytes() != payload:
            raise ValueError(
                f"lane {lane_name} extracted {name} differs from authenticated artifact"
            )


def verify_active_coverage_from_full(
    *,
    repo_root: Path,
    lanes_dir: Path,
    expected_repository: str,
    expected_workflow: str,
    expected_run_id: int,
    expected_run_attempt: int,
    expected_head: str,
    expected_branch: str,
    expected_checkpoint: str,
    source_static_result: str,
    expected_active_modules: Sequence[str] | None = None,
    expected_tree: str | None = None,
    lookup: Callable[[str], object] | None = None,
    expected_lane_inventories: Mapping[str, Sequence[str]] | None = None,
    expected_testcases: Mapping[str, Sequence[str]] | None = None,
    output_path: Path | None = None,
) -> dict[str, Any]:
    """Prove active FULL testcase execution from exact-source authenticated
    artifacts.
    """
    from scripts.checkpoint_runner import (
        ARCH152_PM_PAR2_NAME,
        _active_checkpoint_tests,
        _checkpoint_specs,
        _git_output,
        verify_source_static_publication_route,
    )
    from scripts.run_test_certification import (
        build_lanes,
        discover_inventory,
        select_inventory,
    )

    if source_static_result != "success":
        raise ValueError("source-static did not succeed")
    if expected_checkpoint != ARCH152_PM_PAR2_NAME:
        raise ValueError(
            f"active-coverage-from-full is scoped to {ARCH152_PM_PAR2_NAME}, "
            f"got {expected_checkpoint!r}"
        )
    if type(expected_repository) is not str or not expected_repository.strip():
        raise ValueError("expected_repository is required")
    if type(expected_workflow) is not str or not expected_workflow.strip():
        raise ValueError("expected_workflow is required")
    if type(expected_run_id) is not int or expected_run_id <= 0:
        raise ValueError("expected_run_id must be a positive integer")
    if type(expected_run_attempt) is not int or expected_run_attempt not in (1, 2):
        raise ValueError("expected_run_attempt must be 1 or 2")
    if (
        type(expected_head) is not str
        or re.fullmatch(r"[0-9a-f]{40}", expected_head) is None
    ):
        raise ValueError("expected_head must be a 40-char hex SHA")
    if type(expected_branch) is not str or not expected_branch.strip():
        raise ValueError("expected_branch is required")
    if lookup is None:
        raise ValueError("authenticated GitHub metadata lookup is required")

    if expected_tree is None:
        actual_head = _git_output(repo_root, "rev-parse", "HEAD").strip()
        if actual_head != expected_head:
            raise ValueError(
                f"Checked-out HEAD {actual_head} != expected {expected_head}"
            )
        expected_tree = _git_output(
            repo_root, "show", "-s", "--format=%T", "HEAD"
        ).strip()
    if (
        type(expected_tree) is not str
        or re.fullmatch(r"[0-9a-f]{40}", expected_tree) is None
    ):
        raise ValueError("expected_tree must be a 40-char hex SHA")

    prefix = f"repos/{expected_repository}"
    run = lookup(f"{prefix}/actions/runs/{expected_run_id}")
    repository = run.get("repository") if type(run) is dict else None
    head_repository = run.get("head_repository") if type(run) is dict else None
    repository_id = repository.get("id") if type(repository) is dict else None
    if (
        type(run) is not dict
        or type(repository_id) is not int
        or repository_id <= 0
        or repository.get("full_name") != expected_repository
        or type(head_repository) is not dict
        or head_repository.get("id") != repository_id
        or head_repository.get("full_name") != expected_repository
        or run.get("id") != expected_run_id
        or run.get("run_attempt") != expected_run_attempt
        or run.get("head_sha") != expected_head
        or run.get("head_branch") != expected_branch
        or run.get("event") != "push"
        or run.get("name") != expected_workflow
        or run.get("path") != WORKFLOW_PATH
        or type(run.get("workflow_id")) is not int
        or run.get("status") not in {"in_progress", "completed"}
    ):
        raise ValueError("hosted workflow run identity or attempt mismatch")
    source_static_route = verify_source_static_publication_route(
        lookup,
        repo_root=repo_root,
        repository=expected_repository,
        repository_id=repository_id,
        run=run,
    )
    publication_range = source_static_route.get("range")
    if (
        source_static_route.get("checkpoint") != expected_checkpoint
        or source_static_route.get("profile") != "full"
        or type(publication_range) is not dict
        or publication_range.get("head") != expected_head
        or publication_range.get("tree") != expected_tree
        or publication_range.get("branch") != expected_branch
        or publication_range.get("source") != "GITHUB_PUSH"
    ):
        raise ValueError("authenticated source-static publication range mismatch")

    jobs_page = lookup(
        f"{prefix}/actions/runs/{expected_run_id}/attempts/{expected_run_attempt}"
        "/jobs?per_page=100"
    )
    if (
        type(jobs_page) is not dict
        or type(jobs_page.get("jobs")) is not list
        or jobs_page.get("total_count") != len(jobs_page["jobs"])
        or len(jobs_page["jobs"]) > 100
    ):
        raise ValueError("hosted FULL job list is incomplete")
    jobs = [job for job in jobs_page["jobs"] if type(job) is dict]
    job_names = [job.get("name") for job in jobs]
    expected_job_names = {"source-static", *FULL_JOB_NAMES}
    allowed_companion_jobs = {
        "active-tests",
        "full-tests",
        ACTIVE_COVERAGE_JOB_NAME,
        "source-gates",
    }
    if (
        len(jobs) != len(jobs_page["jobs"])
        or any(type(name) is not str for name in job_names)
        or not expected_job_names.issubset(set(job_names))
        or any(
            name not in expected_job_names
            and name not in allowed_companion_jobs
            and not name.startswith("certification-tests (")
            for name in job_names
        )
    ):
        raise ValueError("hosted FULL lane job identities are incomplete or unexpected")
    if len(job_names) != len(set(job_names)):
        raise ValueError("hosted FULL lane job names are duplicated")
    jobs_by_name = {job["name"]: job for job in jobs}
    job_ids: dict[str, int] = {}
    for name in sorted(expected_job_names):
        job = jobs_by_name[name]
        job_id = job.get("id")
        if (
            type(job_id) is not int
            or job_id <= 0
            or job.get("run_id") != expected_run_id
            or job.get("run_attempt") != expected_run_attempt
            or job.get("head_sha") != expected_head
            or job.get("status") != "completed"
            or job.get("conclusion") != "success"
        ):
            raise ValueError(f"hosted job {name!r} identity or result is invalid")
        job_ids[name] = job_id
    if len(set(job_ids.values())) != len(job_ids):
        raise ValueError("hosted FULL job ids are duplicated")
    for step_name in (
        "Resolve source gate route",
        "Verify active checkpoint static authority",
    ):
        if not any(
            type(step) is dict
            and step.get("name") == step_name
            and step.get("conclusion") == "success"
            for step in jobs_by_name["source-static"].get("steps", [])
        ):
            raise ValueError(f"source-static step {step_name!r} did not succeed")
    lane_job_ids: dict[str, int] = {}
    for lane_name, job_name in zip(FULL_LANE_NAMES, FULL_JOB_NAMES, strict=True):
        steps = jobs_by_name[job_name].get("steps")
        required_steps = {
            "Run canonical certification profile",
            "Enforce canonical certification hygiene budget",
        }
        if type(steps) is not list or not required_steps.issubset(
            {
                step.get("name")
                for step in steps
                if type(step) is dict and step.get("conclusion") == "success"
            }
        ):
            raise ValueError(f"hosted FULL hygiene steps failed in {lane_name}")
        lane_job_ids[lane_name] = job_ids[job_name]

    artifacts_page = lookup(
        f"{prefix}/actions/runs/{expected_run_id}/artifacts?per_page=100"
    )
    if (
        type(artifacts_page) is not dict
        or type(artifacts_page.get("artifacts")) is not list
        or artifacts_page.get("total_count") != len(artifacts_page["artifacts"])
        or len(artifacts_page["artifacts"]) > 100
    ):
        raise ValueError("hosted artifact list is incomplete")
    artifact_names = [
        item.get("name") for item in artifacts_page["artifacts"] if type(item) is dict
    ]
    expected_artifact_names = {
        "checkpoint-source-gate-static",
        *(f"canonical-certification-full-{lane}" for lane in FULL_LANE_NAMES),
    }
    if len(artifact_names) != len(artifacts_page["artifacts"]):
        raise ValueError("hosted artifact metadata is malformed")
    artifact_records: dict[str, dict[str, Any]] = {}
    for name in expected_artifact_names:
        matching = [
            item for item in artifacts_page["artifacts"] if item.get("name") == name
        ]
        if len(matching) != 1:
            raise ValueError(
                f"required hosted artifact {name!r} is missing or ambiguous"
            )
        artifact_records[name] = _artifact_record(
            matching[0],
            name=name,
            repository_id=repository_id,
            run_id=expected_run_id,
            run_attempt=expected_run_attempt,
            head=expected_head,
            branch=expected_branch,
        )
    source_static_artifact = source_static_route.get("artifact")
    if type(source_static_artifact) is not dict or any(
        source_static_artifact.get(key)
        != artifact_records["checkpoint-source-gate-static"].get(key)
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
        )
    ):
        raise ValueError("source-static artifact identity differs from hosted metadata")

    if expected_active_modules is None:
        spec = _checkpoint_specs()[ARCH152_PM_PAR2_NAME]
        expected_active = tuple(
            _active_checkpoint_tests(
                spec,
                repo_root=repo_root,
                phase="tests",
                publication_range=publication_range,
                require_publication_range=True,
            )
        )
    else:
        expected_active = tuple(expected_active_modules)
    if not expected_active or len(expected_active) != len(set(expected_active)):
        raise ValueError("expected_active_modules must be non-empty and unique")
    expected_active_set = set(expected_active)

    if expected_lane_inventories is None:
        from scripts.run_test_certification import FULL_LANE_NAMES as CANONICAL_LANES

        inventory = select_inventory(discover_inventory(repo_root), "full")
        lane_inventory_map = build_lanes(repo_root, inventory, "full")
        if tuple(lane_inventory_map) != CANONICAL_LANES:
            raise ValueError("canonical FULL lane inventory order is invalid")
    else:
        lane_inventory_map = {
            lane: tuple(modules) for lane, modules in expected_lane_inventories.items()
        }
    if tuple(lane_inventory_map) != FULL_LANE_NAMES or any(
        not modules or len(modules) != len(set(modules))
        for modules in lane_inventory_map.values()
    ):
        raise ValueError("canonical FULL lane module inventories are malformed")
    if expected_testcases is None:
        collected_testcases = _collect_expected_testcases(repo_root, expected_active)
    else:
        collected_testcases = {
            module: tuple(nodeids) for module, nodeids in expected_testcases.items()
        }
    if set(collected_testcases) != expected_active_set or any(
        not nodeids or len(nodeids) != len(set(nodeids))
        for nodeids in collected_testcases.values()
    ):
        raise ValueError("independent required testcase inventory is malformed")

    if not lanes_dir.is_dir():
        raise ValueError(f"Lanes directory does not exist: {lanes_dir}")
    expected_lane_dirs = {
        f"canonical-certification-full-{lane}": lane for lane in FULL_LANE_NAMES
    }
    actual_entries = {entry.name: entry for entry in lanes_dir.iterdir()}
    if set(actual_entries) != set(expected_lane_dirs) or any(
        not entry.is_dir() for entry in actual_entries.values()
    ):
        raise ValueError(
            "Lanes directory must contain exactly the 9 canonical FULL lane "
            "artifact directories"
        )

    seen_results_digests: set[str] = set()
    seen_junit_digests: set[str] = set()
    active_module_lanes: dict[str, str] = {}
    verified_testcases: dict[str, list[str]] = {}
    lane_reports: dict[str, dict[str, Any]] = {}
    total_active_cases = 0

    for dir_name, lane_name in expected_lane_dirs.items():
        lane_dir = actual_entries[dir_name]
        results_path = lane_dir / "results.json"
        junit_path = lane_dir / f"{lane_name}.xml"
        if not results_path.is_file() or not junit_path.is_file():
            raise ValueError(f"Missing results.json or {lane_name}.xml in {dir_name}")
        results_sha = _sha256_file(results_path)
        junit_sha = _sha256_file(junit_path)
        if results_sha in seen_results_digests or junit_sha in seen_junit_digests:
            raise ValueError(f"Duplicate lane artifact digest detected in {lane_name}")
        seen_results_digests.add(results_sha)
        seen_junit_digests.add(junit_sha)

        try:
            summary = json.loads(results_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as error:
            raise ValueError(
                f"Malformed results.json in {lane_name}: {error}"
            ) from None
        if type(summary) is not dict:
            raise ValueError(f"results.json in {lane_name} must be a JSON object")
        if summary.get("profile") != "full":
            raise ValueError(f"Lane {lane_name} profile is not 'full'")
        if summary.get("status") != "passed":
            raise ValueError(f"Lane {lane_name} status is not 'passed'")
        if summary.get("full_topology_version") != FULL_TOPOLOGY_VERSION:
            raise ValueError(f"Lane {lane_name} full_topology_version mismatch")
        if summary.get("executed_lanes") != [lane_name]:
            raise ValueError(f"Lane {lane_name} executed_lanes mismatch")
        if summary.get("source_error"):
            raise ValueError(f"Lane {lane_name} reported source_error")
        if summary.get("hygiene_passed") is not True:
            raise ValueError(f"Lane {lane_name} hygiene_passed is not True")
        wall = summary.get("wall_seconds")
        if type(wall) not in (int, float) or wall >= 300:
            raise ValueError(f"Lane {lane_name} exceeded wall_seconds hygiene budget")
        final_source = summary.get("final_source")
        branch_ok = type(final_source) is dict and (
            final_source.get("branch") == expected_branch
            or (
                final_source.get("branch") == ""
                and final_source.get("feature_ref") == f"origin/{expected_branch}"
                and final_source.get("feature_head") == expected_head
                and final_source.get("live_feature_head") == expected_head
            )
        )
        if (
            type(final_source) is not dict
            or final_source.get("head") != expected_head
            or final_source.get("tree") != expected_tree
            or not branch_ok
        ):
            raise ValueError(f"Lane {lane_name} final_source identity mismatch")
        hosted_run = summary.get("hosted_run")
        if (
            type(hosted_run) is not dict
            or hosted_run.get("repository") != expected_repository
            or hosted_run.get("workflow") != expected_workflow
            or hosted_run.get("run_id") != expected_run_id
            or hosted_run.get("run_attempt") != expected_run_attempt
            or hosted_run.get("head") != expected_head
            or hosted_run.get("tree") != expected_tree
            or hosted_run.get("branch") != expected_branch
            or hosted_run.get("job") != "certification-full"
            or hosted_run.get("lane") != lane_name
        ):
            raise ValueError(f"Lane {lane_name} hosted run/attempt identity mismatch")
        children = summary.get("children")
        if (
            type(children) is not dict
            or set(children) != {lane_name}
            or type(children[lane_name]) is not dict
            or children[lane_name].get("exit_code") != 0
            or "error" in children[lane_name]
        ):
            raise ValueError(f"Lane {lane_name} child execution failed or malformed")

        executed_modules = summary.get("executed_modules")
        if (
            type(executed_modules) is not list
            or not executed_modules
            or any(type(m) is not str for m in executed_modules)
            or len(executed_modules) != len(set(executed_modules))
        ):
            raise ValueError(f"Lane {lane_name} executed_modules is malformed")

        executed_set = set(executed_modules)
        expected_lane_modules = tuple(lane_inventory_map[lane_name])
        if tuple(executed_modules) != expected_lane_modules:
            raise ValueError(
                f"Lane {lane_name} executed_modules differs from its "
                "canonical inventory"
            )
        lane_artifact = artifact_records[f"canonical-certification-full-{lane_name}"]
        _authenticated_lane_files(
            lookup,
            prefix=prefix,
            artifact=lane_artifact,
            lane_dir=lane_dir,
            lane_name=lane_name,
        )
        junit_records = _parse_lane_junit_cases(junit_path, executed_set)
        all_case_ids = [identity for _module, identity, _status in junit_records]
        if len(all_case_ids) != len(set(all_case_ids)):
            raise ValueError(f"Lane {lane_name} contains duplicate testcase identities")
        junit_counts = _parse_lane_junit(junit_path, executed_set)
        lane_active = [m for m in executed_modules if m in expected_active_set]
        lane_active_cases = 0
        for module in lane_active:
            if module in active_module_lanes:
                raise ValueError(
                    f"Duplicate active module {module!r} across lanes "
                    f"{active_module_lanes[module]} and {lane_name}"
                )
            active_module_lanes[module] = lane_name
            mod_counts = junit_counts.get(module)
            if (
                mod_counts is None
                or mod_counts["cases"] <= 0
                or mod_counts["passed"] != mod_counts["cases"]
                or mod_counts["skipped"] != 0
                or mod_counts["failed"] != 0
                or mod_counts["errors"] != 0
            ):
                raise ValueError(
                    f"Active module {module!r} in {lane_name} failed JUnit "
                    f"coverage check: {mod_counts!r}"
                )
            actual_ids = [
                identity
                for case_module, identity, status in junit_records
                if case_module == module and status == "passed"
            ]
            expected_ids = list(collected_testcases[module])
            if (
                len(actual_ids) != len(set(actual_ids))
                or set(actual_ids) != set(expected_ids)
                or len(actual_ids) != len(expected_ids)
            ):
                raise ValueError(
                    f"Active testcase identities for {module!r} in {lane_name} "
                    "do not match independent collection"
                )
            verified_testcases[module] = actual_ids
            lane_active_cases += len(actual_ids)

        total_active_cases += lane_active_cases
        lane_reports[lane_name] = {
            "artifact_directory": dir_name,
            "results_sha256": results_sha,
            "junit_sha256": junit_sha,
            "wall_seconds": wall,
            "executed_modules_count": len(executed_modules),
            "executed_modules": executed_modules,
            "active_modules": lane_active,
            "active_cases": lane_active_cases,
            "job_id": lane_job_ids[lane_name],
            "artifact": lane_artifact,
        }

    missing_active = sorted(expected_active_set - set(active_module_lanes))
    if missing_active:
        raise ValueError(
            f"Missing expected active modules in FULL lane artifacts: {missing_active}"
        )

    report: dict[str, Any] = {
        "schema": ACTIVE_COVERAGE_SCHEMA,
        "status": "passed",
        "repository": expected_repository,
        "workflow": expected_workflow,
        "run_id": expected_run_id,
        "run_attempt": expected_run_attempt,
        "head": expected_head,
        "tree": expected_tree,
        "branch": expected_branch,
        "checkpoint": expected_checkpoint,
        "publication_range": publication_range,
        "source_static_artifact": artifact_records["checkpoint-source-gate-static"],
        "full_lane_jobs": lane_job_ids,
        "full_lane_artifacts": {
            lane: artifact_records[f"canonical-certification-full-{lane}"]
            for lane in FULL_LANE_NAMES
        },
        "full_topology_version": FULL_TOPOLOGY_VERSION,
        "expected_active_modules": list(expected_active),
        "verified_active_modules": sorted(active_module_lanes),
        "active_module_lanes": active_module_lanes,
        "expected_testcases": {
            module: list(collected_testcases[module]) for module in expected_active
        },
        "verified_testcases": {
            module: sorted(verified_testcases[module]) for module in expected_active
        },
        "lanes": lane_reports,
        "totals": {
            "expected_active_modules": len(expected_active),
            "verified_active_modules": len(active_module_lanes),
            "active_cases": total_active_cases,
        },
    }
    if output_path is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(
            json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
    return report


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="distributed_full")
    subparsers = parser.add_subparsers(dest="command", required=True)
    verify = subparsers.add_parser("verify-active-coverage")
    verify.add_argument("--root", type=Path, required=True)
    verify.add_argument("--lanes-dir", type=Path, required=True)
    verify.add_argument("--output", type=Path, required=True)
    verify.add_argument("--expected-repository", required=True)
    verify.add_argument("--expected-workflow", required=True)
    verify.add_argument("--expected-run-id", type=int, required=True)
    verify.add_argument("--expected-run-attempt", type=int, required=True)
    verify.add_argument("--expected-head", required=True)
    verify.add_argument("--expected-branch", required=True)
    verify.add_argument("--expected-checkpoint", required=True)
    verify.add_argument("--source-static-result", required=True)
    args = parser.parse_args(argv)
    if args.command == "verify-active-coverage":
        try:
            from scripts import checkpoint_runner as runner

            verify_active_coverage_from_full(
                repo_root=args.root.resolve(),
                lanes_dir=args.lanes_dir.resolve(),
                output_path=args.output.resolve(),
                expected_repository=args.expected_repository,
                expected_workflow=args.expected_workflow,
                expected_run_id=args.expected_run_id,
                expected_run_attempt=args.expected_run_attempt,
                expected_head=args.expected_head,
                expected_branch=args.expected_branch,
                expected_checkpoint=args.expected_checkpoint,
                source_static_result=args.source_static_result,
                lookup=runner._github_ci_source_static_lookup,
            )
        except ValueError as error:
            print(f"ACTIVE_COVERAGE_FROM_FULL_FAILED: {error}", file=sys.stderr)
            return 1
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
