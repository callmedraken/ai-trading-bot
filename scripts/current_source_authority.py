"""Current source authority and source-bound publication range validation.

Authority evaluation reads repository source and immutable Git objects. The
publication-range helpers additionally verify live remote identity and exact
hosted push metadata; reporting and canonical certification remain callers.
"""

from __future__ import annotations

import ast
import re
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

from scripts import source_authority as ownership

_GIT_ID = re.compile(r"[0-9a-f]{40}\Z")


class PublicationRangeError(ValueError):
    """A publication range could not be bound to its exact source identity."""


@dataclass(frozen=True, slots=True)
class PublicationRange:
    """Immutable path range bound to one clean checked-out source tree."""

    base: str
    head: str
    tree: str
    branch: str
    source: str
    changed_paths: tuple[str, ...]

    def to_record(self) -> dict[str, Any]:
        record = asdict(self)
        record["changed_paths"] = list(self.changed_paths)
        return record


def _run(repo_root: Path, *args: str, check: bool = True) -> str:
    try:
        completed = subprocess.run(
            ("git", *args),
            cwd=repo_root,
            capture_output=True,
            check=False,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        raise PublicationRangeError("Git range evidence unavailable") from None
    if check and completed.returncode:
        raise PublicationRangeError("Git range evidence unavailable")
    try:
        return completed.stdout.decode("utf-8", errors="strict").strip()
    except UnicodeError:
        raise PublicationRangeError("Git range evidence is not UTF-8") from None


def _valid_commit(value: object, *, allow_zero: bool = False) -> bool:
    return (
        type(value) is str
        and _GIT_ID.fullmatch(value) is not None
        and (allow_zero or value != "0" * 40)
    )


def _range(
    repo_root: Path,
    *,
    base: str,
    expected_head: str,
    branch: str,
    source: str,
) -> PublicationRange:
    if (
        not _valid_commit(base)
        or not _valid_commit(expected_head)
        or base == expected_head
    ):
        raise PublicationRangeError("publication range identity is invalid or empty")
    head = _run(repo_root, "rev-parse", "--verify", "HEAD").lower()
    tree = _run(repo_root, "rev-parse", "--verify", "HEAD^{tree}").lower()
    porcelain = _run(repo_root, "status", "--porcelain=v1", "--untracked-files=all")
    if head != expected_head or porcelain:
        raise PublicationRangeError("publication range source is not exact and clean")
    if _run(repo_root, "cat-file", "-t", base) != "commit":
        raise PublicationRangeError("publication range base is not a commit")
    _run(repo_root, "merge-base", "--is-ancestor", base, head)
    try:
        completed = subprocess.run(
            ("git", "diff", "--name-only", "-z", "--no-renames", base, head, "--"),
            cwd=repo_root,
            capture_output=True,
            check=False,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        raise PublicationRangeError("publication range paths unavailable") from None
    if completed.returncode:
        raise PublicationRangeError("publication range paths unavailable")
    try:
        raw = completed.stdout.decode("utf-8", errors="strict")
    except UnicodeError:
        raise PublicationRangeError("publication range paths are not UTF-8") from None
    if not raw or not raw.endswith("\x00"):
        raise PublicationRangeError("publication range paths are empty or malformed")
    paths = tuple(raw[:-1].split("\x00"))
    if any(not path for path in paths) or len(paths) != len(set(paths)):
        raise PublicationRangeError("publication range paths are malformed")
    if (
        _run(repo_root, "rev-parse", "--verify", "HEAD").lower() != head
        or _run(repo_root, "rev-parse", "--verify", "HEAD^{tree}").lower() != tree
        or _run(repo_root, "status", "--porcelain=v1", "--untracked-files=all")
    ):
        raise PublicationRangeError("publication range source changed during check")
    return PublicationRange(
        base=base,
        head=head,
        tree=tree,
        branch=branch,
        source=source,
        changed_paths=paths,
    )


def local_feature_range(
    repo_root: Path,
    *,
    expected_branch: str,
    allowed_origins: frozenset[str] | set[str] | tuple[str, ...],
    develop_ref: str = "refs/heads/develop",
) -> PublicationRange:
    """Bind local FEATURE routing to the live remote feature tip and candidate."""
    branch = _run(repo_root, "branch", "--show-current")
    origin = _run(repo_root, "remote", "get-url", "origin")
    if branch != expected_branch or origin not in allowed_origins:
        raise PublicationRangeError("local feature branch or origin identity drift")
    ref = f"refs/heads/{branch}"
    raw = _run(repo_root, "ls-remote", "--refs", "origin", ref)
    lines = raw.splitlines()
    base_ref = ref
    source = "LOCAL_LIVE_FEATURE"
    if len(lines) == 1:
        fields = lines[0].split("\t")
        if len(fields) != 2 or fields[1] != ref or not _valid_commit(fields[0]):
            raise PublicationRangeError("live feature reference is malformed")
        base = fields[0]
    elif not lines:
        # Preserve the reviewed new-branch rule only for an exact direct child
        # of the live develop tip. The hosted event validator proves creation.
        raw_develop = _run(repo_root, "ls-remote", "--refs", "origin", develop_ref)
        develop_lines = raw_develop.splitlines()
        if len(develop_lines) != 1:
            raise PublicationRangeError("live feature base is unavailable")
        fields = develop_lines[0].split("\t")
        if len(fields) != 2 or fields[1] != develop_ref or not _valid_commit(fields[0]):
            raise PublicationRangeError("live develop reference is malformed")
        base = fields[0]
        base_ref = develop_ref
        source = "LOCAL_LIVE_DEVELOP_NEW_BRANCH"
        head = _run(repo_root, "rev-parse", "--verify", "HEAD").lower()
        parents = _run(repo_root, "rev-list", "--parents", "-n", "1", head).split()
        if parents != [head, base]:
            raise PublicationRangeError("new feature is not one exact develop child")
    else:
        raise PublicationRangeError("live feature reference is ambiguous")
    result = _range(
        repo_root,
        base=base,
        expected_head=_run(repo_root, "rev-parse", "--verify", "HEAD").lower(),
        branch=branch,
        source=source,
    )
    repeated = _run(repo_root, "ls-remote", "--refs", "origin", base_ref).splitlines()
    if (
        repeated != [f"{base}\t{base_ref}"]
        or _run(repo_root, "branch", "--show-current") != branch
        or _run(repo_root, "remote", "get-url", "origin") != origin
    ):
        raise PublicationRangeError("live feature reference changed during check")
    return result


def hosted_push_range(
    repo_root: Path,
    *,
    event: object,
    event_name: str,
    github_ref: str,
    github_ref_name: str,
    github_sha: str,
    allowed_origins: frozenset[str] | set[str] | tuple[str, ...],
) -> PublicationRange:
    """Bind a hosted push route to its exact GitHub before/after event."""
    if type(event) is not dict or event_name != "push":
        raise PublicationRangeError("exact push event is required")
    before = event.get("before")
    after = event.get("after")
    ref = event.get("ref")
    head_commit = event.get("head_commit")
    origin = _run(repo_root, "remote", "get-url", "origin")
    tree = _run(repo_root, "rev-parse", "--verify", "HEAD^{tree}").lower()
    if (
        not _valid_commit(before, allow_zero=True)
        or not _valid_commit(after)
        or event.get("forced") is not False
        or event.get("deleted") is not False
        or not isinstance(ref, str)
        or not ref.startswith("refs/heads/")
        or ref != github_ref
        or ref.removeprefix("refs/heads/") != github_ref_name
        or after != github_sha
        or origin not in allowed_origins
        or type(head_commit) is not dict
        or head_commit.get("id") != after
        or head_commit.get("tree_id") != tree
    ):
        raise PublicationRangeError("push event identity is invalid or mismatched")
    new_branch = before == "0" * 40
    if new_branch:
        if event.get("created") is not True:
            raise PublicationRangeError("new-branch push identity is invalid")
        develop_ref = "refs/heads/develop"
        raw_develop = _run(repo_root, "ls-remote", "--refs", "origin", develop_ref)
        lines = raw_develop.splitlines()
        if len(lines) != 1:
            raise PublicationRangeError("new-branch develop base is unavailable")
        fields = lines[0].split("\t")
        if len(fields) != 2 or fields[1] != develop_ref or not _valid_commit(fields[0]):
            raise PublicationRangeError("new-branch develop base is malformed")
        before = fields[0]
        parents = _run(repo_root, "rev-list", "--parents", "-n", "1", after).split()
        if parents != [after, before]:
            raise PublicationRangeError("new branch is not an exact develop child")
    elif event.get("created") is not False:
        raise PublicationRangeError("ordinary push creation flag is invalid")
    result = _range(
        repo_root,
        base=before,
        expected_head=after,
        branch=github_ref_name,
        source="GITHUB_PUSH",
    )
    if _run(repo_root, "remote", "get-url", "origin") != origin:
        raise PublicationRangeError("hosted origin changed during range check")
    if new_branch:
        develop_ref = "refs/heads/develop"
        current_develop = _run(
            repo_root, "ls-remote", "--refs", "origin", develop_ref
        ).splitlines()
        if current_develop != [f"{before}\t{develop_ref}"]:
            raise PublicationRangeError("new-branch develop base changed during check")
    return result


def range_from_record(repo_root: Path, value: object) -> PublicationRange:
    """Recompute and verify a previously recorded immutable range."""
    if type(value) is not dict:
        raise PublicationRangeError("publication range record is missing")
    base = value.get("base")
    head = value.get("head")
    tree = value.get("tree")
    branch = value.get("branch")
    source = value.get("source")
    paths = value.get("changed_paths")
    if (
        not _valid_commit(base)
        or not _valid_commit(head)
        or not _valid_commit(tree)
        or type(branch) is not str
        or not branch
        or type(source) is not str
        or source
        not in {
            "LOCAL_LIVE_FEATURE",
            "LOCAL_LIVE_DEVELOP_NEW_BRANCH",
            "GITHUB_PUSH",
        }
        or type(paths) is not list
        or not paths
        or any(type(path) is not str for path in paths)
    ):
        raise PublicationRangeError("publication range record is malformed")
    verified = _range(
        repo_root,
        base=base,
        expected_head=head,
        branch=branch,
        source=source,
    )
    if verified.tree != tree or list(verified.changed_paths) != paths:
        raise PublicationRangeError("publication range record does not match Git")
    return verified


def range_from_git_objects(repo_root: Path, value: object) -> PublicationRange:
    """Verify a recorded publication range after HEAD has advanced elsewhere."""
    if type(value) is not dict:
        raise PublicationRangeError("publication range record is missing")
    base = value.get("base")
    head = value.get("head")
    tree = value.get("tree")
    branch = value.get("branch")
    source = value.get("source")
    paths = value.get("changed_paths")
    if (
        not _valid_commit(base)
        or not _valid_commit(head)
        or not _valid_commit(tree)
        or base == head
        or type(branch) is not str
        or not branch
        or type(source) is not str
        or source
        not in {
            "LOCAL_LIVE_FEATURE",
            "LOCAL_LIVE_DEVELOP_NEW_BRANCH",
            "GITHUB_PUSH",
        }
        or type(paths) is not list
        or not paths
        or any(type(path) is not str or not path for path in paths)
        or len(paths) != len(set(paths))
    ):
        raise PublicationRangeError("publication range record is malformed")
    if (
        _run(repo_root, "cat-file", "-t", base) != "commit"
        or _run(repo_root, "cat-file", "-t", head) != "commit"
    ):
        raise PublicationRangeError("publication range commit is unavailable")
    actual_tree = _run(repo_root, "rev-parse", "--verify", f"{head}^{{tree}}").lower()
    if actual_tree != tree:
        raise PublicationRangeError("publication range tree does not match Git")
    _run(repo_root, "merge-base", "--is-ancestor", base, head)
    try:
        completed = subprocess.run(
            ("git", "diff", "--name-only", "-z", "--no-renames", base, head, "--"),
            cwd=repo_root,
            capture_output=True,
            check=False,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        raise PublicationRangeError("publication range paths unavailable") from None
    if completed.returncode:
        raise PublicationRangeError("publication range paths unavailable")
    try:
        raw = completed.stdout.decode("utf-8", errors="strict")
    except UnicodeError:
        raise PublicationRangeError("publication range paths are not UTF-8") from None
    if not raw or not raw.endswith("\x00"):
        raise PublicationRangeError("publication range paths are empty or malformed")
    actual_paths = raw[:-1].split("\x00")
    if actual_paths != paths:
        raise PublicationRangeError("publication range paths do not match Git")
    return PublicationRange(
        base=base,
        head=head,
        tree=tree,
        branch=branch,
        source=source,
        changed_paths=tuple(paths),
    )


class PublicationContext(StrEnum):
    FEATURE = "FEATURE"
    PROSPECTIVE_DEVELOP = "PROSPECTIVE_DEVELOP"


@dataclass(frozen=True)
class AuthorityResult:
    context: PublicationContext
    head: str
    tree: str
    checkpoints: tuple[str, ...]
    failures: tuple[str, ...]
    publication_range: object | None = None

    @property
    def passed(self) -> bool:
        return not self.failures


@dataclass
class SourceAuthorityEvaluationSession:
    """Share exact-source authority work across one adjacent context pair.

    This cache is deliberately caller-owned and short-lived. It is bound to one
    clean repository identity and discarded on any source or registry drift.
    """

    _candidate_root: Path | None = field(default=None, init=False, repr=False)
    _git_identity: tuple[str, str, str, str] | None = field(
        default=None, init=False, repr=False
    )
    _runtime_identity: tuple[object, ...] | None = field(
        default=None, init=False, repr=False
    )
    _current_failures: tuple[str, ...] | None = field(
        default=None, init=False, repr=False
    )
    _checkpoint_failures: dict[tuple[str, int], tuple[str, ...]] = field(
        default_factory=dict, init=False, repr=False
    )
    _ast_match_cache: dict[tuple[object, ...], bool] = field(
        default_factory=dict, init=False, repr=False
    )
    _invalid_reason: str | None = field(default=None, init=False, repr=False)

    def bind(
        self,
        candidate_source: Path,
        git_state: dict[str, object],
        runtime_identity: tuple[object, ...],
    ) -> str | None:
        root = candidate_source.resolve()
        identity = tuple(
            str(git_state[key]) for key in ("head", "tree", "branch", "porcelain")
        )
        if self._invalid_reason is not None:
            return self._invalid_reason
        if self._candidate_root is None:
            self._candidate_root = root
            self._git_identity = identity
            self._runtime_identity = runtime_identity
            return None
        if (
            root != self._candidate_root
            or identity != self._git_identity
            or runtime_identity != self._runtime_identity
        ):
            self.invalidate(
                "candidate source or authority inputs changed between evaluations"
            )
            return self._invalid_reason
        return None

    def invalidate(self, reason: str) -> None:
        self._current_failures = None
        self._checkpoint_failures.clear()
        self._ast_match_cache.clear()
        self._invalid_reason = reason


def develop_static_checkpoints(repo_root: Path) -> tuple[str, ...]:
    """Read exactly the full-batch source-static routing used by the workflow."""
    from scripts import checkpoint_runner as runner

    workflow = (repo_root / ".github/workflows/checkpoint-source-gates.yml").read_text(
        encoding="utf-8"
    )
    match = re.search(
        r"^  AI_TRADING_BOT_ACTIVE_CHECKPOINTS: >-\n((?: +arch[^\n]+\n)+)",
        workflow,
        re.MULTILINE,
    )
    if match is None:
        raise ValueError("develop source-static routing unavailable")
    names = tuple(re.findall(r"^ +(arch[^\s`]+)", match[1], re.MULTILINE))
    if (
        not names
        or len(names) != len(set(names))
        or any(name not in runner._checkpoint_specs() for name in names)
    ):
        raise ValueError("develop source-static routing is not registered and unique")
    return names


def historical_preflight_dispatch_failures(repo_root: Path) -> tuple[str, ...]:
    """Preserve the Architecture 146/134 preflight authority graph exactly.

    This static check never dispatches a preflight. Additive outer layers belong
    here rather than in predecessor authorities that own their own semantics.
    """
    from scripts import checkpoint_runner as runner

    failures = []
    outer = "_arch146_partial_state_preflight_checkpoint"
    current_outer = "_arch147_p6_preflight_checkpoint"
    if runner.preflight_checkpoint is not runner._arch147_p6_preflight_checkpoint:
        failures.append("current preflight outer dispatcher drift")
    tree = ast.parse(
        (repo_root / "scripts/checkpoint_runner.py").read_text(encoding="utf-8")
    )
    declarations = [node for node in tree.body if isinstance(node, ast.FunctionDef)]
    functions = {node.name: node for node in declarations}
    if len(functions) != len(declarations):
        return (*failures, "current preflight duplicate declarations")
    expected_outer = ast.parse(
        "def _arch146_partial_state_preflight_checkpoint("
        "spec: CheckpointSpec, *, repo_root: Path, evidence_root: Path"
        ") -> tuple[bool, Path | None]:"
        "\n    if spec.name != ARCH146_PARTIAL_STATE_NAME:"
        "\n        return _arch134_readonly_diagnostic_r3_preflight_checkpoint("
        "spec, repo_root=repo_root, evidence_root=evidence_root)"
        "\n    if spec != _checkpoint_specs()[ARCH146_PARTIAL_STATE_NAME] "
        "or _arch146_partial_state_authority_check(repo_root):"
        "\n        raise RuntimeError("
        "'Partial-state observer source/registration rejected')"
        "\n    return _PRE_READONLY_PREFLIGHT("
        "spec, repo_root=repo_root, evidence_root=evidence_root)"
    ).body[0]
    expected_current_outer = ast.parse(
        "def _arch147_p6_preflight_checkpoint("
        "spec: CheckpointSpec, *, repo_root: Path, evidence_root: Path"
        ") -> tuple[bool, Path | None]:"
        "\n    if spec.name != ARCH147_P6_NAME:"
        "\n        return _arch147_p5b_preflight_checkpoint("
        "spec, repo_root=repo_root, evidence_root=evidence_root)"
        "\n    from scripts.arch147_p6_tiny_live_source import run_preflight"
        "\n    return run_preflight("
        "spec, repo_root=repo_root, evidence_root=evidence_root)"
    ).body[0]
    if outer not in functions or ast.dump(functions[outer]) != ast.dump(expected_outer):
        failures.append("current preflight observer routing drift")
    if current_outer not in functions or ast.dump(functions[current_outer]) != ast.dump(
        expected_current_outer
    ):
        failures.append("current preflight outer dispatcher drift")
    for name, checkpoint, delegate in (
        (
            "_arch134_readonly_diagnostic_r3_preflight_checkpoint",
            "ARCH134_READONLY_DIAGNOSTIC_R3_NAME",
            "_arch134_readonly_diagnostic_r2_preflight_checkpoint",
        ),
        (
            "_arch134_readonly_diagnostic_r2_preflight_checkpoint",
            "ARCH134_READONLY_DIAGNOSTIC_R2_NAME",
            "_readonly_preflight_checkpoint",
        ),
    ):
        expected_guard = ast.parse(
            f"if spec.name != {checkpoint}:"
            f"\n    return {delegate}(spec, repo_root=repo_root, "
            "evidence_root=evidence_root)"
        ).body[0]
        function = functions.get(name)
        if (
            function is None
            or not function.body
            or ast.dump(function.body[0]) != ast.dump(expected_guard)
            or getattr(runner, name).__name__ != name
        ):
            failures.append("current preflight delegation drift: " + name)
    # Existing SECURITY_SEMANTIC maps remain the exact owners of whole R2/R3
    # wrappers, including evidence-root guards and absence of protected dispatch.
    for pins in (
        runner.ARCH134_READONLY_DIAGNOSTIC_R2_DISPATCH_PINS,
        runner.ARCH134_READONLY_DIAGNOSTIC_R3_DISPATCH_PINS,
    ):
        for name, pin in pins.items():
            if name not in functions or not ownership.ast_matches(
                repo_root, name, functions[name], pin
            ):
                failures.append("current preflight security dispatch drift: " + name)
    for name, pin in (
        (
            "_arch134_readonly_diagnostic_r1_preflight",
            runner.ARCH134_READONLY_DIAGNOSTIC_R1_DISPATCH_AST,
        ),
        (
            "_readonly_preflight_checkpoint",
            runner.ARCH134_READONLY_DIAGNOSTIC_R1_PREFLIGHT_AST,
        ),
    ):
        if name not in functions or not ownership.ast_matches(
            repo_root, name, functions[name], pin
        ):
            failures.append("current preflight security dispatch drift: " + name)
    specs = runner._checkpoint_specs()
    for name, preflight in (
        (runner.ARCH146_PARTIAL_STATE_NAME, runner._arch146_partial_state_preflight),
        (
            runner.ARCH134_READONLY_DIAGNOSTIC_R1_NAME,
            runner._arch134_readonly_diagnostic_r1_preflight,
        ),
        (
            runner.ARCH134_READONLY_DIAGNOSTIC_R2_NAME,
            runner._arch134_readonly_diagnostic_r2_preflight,
        ),
        (
            runner.ARCH134_READONLY_DIAGNOSTIC_R3_NAME,
            runner._arch134_readonly_diagnostic_r3_preflight,
        ),
    ):
        spec = specs.get(name)
        if spec is None or spec.preflight is not preflight or spec.execute is not None:
            failures.append("current preflight registration drift: " + name)
    predecessor = specs.get(runner.ARCH146_PRE_B2_NAME)
    if (
        predecessor is None
        or predecessor.preflight is not None
        or predecessor.execute is not None
    ):
        failures.append("current preflight source-only predecessor drift")
    return tuple(failures)


def current_preflight_dispatch_failures(repo_root: Path) -> tuple[str, ...]:
    """Own the current Architecture 147 route without host dispatch."""
    from scripts import checkpoint_runner as runner

    del repo_root
    specs = runner._checkpoint_specs()
    failures = []
    p6 = specs.get(runner.ARCH147_P6_NAME)
    if (
        p6 is None
        or p6.preflight is not runner._arch147_p6_preflight
        or p6.execute is not runner._arch147_p6_execute
    ):
        failures.append("Architecture 147 P6 live registration drift")
    if runner.CURRENT_ACTIVE_CI_CHECKPOINTS.count(runner.ARCH147_P6_NAME) != 1:
        failures.append("Architecture 147 P6 route membership drift")
    if runner.CURRENT_ACTIVE_CI_CHECKPOINTS[0] != runner.ARCH147_P6_NAME:
        failures.append("Architecture 147 P6 is not the current first checkpoint")
    for name in (
        runner.ARCH147_FILTERED_TREND_NAME,
        runner.ARCH147_P5A_NAME,
        runner.ARCH147_P4_NAME,
        runner.ARCH147_NAME,
    ):
        spec = specs.get(name)
        if spec is None:
            failures.append("Architecture 147 checkpoint registration missing: " + name)
        elif spec.preflight is not None or spec.execute is not None:
            failures.append("Architecture 147 must not dispatch host effects: " + name)
        if runner.CURRENT_ACTIVE_CI_CHECKPOINTS.count(name) != 1:
            failures.append("Architecture 147 current route membership drift: " + name)
    p5b = specs.get(runner.ARCH147_P5B_NAME)
    if (
        p5b is None
        or p5b.preflight is not runner._arch147_p5b_preflight
        or p5b.execute is not None
    ):
        failures.append("Architecture 147 P5B read-only preflight registration drift")
    if runner.CURRENT_ACTIVE_CI_CHECKPOINTS.count(runner.ARCH147_P5B_NAME) != 1:
        failures.append("Architecture 147 P5B route membership drift")
    if runner.CURRENT_ACTIVE_CI_CHECKPOINTS[1] != runner.ARCH147_P5B_NAME:
        failures.append("Architecture 147 P5B is not the current second checkpoint")
    if any(
        name in runner.CURRENT_ACTIVE_CI_CHECKPOINTS
        for name in (
            runner.ARCH146_PARTIAL_STATE_NAME,
            runner.ARCH146_PRE_B2_NAME,
            runner.ARCH146B1_NAME,
        )
    ):
        failures.append("retired Architecture 146 checkpoint remains current")
    return tuple(failures)


def current_authority_check(repo_root: Path) -> tuple[str, ...]:
    """Compose canonical current owners, independently of historical blobs."""
    from scripts import checkpoint_runner as runner
    from scripts import distributed_full
    from scripts import run_test_certification as certification

    failures = list(ownership.ownership_failures(repo_root))
    failures.extend(current_preflight_dispatch_failures(repo_root))
    failures.extend(runner._arch147_p6_authority_check(repo_root))
    failures.extend(runner._arch147_p5b_authority_check(repo_root))
    failures.extend(runner._arch147_filtered_trend_authority_check(repo_root))
    failures.extend(runner._arch147_p4_authority_check(repo_root))
    failures.extend(runner._arch147_p5a_authority_check(repo_root))
    failures.extend(certification.static_toolchain_contract_failures(repo_root))
    specs = runner._checkpoint_specs()
    if any(name != spec.name for name, spec in specs.items()):
        failures.append("current checkpoint registry identity drift")
    for name, spec in specs.items():
        if (
            type(spec.tests) is not tuple
            or not spec.tests
            or any(
                type(path) is not str or not (repo_root / path).is_file()
                for path in spec.tests
            )
        ):
            failures.append("current checkpoint test inventory drift: " + name)
        if (
            type(spec.ruff_paths) is not tuple
            or not spec.ruff_paths
            or any(
                type(path) is not str or not (repo_root / path).exists()
                for path in spec.ruff_paths
            )
        ):
            failures.append("current checkpoint static inventory drift: " + name)
    for name, profile in runner.CI_CERTIFICATION_PROFILES.items():
        if name not in specs or profile not in runner.CI_CERTIFICATION_PROFILE_VALUES:
            failures.append("current checkpoint certification mapping drift: " + name)
    workflow = (repo_root / ".github/workflows/checkpoint-source-gates.yml").read_text(
        encoding="utf-8"
    )
    if not runner._arch134_current_batch_workflow_is_reviewed(workflow):
        failures.append("current CI workflow topology drift")
    failures.extend(
        distributed_full.current_source_topology_failures(repo_root, workflow=workflow)
    )
    develop_static_checkpoints(repo_root)
    inventory = certification.discover_inventory(repo_root)
    profiles = {
        p: certification.select_inventory(inventory, p) for p in certification.PROFILES
    }
    certification.validate_classification(inventory, profiles)
    for profile, selected in profiles.items():
        lanes = certification.build_lanes(repo_root, selected, profile)
        if not lanes or any(not modules for modules in lanes.values()):
            failures.append("current certification lane topology drift: " + profile)
        certification.validate_partitions(selected, tuple(lanes.values()))
    # Diagnostic and rename-free security contracts remain current exact-source
    # checks in the checkpoint-specific authority graph, never host execution.
    failures.extend(runner._arch134_readonly_diagnostic_graph_check(repo_root))
    return tuple(failures)


def _runtime_authority_identity(repo_root: Path) -> tuple[object, ...]:
    """Describe mutable in-process authority bindings used by the shared pass."""
    from scripts import checkpoint_runner as runner
    from scripts import run_test_certification as certification

    specs = runner._checkpoint_specs()
    registry = tuple(
        (
            name,
            spec.tests,
            spec.ruff_paths,
            id(spec.authority_check),
            id(spec.preflight),
            id(spec.execute),
        )
        for name, spec in specs.items()
    )
    return (
        id(current_authority_check),
        id(ownership.ownership_failures),
        id(ownership.ast.parse),
        id(ownership.ast_matches),
        id(ownership.authority_ast_dump),
        id(ownership.authority_ast_nodes),
        id(ownership.parse_authority_source),
        id(ownership.historical_blob),
        id(runner._checkpoint_specs),
        id(local_feature_range),
        id(range_from_record),
        id(runner.preflight_checkpoint),
        id(runner._arch147_p6_authority_check),
        id(runner._arch147_p5b_authority_check),
        id(runner._arch147_filtered_trend_authority_check),
        id(runner._arch147_p4_authority_check),
        id(runner._arch147_p5a_authority_check),
        id(runner._arch134_readonly_diagnostic_graph_check),
        id(certification.static_toolchain_contract_failures),
        tuple(runner.CURRENT_ACTIVE_CI_CHECKPOINTS),
        tuple(sorted(runner.CI_CERTIFICATION_PROFILES.items())),
        tuple(certification.PROFILES),
        registry,
        str(repo_root.resolve()),
    )


def _evaluate_source_authority(
    candidate_source: Path,
    *,
    publication_context: PublicationContext,
    checkpoints: Sequence | None = None,
    changed_paths: Sequence[str] | None = None,
    publication_range_record: Mapping[str, object] | None = None,
    session: SourceAuthorityEvaluationSession | None = None,
) -> AuthorityResult:
    """Apply FEATURE or PROSPECTIVE_DEVELOP to the same static implementation.

    A context selects the source-owned authority set, never another evaluator.
    No environment impersonation, merge, checkout, ref update, profile execution,
    host preflight or protected dispatch occurs here.
    """
    from scripts import checkpoint_runner as runner

    context = PublicationContext(publication_context)
    before = runner._git_state(candidate_source)
    if before["porcelain"]:
        return AuthorityResult(
            context,
            str(before["head"]),
            str(before["tree"]),
            (),
            ("candidate source requires a clean committed tree",),
        )
    runtime_identity = (
        _runtime_authority_identity(candidate_source) if session is not None else ()
    )
    if session is not None:
        invalid_reason = session.bind(candidate_source, before, runtime_identity)
        if invalid_reason is not None:
            return AuthorityResult(
                context,
                str(before["head"]),
                str(before["tree"]),
                (),
                (invalid_reason,),
            )
    if session is not None and session._current_failures is not None:
        failures = list(session._current_failures)
    else:
        try:
            shared_failures = current_authority_check(candidate_source)
            failures = list(shared_failures)
        except (
            OSError,
            ValueError,
            KeyError,
            TypeError,
            SyntaxError,
            RuntimeError,
        ) as exc:
            shared_failures = ("current authority unavailable: " + type(exc).__name__,)
            failures = list(shared_failures)
        git_state_changed = runner._git_state(candidate_source) != before
        authority_inputs_changed = (
            session is not None
            and _runtime_authority_identity(candidate_source) != runtime_identity
        )
        if git_state_changed or authority_inputs_changed:
            if session is not None:
                session.invalidate(
                    "authority evaluation inputs changed during shared check"
                )
            diagnostic = (
                "authority evaluation changed candidate Git state"
                if git_state_changed
                else "authority evaluation changed candidate authority inputs"
            )
            return AuthorityResult(
                context,
                str(before["head"]),
                str(before["tree"]),
                (),
                (diagnostic,),
            )
        if session is not None:
            session._current_failures = tuple(shared_failures)
    specs = runner._checkpoint_specs()
    route_evidence = None
    route_record_supplied = publication_range_record is not None
    if checkpoints is None:
        if context is PublicationContext.FEATURE:
            route_paths = changed_paths
            route_unavailable = False
            if before["branch"] == runner.ARCH152_PM2D_B1_BRANCH:
                try:
                    route_evidence = (
                        range_from_record(candidate_source, publication_range_record)
                        if publication_range_record is not None
                        else local_feature_range(
                            candidate_source,
                            expected_branch=runner.ARCH152_PM2D_B1_BRANCH,
                            allowed_origins=runner.SOURCE_ORIGIN_URLS,
                        )
                    )
                    if (
                        route_evidence.head != before["head"]
                        or route_evidence.tree != before["tree"]
                        or route_evidence.branch != runner.ARCH152_PM2D_B1_BRANCH
                        or (
                            changed_paths is not None
                            and tuple(changed_paths) != route_evidence.changed_paths
                        )
                    ):
                        raise PublicationRangeError(
                            "publication range source or path identity drift"
                        )
                    route_paths = route_evidence.changed_paths
                except (OSError, RuntimeError, ValueError):
                    failures.append(
                        "shared Portfolio Manager checkpoint path diff unavailable"
                    )
                    route_unavailable = True
            if route_unavailable:
                names = ()
            else:
                checkpoint = runner.resolve_ci_checkpoint(
                    specs,
                    str(before["branch"]),
                    "push",
                    changed_paths=route_paths,
                    publication_range=route_evidence,
                    repo_root=candidate_source,
                )
                if checkpoint == runner.ARCH152_PM_PAR2_NAME:
                    # PAR2 is a completion boundary over the two accepted
                    # predecessor authorities plus its six-workstream source.
                    # FEATURE must certify the full union, never only the
                    # latest composite callback.
                    names = (
                        runner.ARCH152_PM1_NAME,
                        runner.ARCH152_PM2D_B1_NAME,
                        runner.ARCH152_PM_PAR2_NAME,
                    )
                else:
                    names = (
                        (checkpoint,)
                        if checkpoint is not None
                        else develop_static_checkpoints(candidate_source)
                    )
        else:
            names = develop_static_checkpoints(candidate_source)
        checks = tuple(specs[name] for name in names)
    else:
        checks = tuple(checkpoints)
        names = tuple(spec.name for spec in checks)
    if context is PublicationContext.FEATURE and names == (
        runner.ARCH152_PM_PAR2_NAME,
    ):
        names = (
            runner.ARCH152_PM1_NAME,
            runner.ARCH152_PM2D_B1_NAME,
            runner.ARCH152_PM_PAR2_NAME,
        )
        checks = tuple(specs[name] for name in names)
    if (
        context is PublicationContext.PROSPECTIVE_DEVELOP
        and before["branch"] == "develop"
        and names != develop_static_checkpoints(candidate_source)
    ):
        failures.append("develop CI authority set differs from prospective routing")
    if not names or len(names) != len(set(names)):
        failures.append("authority set must be nonempty and unique")
    for spec in checks:
        cache_key = (spec.name, id(spec.authority_check))
        if session is not None and cache_key in session._checkpoint_failures:
            failures.extend(
                spec.name + ": " + failure
                for failure in session._checkpoint_failures[cache_key]
            )
            continue
        try:
            checkpoint_failures = tuple(spec.authority_check(candidate_source))
        except (
            OSError,
            ValueError,
            KeyError,
            TypeError,
            SyntaxError,
            RuntimeError,
        ) as exc:
            checkpoint_failures = ("authority unavailable: " + type(exc).__name__,)
        if session is not None:
            session._checkpoint_failures[cache_key] = checkpoint_failures
        failures.extend(spec.name + ": " + failure for failure in checkpoint_failures)
    if runner._git_state(candidate_source) != before:
        failures.append("authority evaluation changed candidate Git state")
        if session is not None:
            session.invalidate("authority evaluation changed candidate Git state")
    elif (
        session is not None
        and _runtime_authority_identity(candidate_source) != runtime_identity
    ):
        failures.append("authority evaluation changed candidate authority inputs")
        session.invalidate("authority evaluation changed candidate authority inputs")
    if route_evidence is not None:
        try:
            route_after = (
                range_from_record(candidate_source, publication_range_record)
                if route_record_supplied
                else local_feature_range(
                    candidate_source,
                    expected_branch=runner.ARCH152_PM2D_B1_BRANCH,
                    allowed_origins=runner.SOURCE_ORIGIN_URLS,
                )
            )
        except (OSError, RuntimeError, ValueError):
            route_after = None
        if route_after != route_evidence:
            failures.append(
                "feature publication range changed during authority evaluation"
            )
            if session is not None:
                session.invalidate(
                    "feature publication range changed during authority evaluation"
                )
    return AuthorityResult(
        context,
        str(before["head"]),
        str(before["tree"]),
        names,
        tuple(failures),
        route_evidence,
    )


def evaluate_source_authority(
    candidate_source: Path,
    *,
    publication_context: PublicationContext,
    checkpoints: Sequence | None = None,
    changed_paths: Sequence[str] | None = None,
    publication_range_record: Mapping[str, object] | None = None,
    session: SourceAuthorityEvaluationSession | None = None,
) -> AuthorityResult:
    """Run one source check with invocation-scoped exact-input reuse."""
    ast_match_cache = session._ast_match_cache if session is not None else {}
    with ownership.authority_ast_match_cache(ast_match_cache):
        with ownership.historical_blob_batch():
            return _evaluate_source_authority(
                candidate_source,
                publication_context=publication_context,
                checkpoints=checkpoints,
                changed_paths=changed_paths,
                publication_range_record=publication_range_record,
                session=session,
            )
