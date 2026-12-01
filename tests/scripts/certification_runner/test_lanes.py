import copy
import hashlib
import json
import re
import subprocess
from collections import Counter
from decimal import Decimal, InvalidOperation, localcontext
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import run_test_certification as runner

from .helpers import (
    _fixture_profiles,
    _inventory,
)

_FULL_TIMING_CALIBRATION_RUNS = {
    46364709298: {
        "attempt": 1,
        "conclusion": "success",
        "head_sha": "49a4a2a585f1043abf252f35fba8f94cd5fe100e",
        "tree_sha": "311e39209fab873282e66f5736aa76d6d8923ca4",
        "inventory_sha256": (
            "c2691545c618fcd21086ae0ee801a7e609a92e95a619efd8554e513a1f930126"
        ),
        "artifacts": {
            "broad-1": (
                15352077029,
                "8400a7576f97a8c52f54d90f182bd702e36c0e41ecb8f3be30c3011af97806b5",
            ),
            "broad-2": (
                15352775067,
                "0e017e8128fe558bf7d639691acd04194b83526e1f9fc67d2cd047a31fc38414",
            ),
            "broad-3": (
                15352655277,
                "a38a5e9142bd5139b46bed08c63e51c1892e021407dd2c7f4f038d7b2caae87e",
            ),
            "broad-4": (
                15351777405,
                "cca26ab5a8960dad0dfa5bc0c897d3e77d355ff1ab17984890474c93703b5174",
            ),
            "broad-5": (
                15352211045,
                "0a10f17133ed19ee89db0e7aebc69aca249b3e2bcc6f80b83d6eea700bdcebb9",
            ),
            "broad-6": (
                15351304767,
                "5effe9e2a0dae86560fd23b4517c2231c00506b527f8e59ccd1b544b08b90e61",
            ),
            "broad-7": (
                15352121379,
                "6885f0160ef1ab5e70898da89c7685e7eb618f2108028fb7b7d6b97271662541",
            ),
        },
    },
    46397122477: {
        "attempt": 1,
        "conclusion": "failure",
        "head_sha": "18d9cc2c6adaa0a872a05105ea0ddf0cf89a1c45",
        "tree_sha": "5ffa1dbe24c289f3714cf05f55b4719e43494c3e",
        "inventory_sha256": (
            "a2e637d9895ccd9aa8673c51aad719cdbce3e81d9604dd6568edecbe4370fd1a"
        ),
        "artifacts": {
            "broad-1": (
                15368022216,
                "45b0e561c828fb2636551aaa497040b0411711c313d5ceccd2718072cd2e50b1",
            ),
            "broad-2": (
                15368092335,
                "384a806f32bf8a8994bd88517372b8d158fad444d993b7de14625f585cda8a9c",
            ),
            "broad-3": (
                15369051198,
                "ece97b76c4111f610901501046c8f4816c3bc74243b7bf4151ebad86ebdc76ca",
            ),
            "broad-4": (
                15369450488,
                "fa4270a565c48aa467e2579d0f612519c6dc6f1de058129de9fc2556c3ec5394",
            ),
            "broad-5": (
                15368291806,
                "617b0585b6d003ae52b43f71899f3ee816f86f7d95caa2a3b7f4484ddc786051",
            ),
            "broad-6": (
                15368956400,
                "c3c874e275aab938931110a5d8c92f6b2a3df8222addbad1b62b5cf6c11c9390",
            ),
            "broad-7": (
                15369655679,
                "e48e4eba2a36eff8d1a8ebb74da19f9c81a0b96316f5e521b244a46b8f511eb0",
            ),
        },
    },
}
_FULL_TIMING_CALIBRATION_FIXTURE_SHA256 = (
    "c1712e6daabbe28fa05980e06ec7b43397bf0960d78c692867346078df3dfeb2"
)


def _full_timing_calibration_from_bytes(raw: bytes) -> dict:
    """Verify exact canonical bytes or their uniform CRLF checkout form."""
    if b"\r" in raw:
        crlf_count = raw.count(b"\r\n")
        if (
            not crlf_count
            or raw.count(b"\n") != crlf_count
            or b"\r" in raw.replace(b"\r\n", b"")
        ):
            raise ValueError("FULL timing calibration fixture line endings are invalid")
        canonical = raw.replace(b"\r\n", b"\n")
    else:
        canonical = raw
    try:
        evidence = json.loads(canonical.decode("utf-8", errors="strict"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("FULL timing calibration fixture malformed JSON") from exc
    if hashlib.sha256(canonical).hexdigest() != _FULL_TIMING_CALIBRATION_FIXTURE_SHA256:
        raise ValueError("FULL timing calibration fixture digest mismatch")
    return evidence


def _full_timing_calibration_fixture() -> dict:
    path = Path(__file__).with_name("fixtures") / (
        "full_timing_calibration_pm_par5_c1.json"
    )
    return _full_timing_calibration_from_bytes(path.read_bytes())


def _committed_full_timing_calibration_bytes() -> bytes:
    repo_root = Path(__file__).resolve().parents[3]
    fixture = (
        "tests/scripts/certification_runner/fixtures/"
        "full_timing_calibration_pm_par5_c1.json"
    )
    completed = subprocess.run(
        ("git", "show", f"HEAD:{fixture}"),
        cwd=repo_root,
        check=True,
        capture_output=True,
    )
    return completed.stdout


def _mock_fixture_checkout_bytes(
    monkeypatch: pytest.MonkeyPatch, line_ending: bytes
) -> None:
    fixture_path = (
        Path(__file__).with_name("fixtures") / "full_timing_calibration_pm_par5_c1.json"
    ).resolve()
    canonical = _committed_full_timing_calibration_bytes()
    checkout = canonical if line_ending == b"\n" else canonical.replace(b"\n", b"\r\n")
    read_bytes = Path.read_bytes

    def read_fixture_bytes(path: Path) -> bytes:
        if path.resolve() == fixture_path:
            return checkout
        return read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", read_fixture_bytes)


@pytest.mark.parametrize(
    ("autocrlf", "line_ending"), (("false", b"\n"), ("true", b"\r\n"))
)
def test_full_timing_calibration_fixture_git_checkout_endings(
    tmp_path: Path, autocrlf: str, line_ending: bytes
) -> None:
    source_bytes = _committed_full_timing_calibration_bytes()
    assert (
        hashlib.sha256(source_bytes).hexdigest()
        == _FULL_TIMING_CALIBRATION_FIXTURE_SHA256
    )
    assert b"\r" not in source_bytes
    repo = tmp_path / f"fixture-autocrlf-{autocrlf}"
    repo.mkdir()

    def git(*arguments: str) -> str:
        completed = subprocess.run(
            ("git", *arguments),
            cwd=repo,
            check=True,
            capture_output=True,
            text=True,
        )
        return completed.stdout.strip()

    git("init", "--quiet")
    git("config", "--local", "user.name", "Fixture Portability Test")
    git("config", "--local", "user.email", "fixture@example.invalid")
    git("config", "--local", "core.autocrlf", autocrlf)
    git("config", "--local", "core.safecrlf", "false")
    fixture_rel = "tests/scripts/certification_runner/fixtures/calibration.json"
    fixture = repo / fixture_rel
    fixture.parent.mkdir(parents=True)
    fixture.write_bytes(source_bytes)
    git("add", "--", fixture_rel)
    git("commit", "--quiet", "-m", "fixture")
    fixture.unlink()
    git("checkout", "--", fixture_rel)

    checked_out = fixture.read_bytes()
    assert git("config", "--local", "--get", "core.autocrlf") == autocrlf
    assert checked_out.count(line_ending) == source_bytes.count(b"\n")
    assert _full_timing_calibration_from_bytes(checked_out) == json.loads(source_bytes)


@pytest.mark.parametrize(
    ("corruption", "message"),
    (
        ("mixed", "line endings"),
        ("bare_cr", "line endings"),
        ("content", "digest mismatch"),
        ("whitespace", "digest mismatch"),
        ("bom", "malformed JSON"),
        ("malformed", "malformed JSON"),
    ),
)
def test_full_timing_calibration_fixture_rejects_corruption(
    corruption: str, message: str
) -> None:
    canonical = _committed_full_timing_calibration_bytes()
    crlf = canonical.replace(b"\n", b"\r\n")
    if corruption == "mixed":
        raw = crlf.replace(b"\r\n", b"\n", 1)
    elif corruption == "bare_cr":
        raw = canonical.replace(b"\n", b"\r", 1)
    elif corruption == "content":
        raw = canonical.replace(b'"schema_version": 1', b'"schema_version": 2', 1)
    elif corruption == "whitespace":
        raw = canonical + b" "
    elif corruption == "bom":
        raw = b"\xef\xbb\xbf" + canonical
    else:
        raw = canonical.rstrip(b"\n")[:-1]

    with pytest.raises(ValueError, match=message):
        _full_timing_calibration_from_bytes(raw)


def _calibration_weight_ms(seconds: Decimal) -> int:
    numerator, denominator = seconds.as_integer_ratio()
    return max(1, (numerator * 1000 + denominator - 1) // denominator)


def _sum_exact_decimals(values) -> Decimal:
    items = tuple(values)
    if not items:
        return Decimal(0)
    common_exponent = min(value.as_tuple().exponent for value in items)
    total = 0
    for value in items:
        sign, digits, exponent = value.as_tuple()
        coefficient = int("".join(str(digit) for digit in digits) or "0")
        if sign:
            coefficient = -coefficient
        total += coefficient * 10 ** (exponent - common_exponent)
    sign = int(total < 0)
    digits = tuple(int(digit) for digit in str(abs(total)))
    return Decimal((sign, digits, common_exponent))


def _module_from_junit_classname(classname: str, modules: tuple[str, ...]) -> str:
    matches = tuple(
        module
        for module in modules
        if classname == module[:-3].replace("/", ".")
        or classname.startswith(module[:-3].replace("/", ".") + ".")
    )
    if len(matches) != 1:
        raise ValueError(f"Ambiguous or missing JUnit module mapping: {classname}")
    return matches[0]


def _derive_full_timing_model(evidence: dict) -> dict[str, int]:
    if evidence.get("schema_version") != 1:
        raise ValueError("Unsupported timing evidence schema")
    runs = evidence.get("runs")
    if not isinstance(runs, list):
        raise ValueError("Missing timing evidence runs")
    run_ids = [run.get("run_id") for run in runs if isinstance(run, dict)]
    if len(run_ids) != len(runs) or len(run_ids) != len(set(run_ids)):
        raise ValueError("Duplicate or malformed timing evidence run")
    if set(run_ids) != set(_FULL_TIMING_CALIBRATION_RUNS):
        raise ValueError("Missing or unexpected timing evidence run")

    observations: dict[int, dict[str, Decimal]] = {}
    for run in runs:
        run_id = run["run_id"]
        expected = _FULL_TIMING_CALIBRATION_RUNS[run_id]
        for field, value in expected.items():
            if field == "artifacts":
                continue
            if run.get(field) != value:
                raise ValueError(f"Timing evidence identity mismatch: {run_id} {field}")
        if (
            run.get("repository") != "callmedraken/ai-trading-bot"
            or run.get("branch") != "feature/robinhood-portfolio-manager-current"
        ):
            raise ValueError(f"Timing evidence source mismatch: {run_id}")

        expected_lanes = set(expected["artifacts"])
        lane_results = run.get("lane_results")
        if not isinstance(lane_results, list):
            raise ValueError(f"Missing lane artifact evidence: {run_id}")
        result_by_lane = {}
        seen_artifacts = set()
        for result in lane_results:
            lane = result.get("lane") if isinstance(result, dict) else None
            artifact_id = (
                result.get("artifact_id") if isinstance(result, dict) else None
            )
            if lane in result_by_lane or artifact_id in seen_artifacts:
                raise ValueError(f"Duplicate or ambiguous lane artifact: {run_id}")
            result_by_lane[lane] = result
            seen_artifacts.add(artifact_id)
        if set(result_by_lane) != expected_lanes:
            raise ValueError(f"Missing or unexpected lane artifact: {run_id}")
        for lane, result in result_by_lane.items():
            artifact_id, archive_sha256 = expected["artifacts"][lane]
            if (
                result.get("artifact_id") != artifact_id
                or result.get("artifact_name") != f"canonical-certification-full-{lane}"
                or result.get("archive_sha256") != archive_sha256
            ):
                raise ValueError(f"Lane artifact identity mismatch: {run_id} {lane}")
            for digest_field in (
                "junit_sha256",
                "results_sha256",
                "inventory_json_sha256",
            ):
                digest = result.get(digest_field)
                if not isinstance(digest, str) or not re.fullmatch(
                    r"[0-9a-f]{64}", digest
                ):
                    raise ValueError(f"Malformed {digest_field}: {run_id} {lane}")
            wall = result.get("wall_seconds")
            if (
                isinstance(wall, bool)
                or not isinstance(wall, (int, float))
                or wall <= 0
            ):
                raise ValueError(f"Malformed lane wall time: {run_id} {lane}")
            if (
                result.get("exit_code") != 0
                or result.get("failed") != 0
                or result.get("errors") != 0
            ):
                raise ValueError(f"Nonfunctional timing evidence: {run_id} {lane}")
            expected_hygiene = wall < runner.FULL_LANE_MAX_MS / 1000
            if result.get("hygiene_passed") is not expected_hygiene or result.get(
                "runner_status"
            ) != ("passed" if expected_hygiene else "failed"):
                raise ValueError(f"Lane result identity mismatch: {run_id} {lane}")

        selected = run.get("selected_modules")
        lane_modules = run.get("lane_modules")
        if (
            not isinstance(selected, list)
            or selected != sorted(set(selected))
            or not isinstance(lane_modules, dict)
            or set(lane_modules) != expected_lanes
        ):
            raise ValueError(f"Malformed FULL inventory evidence: {run_id}")
        assigned = []
        for lane, modules in lane_modules.items():
            if not isinstance(modules, list) or modules != sorted(set(modules)):
                raise ValueError(f"Malformed lane module inventory: {run_id} {lane}")
            assigned.extend(modules)
        if len(assigned) != len(set(assigned)) or set(assigned) != set(selected):
            raise ValueError(f"Incomplete or overlapping FULL lane evidence: {run_id}")

        pairs = run.get("module_durations_seconds")
        if not isinstance(pairs, list):
            raise ValueError(f"Missing module timing evidence: {run_id}")
        durations = {}
        for pair in pairs:
            if not isinstance(pair, list) or len(pair) != 2:
                raise ValueError(f"Malformed module timing entry: {run_id}")
            module, raw_seconds = pair
            if not isinstance(module, str) or not re.fullmatch(
                r"tests/(?:[a-z0-9_]+/)*test_[a-z0-9_]+\.py", module
            ):
                raise ValueError(f"Malformed module identity: {run_id}")
            if module in durations:
                raise ValueError(f"Duplicate module timing evidence: {run_id} {module}")
            if not isinstance(raw_seconds, str):
                raise ValueError(f"Malformed module duration: {run_id} {module}")
            try:
                seconds = Decimal(raw_seconds)
            except InvalidOperation as exc:
                raise ValueError(
                    f"Malformed module duration: {run_id} {module}"
                ) from exc
            if (
                not seconds.is_finite()
                or seconds < 0
                or format(seconds, "f") != raw_seconds
            ):
                raise ValueError(f"Malformed module duration: {run_id} {module}")
            durations[module] = seconds
        if set(durations) != set(selected):
            raise ValueError(f"Incomplete module timing evidence: {run_id}")
        raw_total = run.get("total_testcase_seconds")
        if not isinstance(raw_total, str):
            raise ValueError(f"Malformed module timing total: {run_id}")
        try:
            total = Decimal(raw_total)
        except InvalidOperation as exc:
            raise ValueError(f"Malformed module timing total: {run_id}") from exc
        if (
            not total.is_finite()
            or format(total, "f") != raw_total
            or _sum_exact_decimals(durations.values()) != total
        ):
            raise ValueError(f"Module timing total mismatch: {run_id}")
        if sum(
            result.get("cases", -1) for result in result_by_lane.values()
        ) != run.get("testcase_count"):
            raise ValueError(f"JUnit case accounting mismatch: {run_id}")
        observations[run_id] = durations

    modules = set().union(*(set(values) for values in observations.values()))
    calibrated = {
        module: _calibration_weight_ms(
            max(values[module] for values in observations.values() if module in values)
        )
        for module in sorted(modules)
    }
    recorded = evidence.get("calibrated_module_timings_ms")
    if recorded != [[module, value] for module, value in calibrated.items()]:
        raise ValueError("Calibrated timing evidence does not match its observations")
    digest = hashlib.sha256(
        json.dumps(calibrated, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    if evidence.get("calibrated_timing_map_sha256") != digest:
        raise ValueError("Calibrated timing map digest mismatch")
    return calibrated


def test_inventory_partition_is_complete_disjoint_and_deterministic(
    tmp_path: Path,
) -> None:
    modules = _inventory(tmp_path)
    inventory = runner.discover_inventory(tmp_path)
    assert inventory == tuple(sorted(modules))
    broad, serial = runner.separate_serial(inventory, ("tests/safety/test_serial.py",))
    lanes = runner.balance_broad(tmp_path, broad)
    assert lanes == runner.balance_broad(tmp_path, broad)
    runner.validate_partitions(inventory, (*lanes, serial))
    assert set(lanes[0]).isdisjoint(lanes[1])
    assert set(lanes[0] + lanes[1] + serial) == set(modules)


def test_missing_serial_and_duplicate_or_overlap_fail(tmp_path: Path) -> None:
    inventory = runner.discover_inventory(tmp_path)
    with pytest.raises(runner.CertificationError, match="Missing serial"):
        runner.separate_serial(inventory, ("tests/missing/test_serial.py",))
    with pytest.raises(runner.CertificationError, match="Duplicate"):
        runner.validate_partitions(("a", "b"), (("a",), ("a", "b")))
    with pytest.raises(runner.CertificationError, match="Incomplete"):
        runner.validate_partitions(("a", "b"), (("a",), ()))


def _ordered_lane_hash(modules: tuple[str, ...]) -> str:
    return hashlib.sha256(
        ("".join(f"{module}\n" for module in modules)).encode()
    ).hexdigest()


def test_robinhood_timing_model_is_exact_and_repeatable() -> None:
    root = Path(runner.__file__).resolve().parents[1]
    selected = runner.select_inventory(runner.discover_inventory(root), "robinhood")
    assert "tests/review_paper/test_successor_publication_recovery.py" in selected
    current = selected
    # Exercise immutable timing evidence independently of future discovery.
    selected = tuple(module for module, _ in runner.ROBINHOOD_MODULE_TIMINGS_MS)
    assert set(selected) <= set(current)
    weights = runner.robinhood_module_weights(selected)
    # This is the frozen timing-evidence sample cardinality, not discovery size.
    assert len(selected) == len(runner.ROBINHOOD_MODULE_TIMINGS_MS) == 109
    assert set(weights) == set(selected)
    assert runner.ROBINHOOD_FALLBACK_MS == 1000
    assert (
        hashlib.sha256(
            json.dumps(weights, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        == "0c0c79f710ab8b3a9ffc08de4720c026f257e2ffefc8dc6989c3a70fba2d2898"
    )
    lanes = runner.balance_robinhood(tuple(reversed(selected)))
    assert tuple(map(len, lanes)) == (27, 30, 26, 26)
    assert tuple(sum(weights[module] for module in lane) for lane in lanes) == (
        214237,
        214237,
        214240,
        214236,
    )
    assert tuple(_ordered_lane_hash(lane) for lane in lanes) == (
        "cc0a6556faf54386fe4e8c0a192ac0ad6543da814d5926e86f7c8bc867470a51",
        "904166863dfa5354fad29773877c70eb991ba240b3f117ccb163766f8fc71198",
        "a5620743bd21fbb59d16f0994290e2908bfeeba71bfc3a15bed0fb2cadb42aa3",
        "e51754fe142e84fac06f2a27184aa948f1a2de73f5868f6fef45f3d174a62b45",
    )
    assert "tests/domain/test_positions.py" in lanes[0]
    assert "tests/review_paper/test_d1_session_execution.py" in lanes[0]
    assert runner.build_lanes(root, selected, "robinhood") == {
        f"robinhood-{index}": lane for index, lane in enumerate(lanes, start=1)
    }
    runner.validate_partitions(selected, lanes)

    direct = (
        "tests/review_paper/test_arch134_f1r1_d1s4_rename_free_direct_installation.py"
    )
    assert direct in current
    assert (
        runner.robinhood_module_weights(current)[direct] == runner.ROBINHOOD_FALLBACK_MS
    )
    recovery = (
        "tests/review_paper/test_arch134_f1r1_d1s4_r1_shared_namespace_acl_recovery.py"
    )
    assert recovery in current
    assert (
        runner.robinhood_module_weights(current)[recovery]
        == runner.ROBINHOOD_FALLBACK_MS
    )
    current_lanes = runner.build_lanes(root, current, "robinhood")
    runner.validate_partitions(current, tuple(current_lanes.values()))
    assert (
        runner.robinhood_module_weights(current)[
            "tests/review_paper/test_successor_publication_recovery.py"
        ]
        == runner.ROBINHOOD_FALLBACK_MS
    )


def test_robinhood_r3k_normalizes_only_raw_zero_to_positive_minimum() -> None:
    raw = dict(runner.ROBINHOOD_MODULE_TIMINGS_MS)
    raw["tests/domain/test_positions.py"] = 0
    assert sum(raw.values()) == 856949
    assert [module for module, value in raw.items() if value == 0] == [
        "tests/domain/test_positions.py"
    ]
    normalized = {module: max(1, value) for module, value in raw.items()}
    assert normalized == dict(runner.ROBINHOOD_MODULE_TIMINGS_MS)
    assert sum(normalized.values()) == 856950
    assert all(value > 0 for value in normalized.values())


def test_robinhood_reversed_inventory_and_fixture_byte_size_cannot_change_lanes(
    tmp_path: Path,
) -> None:
    root = Path(runner.__file__).resolve().parents[1]
    selected = runner.select_inventory(runner.discover_inventory(root), "robinhood")
    fixture = (
        tmp_path
        / "tests/review_paper/test_arch134_f1r1_d1s3_successor_installation_operator.py"
    )
    fixture.parent.mkdir(parents=True, exist_ok=True)
    fixture.write_bytes(b"x")
    before = runner.build_lanes(tmp_path, selected, "robinhood")
    fixture.write_bytes(b"changed fixture bytes " * 10000)
    after = runner.build_lanes(tmp_path, tuple(reversed(selected)), "robinhood")
    assert before == after


def test_robinhood_future_module_uses_fallback_and_remains_covered() -> None:
    root = Path(runner.__file__).resolve().parents[1]
    current = runner.select_inventory(runner.discover_inventory(root), "robinhood")
    future = "tests/review_paper/test_future_supported.py"
    selected = tuple(sorted((*current, future)))
    weights = runner.robinhood_module_weights(selected)
    assert weights[future] == 1000
    lanes = runner.balance_robinhood(selected)
    runner.validate_partitions(selected, lanes)
    assert sum(future in lane for lane in lanes) == 1


@pytest.mark.parametrize("value", [True, False, -1, 1.0, "1", None, [], {}])
def test_robinhood_invalid_timing_values_fail_closed(monkeypatch, value) -> None:
    module = "tests/domain/test_market.py"
    monkeypatch.setattr(runner, "ROBINHOOD_MODULE_TIMINGS_MS", ((module, value),))
    with pytest.raises(runner.CertificationError, match="positive integers"):
        runner.balance_robinhood((module,))


def test_robinhood_zero_timing_value_fails_closed(monkeypatch) -> None:
    monkeypatch.setattr(
        runner,
        "ROBINHOOD_MODULE_TIMINGS_MS",
        (("tests/domain/test_market.py", 0),),
    )
    with pytest.raises(runner.CertificationError, match="positive integers"):
        runner.balance_robinhood(("tests/domain/test_market.py",))


@pytest.mark.parametrize(
    "table",
    [
        None,
        {},
        (("tests/domain/test_market.py",),),
        ((None, 1),),
        (("tests\\domain\\test_market.py", 1),),
        (("tests/domain/./test_market.py", 1),),
        (("tests//domain/test_market.py", 1),),
        (("tests/domain/../domain/test_market.py", 1),),
        (("Tests/domain/test_market.py", 1),),
        (("/tests/domain/test_market.py", 1),),
        (("tests/domain/test_market.py", 1), ("tests/domain/test_market.py", 2)),
        (("tests/domain/test_market.py", 1), ("tests/domain/./test_market.py", 2)),
    ],
)
def test_robinhood_malformed_duplicate_timing_tables_fail_closed(monkeypatch, table):
    monkeypatch.setattr(runner, "ROBINHOOD_MODULE_TIMINGS_MS", table)
    with pytest.raises(runner.CertificationError):
        runner.robinhood_module_weights(("tests/domain/test_market.py",))


def test_robinhood_stale_timing_module_fails_before_children(monkeypatch) -> None:
    monkeypatch.setattr(
        runner,
        "ROBINHOOD_MODULE_TIMINGS_MS",
        (("tests/domain/test_removed.py", 1),),
    )
    with pytest.raises(
        runner.CertificationError, match="Stale ROBINHOOD timing module"
    ):
        runner.build_lanes(Path("."), ("tests/domain/test_market.py",), "robinhood")


def test_lane_pins_reject_invalid_lane_number() -> None:
    with pytest.raises(runner.CertificationError, match="lane 0 or 1"):
        runner.apply_lane_pins((("a.py",), ("b.py",)), {"a.py": 2})


@pytest.mark.parametrize(
    "lanes", [{}, {"empty": ()}, {"valid": ("test.py",), "empty": ()}]
)
def test_empty_lane_never_launches_pytest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lanes: dict[str, tuple[str, ...]]
) -> None:
    monkeypatch.setattr(
        runner.subprocess, "Popen", lambda *a, **k: pytest.fail("pytest launched")
    )
    with pytest.raises(runner.CertificationError, match="contain test modules"):
        runner.run_children(SimpleNamespace(), lanes, tmp_path)


@pytest.mark.parametrize("line_ending", (b"\n", b"\r\n"), ids=("lf", "crlf"))
def test_full_seven_lane_current_model_is_valid_and_repeatable(
    monkeypatch: pytest.MonkeyPatch, line_ending: bytes
) -> None:
    _mock_fixture_checkout_bytes(monkeypatch, line_ending)
    root = Path(runner.__file__).resolve().parents[1]
    inventory = runner.select_inventory(runner.discover_inventory(root), "full")
    evidence = _full_timing_calibration_fixture()
    calibrated = _derive_full_timing_model(evidence)
    table = runner.FULL_MODULE_TIMINGS_MS
    historical = runner.FULL_C4_MODULE_TIMINGS_MS
    assert tuple(calibrated.items()) == table
    assert tuple(module for module, _ in table) == tuple(
        sorted(module for module, _ in table)
    )
    assert len(historical) == len(dict(historical)) == 209
    assert sum(dict(historical).values()) == 1749660
    assert (
        hashlib.sha256(
            json.dumps(dict(historical), sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        == "a3b23aab842af7bb042c848b58d8aa0f17704d40937b89d85a3e11c524935710"
    )
    paths = tuple(module for module, _ in table)
    assert len(paths) == len(set(paths))
    assert len(inventory) == len(set(inventory))
    assert set(paths) <= set(inventory)
    assert all(type(ms) is int and ms > 0 for _, ms in table)
    weights = runner.full_module_weights(inventory)
    assert weights == {
        **dict(table),
        **{module: runner.FULL_FALLBACK_MS for module in set(inventory) - set(paths)},
    }
    assert runner.FULL_FALLBACK_MS == 1000
    lanes = runner.build_lanes(root, inventory, "full")
    assert tuple(lanes) == tuple(f"broad-{index}" for index in range(1, 8))
    assert all(lanes.values()) and "serial" not in lanes
    repeated = runner.build_lanes(root, tuple(reversed(inventory)), "full")
    assert tuple(lanes.items()) == tuple(repeated.items())
    assert json.dumps(lanes).encode() == json.dumps(repeated).encode()
    runner.validate_partitions(inventory, tuple(lanes.values()))
    assert sum(len(lane) for lane in lanes.values()) == len(inventory)
    assert all(
        max(Counter(Path(module).name.casefold() for module in lane).values()) == 1
        for lane in lanes.values()
    )
    totals = tuple(sum(weights[module] for module in lane) for lane in lanes.values())
    assert max(totals) < 300000

    # The archived evidence contains the long modules the old fallback model
    # missed; the calibrated placement has lower modeled work without pins.
    assert calibrated["tests/experiments/test_filtered_trend_bundle.py"] == 106872
    assert calibrated["tests/runtime/checkpoint_runner/test_arch152_pm_par2.py"] == 9679
    assert calibrated["tests/experiments/test_arch150_g1_validation.py"] == 7706
    for module in (
        "tests/portfolio_manager/test_metadata_observation.py",
        "tests/portfolio_manager/test_sec_offline_timing.py",
    ):
        assert module in calibrated
    old_model = (
        *historical,
        ("tests/experiments/test_arch151_intraday_walkforward_evaluator.py", 155059),
    )
    monkeypatch.setattr(runner, "FULL_MODULE_TIMINGS_MS", old_model)
    old_lanes = runner.balance_full(inventory)
    old_weights = runner.full_module_weights(inventory)
    old_maximum = max(sum(old_weights[module] for module in lane) for lane in old_lanes)
    assert max(totals) < old_maximum


@pytest.mark.parametrize("line_ending", (b"\n", b"\r\n"), ids=("lf", "crlf"))
def test_full_timing_calibration_rejects_ambiguous_or_incomplete_evidence(
    monkeypatch: pytest.MonkeyPatch, line_ending: bytes
) -> None:
    _mock_fixture_checkout_bytes(monkeypatch, line_ending)
    evidence = _full_timing_calibration_fixture()

    duplicate_run = copy.deepcopy(evidence)
    duplicate_run["runs"].append(copy.deepcopy(duplicate_run["runs"][0]))
    with pytest.raises(ValueError, match="Duplicate"):
        _derive_full_timing_model(duplicate_run)

    wrong_source_tree = copy.deepcopy(evidence)
    wrong_source_tree["runs"][0]["tree_sha"] = "0" * 40
    with pytest.raises(ValueError, match="identity mismatch"):
        _derive_full_timing_model(wrong_source_tree)

    duplicate_lane = copy.deepcopy(evidence)
    duplicate_lane["runs"][0]["lane_results"].append(
        copy.deepcopy(duplicate_lane["runs"][0]["lane_results"][0])
    )
    with pytest.raises(ValueError, match="Duplicate|ambiguous"):
        _derive_full_timing_model(duplicate_lane)

    missing_lane = copy.deepcopy(evidence)
    missing_lane["runs"][0]["lane_results"].pop()
    with pytest.raises(ValueError, match="Missing"):
        _derive_full_timing_model(missing_lane)

    duplicate_module = copy.deepcopy(evidence)
    duplicate_module["runs"][0]["module_durations_seconds"].append(
        copy.deepcopy(duplicate_module["runs"][0]["module_durations_seconds"][0])
    )
    with pytest.raises(ValueError, match="Duplicate module timing"):
        _derive_full_timing_model(duplicate_module)

    missing_module = copy.deepcopy(evidence)
    missing_module["runs"][0]["module_durations_seconds"].pop()
    with pytest.raises(ValueError, match="Incomplete module timing"):
        _derive_full_timing_model(missing_module)

    malformed_duration = copy.deepcopy(evidence)
    malformed_duration["runs"][0]["module_durations_seconds"][0][1] = "NaN"
    with pytest.raises(ValueError, match="Malformed module duration"):
        _derive_full_timing_model(malformed_duration)

    malformed_total = copy.deepcopy(evidence)
    malformed_total["runs"][0]["total_testcase_seconds"] = "not-a-duration"
    with pytest.raises(ValueError, match="Malformed module timing total"):
        _derive_full_timing_model(malformed_total)

    assert _calibration_weight_ms(Decimal("0")) == 1
    assert _calibration_weight_ms(Decimal("0.0001")) == 1
    assert _calibration_weight_ms(Decimal("0.0011")) == 2
    with localcontext() as context:
        context.prec = 2
        assert _sum_exact_decimals(
            (Decimal("0.123456"), Decimal("0.000001"))
        ) == Decimal("0.123457")
        assert _calibration_weight_ms(Decimal("0.123456")) == 124


def test_junit_module_mapping_rejects_ambiguous_or_missing_classnames() -> None:
    modules = ("tests/a/test_shared.py", "tests/z/test_shared.py")
    assert (
        _module_from_junit_classname("tests.a.test_shared.TestOne", modules)
        == "tests/a/test_shared.py"
    )
    with pytest.raises(ValueError, match="Ambiguous or missing"):
        _module_from_junit_classname("test_shared.TestOne", modules)
    with pytest.raises(ValueError, match="Ambiguous or missing"):
        _module_from_junit_classname(
            "tests.a.test_shared.TestOne", (modules[0], modules[0])
        )


def test_full_lane_pin_registry_requires_semantic_classification() -> None:
    assert set(runner.FULL_LANE_PINS) == set(runner.FULL_LANE_PIN_CLASSIFICATIONS)
    assert set(runner.FULL_LANE_PIN_CLASSIFICATIONS.values()) <= {"SEMANTIC_PIN"}
    assert runner.FULL_LANE_PINS == {}


def test_full_unique_future_module_is_admitted_without_topology_pin() -> None:
    root = Path(runner.__file__).resolve().parents[1]
    current = runner.discover_inventory(root)
    future = "tests/experiments/test_synthetic_future_unique.py"
    inventory = tuple(sorted((*current, future)))
    selected = runner.select_inventory(inventory, "full")
    assert future in selected
    assert future not in runner.FULL_LANE_PINS
    lanes = runner.build_lanes(root, selected, "full")
    repeated = runner.build_lanes(root, tuple(reversed(selected)), "full")
    assert lanes == repeated
    runner.validate_partitions(selected, tuple(lanes.values()))
    assert all(lanes.values())
    assert sum(future in lane for lane in lanes.values()) == 1


def test_full_duplicate_basenames_are_separated_deterministically(monkeypatch) -> None:
    monkeypatch.setattr(runner, "FULL_MODULE_TIMINGS_MS", ())
    pair = ("tests/a/test_shared.py", "tests/z/test_shared.py")
    inventory = tuple(
        sorted((*pair, *(f"tests/m{index}/test_module.py" for index in range(6))))
    )
    lanes = runner.balance_full(inventory)
    assert lanes == runner.balance_full(tuple(reversed(inventory)))
    assert lanes == runner.balance_full(inventory[::2] + inventory[1::2])
    assert all(not (set(pair) <= set(lane)) for lane in lanes)
    assert set(pair) <= {module for lane in lanes for module in lane}
    assert not set(pair) & set(runner.FULL_LANE_PINS)


def test_full_resolver_separates_multiple_basename_collisions(monkeypatch) -> None:
    monkeypatch.setattr(runner, "FULL_MODULE_TIMINGS_MS", ())
    collisions = (
        "tests/a/test_shared_alpha.py",
        "tests/y/test_shared_alpha.py",
        "tests/b/test_shared_beta.py",
        "tests/z/test_shared_beta.py",
    )
    inventory = tuple(
        sorted((*collisions, *(f"tests/m{index}/test_module.py" for index in range(5))))
    )
    lanes = runner.balance_full(inventory)
    for lane in lanes:
        basenames = [Path(module).name.casefold() for module in lane]
        assert len(basenames) == len(set(basenames))
    assert runner.balance_full(tuple(reversed(inventory))) == lanes
    runner.validate_partitions(inventory, lanes)


def test_full_impossible_basename_placement_fails_closed(monkeypatch) -> None:
    monkeypatch.setattr(runner, "FULL_MODULE_TIMINGS_MS", ())
    inventory = tuple(f"tests/future_{index}/test_unplaceable.py" for index in range(8))
    with pytest.raises(runner.CertificationError, match="FULL_LANE_DUPLICATE_BASENAME"):
        runner.balance_full(inventory)


def test_full_invalid_pin_target_fails_closed() -> None:
    lanes = tuple((f"tests/a/test_{index}.py",) for index in range(7))
    with pytest.raises(runner.CertificationError, match="Unknown FULL lane pin"):
        runner.apply_full_lane_pins(lanes, {"tests/not_current/test_missing.py": 0})


def test_c4_preserves_robinhood_legacy_and_exhaustive_placement(monkeypatch) -> None:
    import subprocess

    root = Path(runner.__file__).resolve().parents[1]
    parent = subprocess.run(
        [
            "git",
            "show",
            "100d1cd0f759a7df1d31632c2f237621731017bd:scripts/run_test_certification.py",
        ],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    ).stdout

    import sys
    from types import ModuleType

    frozen = ModuleType("frozen_c3_certification")
    frozen.__file__ = runner.__file__
    monkeypatch.setitem(sys.modules, frozen.__name__, frozen)
    namespace = frozen.__dict__
    exec(compile(parent, "frozen_c3_certification", "exec"), namespace)
    for profile in ("robinhood", "legacy", "exhaustive"):
        inventory = runner.select_inventory(runner.discover_inventory(root), profile)
        assert runner.build_lanes(root, inventory, profile) == namespace["build_lanes"](
            root, inventory, profile
        )
    assert (
        len(
            runner.build_lanes(
                root,
                runner.select_inventory(runner.discover_inventory(root), "robinhood"),
                "robinhood",
            )
        )
        == 4
    )


def test_r3l_full_timing_evidence_remains_historical_and_frozen() -> None:
    import ast
    import subprocess

    root = Path(runner.__file__).resolve().parents[1]
    source = subprocess.run(
        [
            "git",
            "show",
            "a6b6791db9237e4df6b0768ba1013d30052d00a7:scripts/run_test_certification.py",
        ],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    table = next(
        ast.literal_eval(node.value)
        for node in ast.parse(source).body
        if isinstance(node, ast.Assign)
        and any(
            isinstance(t, ast.Name) and t.id == "FULL_MODULE_TIMINGS_MS"
            for t in node.targets
        )
    )
    assert len(table) == 198 and sum(dict(table).values()) == 1231440
    assert (
        hashlib.sha256(
            json.dumps(dict(table), sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        == "65e9c1cc30d09d33db08f70c93be354ef5d3746ea45ef460467848f9f42998f9"
    )


def test_full_fixture_byte_size_cannot_change_seven_lane_placement(tmp_path) -> None:
    root = Path(runner.__file__).resolve().parents[1]
    selected = runner.select_inventory(runner.discover_inventory(root), "full")
    fixture = tmp_path / selected[0]
    fixture.parent.mkdir(parents=True)
    fixture.write_bytes(b"x")
    before = runner.build_lanes(tmp_path, selected, "full")
    fixture.write_bytes(b"changed fixture bytes " * 10000)
    assert before == runner.build_lanes(tmp_path, tuple(reversed(selected)), "full")


@pytest.mark.parametrize("value", [True, False, 0, -1, 1.0, "1", None])
def test_full_fallback_must_be_positive_integer(monkeypatch, value) -> None:
    monkeypatch.setattr(runner, "FULL_FALLBACK_MS", value)
    monkeypatch.setattr(runner, "FULL_MODULE_TIMINGS_MS", ())
    with pytest.raises(runner.CertificationError, match="fallback"):
        runner.full_module_weights(("tests/domain/test_future.py",))


def test_full_duplicate_inventory_is_rejected(monkeypatch) -> None:
    monkeypatch.setattr(runner, "FULL_MODULE_TIMINGS_MS", ())
    with pytest.raises(runner.CertificationError, match="Duplicate FULL"):
        runner.balance_full(("tests/domain/test_future.py",) * 2)


def test_synthetic_fixture_contains_timing_membership_and_future_fallback() -> None:
    fixture = _fixture_profiles()["full"]
    historical = dict(runner.FULL_MODULE_TIMINGS_MS)
    assert set(historical) <= set(fixture)
    weights = runner.full_module_weights(fixture)
    assert {module: weights[module] for module in historical} == historical
    assert all(
        weights[module] == runner.FULL_FALLBACK_MS
        for module in set(fixture) - set(historical)
    )


def test_full_path_and_lane_ties_and_future_supported_fallback(monkeypatch) -> None:
    original = runner.FULL_MODULE_TIMINGS_MS
    modules = tuple(f"tests/domain/test_{letter}.py" for letter in "abcdefgh")
    monkeypatch.setattr(runner, "FULL_MODULE_TIMINGS_MS", ((modules[1], 1000),))
    assert runner.full_module_weights(modules) == dict.fromkeys(modules, 1000)
    expected = (
        (modules[0], modules[7]),
        (modules[1],),
        (modules[2],),
        (modules[3],),
        (modules[4],),
        (modules[5],),
        (modules[6],),
    )
    assert runner.balance_full(tuple(reversed(modules))) == expected
    monkeypatch.setattr(runner, "FULL_MODULE_TIMINGS_MS", original)
    root = Path(runner.__file__).resolve().parents[1]
    current = runner.select_inventory(runner.discover_inventory(root), "full")
    future = "tests/domain/test_future_supported.py"
    selected = runner.select_inventory(
        tuple(sorted((*runner.discover_inventory(root), future))), "full"
    )
    assert set(selected) == {*current, future}
    assert runner.full_module_weights(selected)[future] == 1000
    lanes = runner.balance_full(selected)
    runner.validate_partitions(selected, lanes)
    assert sum(future in lane for lane in lanes) == 1


@pytest.mark.parametrize("value", [True, False, 0, -1, 1.0, "1", None, [], {}])
def test_full_invalid_timing_values_fail_closed(monkeypatch, value) -> None:
    module = "tests/domain/test_market.py"
    monkeypatch.setattr(runner, "FULL_MODULE_TIMINGS_MS", ((module, value),))
    with pytest.raises(runner.CertificationError, match="positive integers"):
        runner.balance_full((module,))


@pytest.mark.parametrize(
    "table",
    [
        None,
        {},
        (("tests/domain/test_market.py",),),
        (None,),
        (("tests/domain/test_market.py", 1, 2),),
        ((None, 1),),
        (("tests\\domain\\test_market.py", 1),),
        (("tests/domain/./test_market.py", 1),),
        (("tests//domain/test_market.py", 1),),
        (("tests/domain/../domain/test_market.py", 1),),
        (("Tests/domain/test_market.py", 1),),
        (("/tests/domain/test_market.py", 1),),
        (("tests/domain/test_market.py", 1), ("tests/domain/test_market.py", 2)),
        (("tests/domain/test_market.py", 1), ("tests/domain/./test_market.py", 2)),
    ],
)
def test_full_malformed_and_duplicate_timing_paths_fail_closed(monkeypatch, table):
    monkeypatch.setattr(runner, "FULL_MODULE_TIMINGS_MS", table)
    with pytest.raises(runner.CertificationError):
        runner.balance_full(("tests/domain/test_market.py",))


@pytest.mark.parametrize(
    "module",
    [
        "tests/domain/test_removed.py",
        "tests/gui/test_legacy.py",
    ],
)
def test_full_stale_or_nonfull_weight_fails_closed_before_children(monkeypatch, module):
    monkeypatch.setattr(runner, "FULL_MODULE_TIMINGS_MS", ((module, 1),))
    with pytest.raises(runner.CertificationError, match="Stale FULL timing module"):
        runner.build_lanes(Path("."), ("tests/domain/test_market.py",), "full")


def test_robinhood_r3h_pins_remain_exact() -> None:
    assert runner.ROBINHOOD_LANE_PINS == {
        "tests/runtime/checkpoint_runner/test_arch131.py": 0,
        "tests/runtime/checkpoint_runner/test_arch133_h_k.py": 0,
        "tests/runtime/checkpoint_runner/test_arch133_l_m.py": 1,
        "tests/review_paper/test_arch133_scheduler_installation.py": 1,
    }


@pytest.mark.parametrize(
    "mutation",
    [
        "missing",
        "extra",
        "wrong_blob",
        "malformed_blob",
        "malformed_table",
        "digest",
        "predecessor",
        "predecessor_material",
        "predecessor_digest",
    ],
)
def test_r3i_successor_overlay_fails_closed(monkeypatch, mutation):
    from scripts import checkpoint_runner as checkpoint

    pins = dict(checkpoint.ARCH132_R3I_CURRENT_TEST_PIN_OVERRIDES)
    path = "tests/scripts/certification_runner/test_profiles.py"
    predecessor = checkpoint.ARCH143_CURRENT_INVENTORY_TEST_PIN_OVERRIDES[path]
    if mutation == "missing":
        pins.pop(path)
    elif mutation == "extra":
        pins["tests/domain/test_market.py"] = "a" * 40
    elif mutation == "wrong_blob":
        pins[path] = "a" * 40
    elif mutation == "malformed_blob":
        pins[path] = None
    elif mutation == "malformed_table":
        pins = None
    elif mutation == "digest":
        monkeypatch.setattr(
            checkpoint, "ARCH132_R3I_CURRENT_TEST_PINS_SHA256", "a" * 64
        )
    elif mutation == "predecessor":
        predecessor = "a" * 40
    elif mutation == "predecessor_material":
        prior = dict(checkpoint.ARCH143_CURRENT_INVENTORY_TEST_PIN_OVERRIDES)
        prior[path] = "a" * 40
        monkeypatch.setattr(
            checkpoint, "ARCH143_CURRENT_INVENTORY_TEST_PIN_OVERRIDES", prior
        )
    else:
        monkeypatch.setattr(
            checkpoint, "ARCH143_CURRENT_INVENTORY_TEST_PINS_SHA256", "a" * 64
        )
    monkeypatch.setattr(checkpoint, "ARCH132_R3I_CURRENT_TEST_PIN_OVERRIDES", pins)
    with pytest.raises(ValueError, match="R3I"):
        checkpoint._arch132_r3i_current_inventory_test_pin(path, predecessor)
    root = Path(checkpoint.__file__).resolve().parents[1]
    if mutation != "predecessor":
        assert checkpoint._arch134_d1r8_authority_check(root)


def test_r3i_successor_preserves_historical_previously_pinned_tests(monkeypatch):
    from scripts import checkpoint_runner as checkpoint

    root = Path(checkpoint.__file__).resolve().parents[1]
    pins = checkpoint.ARCH132_R3I_CURRENT_TEST_PIN_OVERRIDES
    assert set(pins) == {
        "tests/scripts/certification_runner/test_lanes.py",
        "tests/scripts/certification_runner/test_profiles.py",
        "tests/review_paper/test_d1_session_execution.py",
        "tests/strategies/test_production_strategy_contract.py",
        "tests/gui/test_gui_a17_research_candidate_lifecycle_audit_qt.py",
        "tests/gui/test_gui_a18_research_candidate_lifecycle_boundary_map.py",
    }
    for module, pin in pins.items():
        predecessor = checkpoint.ARCH143_CURRENT_INVENTORY_TEST_PIN_OVERRIDES.get(
            module, checkpoint.ARCH134_D1R5_TEST_PIN_OVERRIDES.get(module)
        )
        assert predecessor != pin
        assert (
            checkpoint._arch132_r3i_current_inventory_test_pin(module, predecessor)
            == pin
        )
        expected_current = checkpoint.ARCH134_D1S3_SHARED_SUCCESSOR_PINS.get(module)
        if expected_current is None:
            expected_current = checkpoint.ARCH134_D1S2_SUCCESSOR_PINS.get(module)
        if expected_current is None:
            expected_current = checkpoint._arch144_current_inventory_test_pin(
                module, pin
            )
        expected_current = checkpoint._arch132_r3j_current_shared_successor_pin(
            module, expected_current
        )
        expected_current = checkpoint._arch132_r3k_current_shared_successor_pin(
            module, expected_current
        )
        expected_current = checkpoint._arch132_r3l_current_shared_successor_pin(
            module, expected_current
        )
        assert re.fullmatch(r"[0-9a-f]{40}", expected_current)
    assert (
        checkpoint._arch132_r3i_current_inventory_test_pin("other", "unchanged")
        == "unchanged"
    )
    for check in (
        checkpoint._arch134_production_paper_runtime_authority_check,
        checkpoint._arch134_authentication_authority_check,
        checkpoint._arch134_d1r5_authority_check,
        checkpoint._arch134_d1r6_authority_check,
        checkpoint._arch134_d1r7_authority_check,
        checkpoint._arch134_d1r8_authority_check,
    ):
        assert check(root) == ()


def test_arch144_historical_inventory_successor_projection_is_exact(monkeypatch):
    import hashlib
    import json

    from scripts import checkpoint_runner as checkpoint

    pins = checkpoint.ARCH144_CURRENT_INVENTORY_TEST_PIN_OVERRIDES
    assert set(pins) == {
        *checkpoint.ARCH143_CURRENT_INVENTORY_TEST_PIN_OVERRIDES,
        "tests/scripts/certification_runner/test_lanes.py",
    }
    assert (
        hashlib.sha256(json.dumps(pins, sort_keys=True).encode()).hexdigest()
        == checkpoint.ARCH144_CURRENT_INVENTORY_TEST_PINS_SHA256
    )
    for module, pin in pins.items():
        predecessor = checkpoint.ARCH132_R3I_CURRENT_TEST_PIN_OVERRIDES.get(module)
        if predecessor is None:
            predecessor = checkpoint.ARCH143_CURRENT_INVENTORY_TEST_PIN_OVERRIDES[
                module
            ]
        assert predecessor != pin
        assert checkpoint._arch144_current_inventory_test_pin(
            module, predecessor
        ) == checkpoint._arch134_f1_current_inventory_test_pin(module, pin)
        expected_current = checkpoint.ARCH134_D1S3_SHARED_SUCCESSOR_PINS.get(module)
        if expected_current is None:
            expected_current = checkpoint.ARCH134_D1S2_SUCCESSOR_PINS.get(module)
        if expected_current is None:
            expected_current = checkpoint._arch134_f1_current_inventory_test_pin(
                module, pin
            )
        expected_current = checkpoint._arch132_r3j_current_shared_successor_pin(
            module, expected_current
        )
        expected_current = checkpoint._arch132_r3k_current_shared_successor_pin(
            module, expected_current
        )
        expected_current = checkpoint._arch132_r3l_current_shared_successor_pin(
            module, expected_current
        )
        assert re.fullmatch(r"[0-9a-f]{40}", expected_current)
    assert checkpoint._arch144_current_inventory_test_pin("other", "unchanged") == (
        "unchanged"
    )


def test_r3i_preserves_all_arch139_through_143_predecessor_constants_and_ci_route():
    import ast
    import hashlib

    from scripts import checkpoint_runner as checkpoint

    tree = ast.parse(Path(checkpoint.__file__).read_text(encoding="utf-8"))
    material = "\n".join(
        ast.dump(node, include_attributes=False)
        for node in tree.body
        if isinstance(node, ast.AnnAssign)
        and node.target.id.startswith(
            ("ARCH139", "ARCH140", "ARCH141", "ARCH142", "ARCH143")
        )
    )
    assert (
        hashlib.sha256(material.encode()).hexdigest()
        == "d85308fc9fed15c9c435c2220402ee9a2e96ddddda145d0354eac8763d040aed"
    )
    assert (
        checkpoint.resolve_ci_checkpoint(
            checkpoint._checkpoint_specs(),
            "feature/test-suite-arch132-r3i-full-hygiene-current",
            "push",
        )
        is None
    )
    assert checkpoint.resolve_ci_certification_profile(None) is None


def test_r3j_successor_overlay_is_exact_and_intentionally_unmapped(monkeypatch) -> None:
    from scripts import checkpoint_runner as checkpoint

    root = Path(checkpoint.__file__).resolve().parents[1]
    expected = {
        "scripts/run_test_certification.py": "7cff6bb635c0faf0eb30edfb298170490d8f523e",
        "tests/scripts/certification_runner/test_lanes.py": (
            "6de60ef0b897e1688d9245dcbc35e8696a9b6249"
        ),
        "tests/scripts/certification_runner/test_profiles.py": (
            "5c2cb07adca1b3fda437a77b2cf355b325006794"
        ),
    }
    assert checkpoint.ARCH132_R3J_CURRENT_SHARED_SUCCESSOR_PINS == expected
    assert (
        hashlib.sha256(json.dumps(expected, sort_keys=True).encode()).hexdigest()
        == checkpoint.ARCH132_R3J_CURRENT_SHARED_SUCCESSOR_PINS_SHA256
    )
    for relative, successor in expected.items():
        predecessor = checkpoint.ARCH134_D1S3_SHARED_SUCCESSOR_PINS[relative]
        assert (
            checkpoint._arch132_r3j_current_shared_successor_pin(relative, predecessor)
            == successor
        )
        with pytest.raises(ValueError, match="R3J"):
            checkpoint._arch132_r3j_current_shared_successor_pin(relative, "a" * 40)
    assert checkpoint.ARCH132_R3J_RUNNER_AST_PINS
    assert (
        checkpoint.resolve_ci_checkpoint(
            checkpoint._checkpoint_specs(),
            "feature/test-suite-arch132-r3j-robinhood-timing-hygiene-current",
            "push",
        )
        is None
    )
    assert (
        "feature/test-suite-arch132-r3j-robinhood-timing-hygiene-current"
        not in checkpoint.ACTIVE_CI_CHECKPOINTS
    )
    assert checkpoint.resolve_ci_certification_profile(None) is None
    assert checkpoint._arch134_d1s3_authority_check(root) == ()


def test_r3k_successor_overlay_is_exact_and_intentionally_unmapped(monkeypatch) -> None:
    from scripts import checkpoint_runner as checkpoint

    root = Path(checkpoint.__file__).resolve().parents[1]
    expected = {
        "scripts/run_test_certification.py": (
            "a6b3857f832af47fccaf3c13203ecae1c813a22e"
        ),
        "tests/scripts/certification_runner/helpers.py": (
            "c3298836d98c1848c3603b8c8d952ea1cfb5e307"
        ),
        "tests/scripts/certification_runner/test_profiles.py": (
            "5259e9e39f7ba4a15431f51eb0e237a32bad4693"
        ),
    }
    predecessors = {
        "scripts/run_test_certification.py": (
            "7cff6bb635c0faf0eb30edfb298170490d8f523e"
        ),
        "tests/scripts/certification_runner/helpers.py": (
            "8936dedd1ba334558aff97724db8221a0fe3480e"
        ),
        "tests/scripts/certification_runner/test_profiles.py": (
            "5c2cb07adca1b3fda437a77b2cf355b325006794"
        ),
    }
    actual = checkpoint.ARCH132_R3K_CURRENT_SHARED_SUCCESSOR_PINS
    assert set(actual) == {
        *expected,
        "tests/scripts/certification_runner/test_lanes.py",
    }
    assert {key: value for key, value in actual.items() if key in expected} == expected
    assert len(actual["tests/scripts/certification_runner/test_lanes.py"]) == 40
    assert (
        hashlib.sha256(json.dumps(actual, sort_keys=True).encode()).hexdigest()
        == checkpoint.ARCH132_R3K_CURRENT_SHARED_SUCCESSOR_PINS_SHA256
    )
    for relative, successor in expected.items():
        assert (
            checkpoint._arch132_r3k_current_shared_successor_pin(
                relative, predecessors[relative]
            )
            == successor
        )
        with pytest.raises(ValueError, match="R3K"):
            checkpoint._arch132_r3k_current_shared_successor_pin(relative, "a" * 40)
    assert checkpoint.ARCH132_R3K_RUNNER_AST_PINS
    assert (
        checkpoint.resolve_ci_checkpoint(
            checkpoint._checkpoint_specs(),
            "feature/test-suite-arch132-r3k-robinhood-four-lane-hygiene-current",
            "push",
        )
        is None
    )
    assert (
        "feature/test-suite-arch132-r3k-robinhood-four-lane-hygiene-current"
        not in checkpoint.ACTIVE_CI_CHECKPOINTS
    )
    assert checkpoint.resolve_ci_certification_profile(None) is None
    assert checkpoint._arch134_d1s3_authority_check(root) == ()


def test_robinhood_historical_pin_constants_are_exact_but_inactive() -> None:
    root = Path(runner.__file__).resolve().parents[1]
    selected = runner.select_inventory(runner.discover_inventory(root), "robinhood")
    assert runner.ROBINHOOD_LANE_PINS == {
        "tests/runtime/checkpoint_runner/test_arch131.py": 0,
        "tests/runtime/checkpoint_runner/test_arch133_h_k.py": 0,
        "tests/runtime/checkpoint_runner/test_arch133_l_m.py": 1,
        "tests/review_paper/test_arch133_scheduler_installation.py": 1,
    }
    lanes = runner.build_lanes(root, selected, "robinhood")
    assert runner.ROBINHOOD_F1_LANE_PINS == {
        "tests/review_paper/test_five_session_soak.py": 0
    }
    assert runner.ROBINHOOD_F1R1_B_LANE_PINS == {
        "tests/review_paper/test_arch133_closed_descendant_rename_qualification.py": 0
    }
    assert runner.ROBINHOOD_D1S3_LANE_PINS == {
        "tests/review_paper/test_d1_session_execution.py": 0
    }
    # These reviewed historical targets differ from the R3K timing model,
    # proving build_lanes no longer applies any byte-size-era overlay.
    assert (
        "tests/review_paper/test_arch133_scheduler_installation.py"
        in lanes["robinhood-4"]
    )
    assert "tests/review_paper/test_d1_session_execution.py" in lanes["robinhood-1"]


def test_r3l_successor_overlay_is_exact_and_intentionally_unmapped(monkeypatch):
    from scripts import checkpoint_runner as checkpoint

    root = Path(checkpoint.__file__).resolve().parents[1]
    pins = checkpoint.ARCH132_R3L_CURRENT_SHARED_SUCCESSOR_PINS
    assert set(pins) == {
        "scripts/run_test_certification.py",
        "tests/scripts/certification_runner/helpers.py",
        "tests/scripts/certification_runner/test_lanes.py",
    }
    assert (
        hashlib.sha256(json.dumps(pins, sort_keys=True).encode()).hexdigest()
        == checkpoint.ARCH132_R3L_CURRENT_SHARED_SUCCESSOR_PINS_SHA256
    )
    for relative, successor in pins.items():
        predecessor = checkpoint.ARCH132_R3K_CURRENT_SHARED_SUCCESSOR_PINS[relative]
        assert (
            checkpoint._arch132_r3l_current_shared_successor_pin(relative, predecessor)
            == successor
        )
        assert re.fullmatch(r"[0-9a-f]{40}", successor)
        with pytest.raises(ValueError, match="R3L"):
            checkpoint._arch132_r3l_current_shared_successor_pin(relative, "a" * 40)
    assert (
        checkpoint._arch132_r3l_current_shared_successor_pin("other", "unchanged")
        == "unchanged"
    )
    branch = "feature/test-suite-arch132-r3l-full-six-lane-hygiene-current"
    assert branch not in checkpoint.ACTIVE_CI_CHECKPOINTS
    assert (
        checkpoint.resolve_ci_checkpoint(checkpoint._checkpoint_specs(), branch, "push")
        is None
    )
    assert checkpoint.resolve_ci_certification_profile(None) is None
    assert checkpoint._arch134_d1s3_authority_check(root) == ()
    monkeypatch.setattr(checkpoint, "ARCH132_R3L_CURRENT_SHARED_SUCCESSOR_PINS", {})
    with pytest.raises(ValueError, match="R3L"):
        checkpoint._arch132_r3l_current_shared_successor_pin("other", "unchanged")
    assert checkpoint._arch134_d1s3_authority_check(root)


def test_r3l_preserves_r4_product_and_predecessor_topology_contracts() -> None:
    import ast
    import subprocess

    from scripts import checkpoint_runner as checkpoint

    root = Path(runner.__file__).resolve().parents[1]
    base = "e515f2d4b8f75ee04b95f7e89162e37c7890e0a4"

    def frozen_nodes(text):
        return {
            node.name
            if isinstance(node, ast.FunctionDef)
            else node.target.id: ast.dump(node, include_attributes=False)
            for node in ast.parse(text).body
            if isinstance(node, ast.FunctionDef)
            or (isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name))
        }

    # The installation operator remains frozen from accepted R4.  The native
    # read adapter is the deliberately changed D1S3 source in this correction.
    for relative in (
        "src/trading_bot/supervised_release/successor_installation_operator.py",
    ):
        before = subprocess.run(
            ["git", "show", f"{base}:{relative}"],
            cwd=root,
            check=True,
            capture_output=True,
        ).stdout
        assert (root / relative).read_bytes().replace(b"\r\n", b"\n") == before
    before_runner = subprocess.run(
        ["git", "show", f"{base}:scripts/run_test_certification.py"],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    before_nodes = frozen_nodes(before_runner)
    after_nodes = frozen_nodes(Path(runner.__file__).read_text())
    for name in (
        "robinhood_module_weights",
        "balance_robinhood",
        "balance_broad",
        "separate_serial",
        "classify_inventory",
        "build_lanes",
    ):
        assert after_nodes[name] == before_nodes[name]
    before_checkpoint = subprocess.run(
        ["git", "show", f"{base}:scripts/checkpoint_runner.py"],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    before_nodes = frozen_nodes(before_checkpoint)
    after_nodes = frozen_nodes(Path(checkpoint.__file__).read_text())
    intentionally_updated = {
        "ARCH132_R3L_CURRENT_SHARED_SUCCESSOR_PINS",
        "ARCH132_R3L_CURRENT_SHARED_SUCCESSOR_PINS_SHA256",
        "ARCH134_D1S3_SOURCE_PINS",
        "ARCH134_D1S3_SOURCE_PINS_SHA256",
    }
    for name, node in before_nodes.items():
        if (
            name.startswith(("ARCH132_R3J_", "ARCH132_R3K_", "ARCH134_D1S3_"))
            and name not in intentionally_updated
        ):
            assert after_nodes[name] == node


def test_distributed_selectors_cover_the_exact_c4_plan_once():
    root = Path(runner.__file__).resolve().parents[1]
    inventory = runner.select_inventory(runner.discover_inventory(root), "full")
    lanes = runner.build_lanes(root, inventory, "full")
    selections = [
        runner.select_full_lane(inventory, lanes, "full", [str(i)]) for i in range(1, 8)
    ]
    assert [tuple(selected) for selected in selections] == [
        (f"broad-{i}",) for i in range(1, 8)
    ]
    modules = [
        module
        for selected in selections
        for lane in selected.values()
        for module in lane
    ]
    assert sorted(modules) == sorted(inventory)
    assert len(modules) == len(set(modules)) == len(inventory)


@pytest.mark.parametrize(
    "selection",
    [
        [],
        [""],
        ["0"],
        ["8"],
        ["01"],
        ["-1"],
        ["1.0"],
        ["broad-1"],
        ["1", "1"],
        ["1", "2"],
    ],
)
def test_distributed_selector_rejects_invalid_or_multiple_selection(selection):
    with pytest.raises(runner.CertificationError, match="exactly one FULL"):
        runner.select_full_lane((), {}, "full", selection)


@pytest.mark.parametrize("mutation", ["missing", "duplicate", "empty", "extra"])
def test_distributed_selector_rejects_incomplete_plan(mutation):
    inventory = tuple(f"tests/a/test_{i}.py" for i in range(1, 8))
    lanes = {f"broad-{i}": (inventory[i - 1],) for i in range(1, 8)}
    if mutation == "missing":
        lanes.pop("broad-7")
    elif mutation == "duplicate":
        lanes["broad-7"] = lanes["broad-1"]
    elif mutation == "empty":
        lanes["broad-7"] = ()
    else:
        lanes["broad-8"] = ("tests/a/test_8.py",)
    with pytest.raises(runner.CertificationError):
        runner.select_full_lane(inventory, lanes, "full", ["1"])


@pytest.mark.parametrize("profile", ["robinhood", "legacy", "exhaustive"])
def test_single_lane_is_full_only(profile):
    with pytest.raises(runner.CertificationError):
        runner.select_full_lane((), {}, profile, ["1"])


@pytest.mark.parametrize("extra_count", [1, 5])
def test_supported_future_modules_grow_without_current_inventory_repins(
    tmp_path, extra_count
):
    from .helpers import _profile_inventory

    # Start from current timings plus the required classification baselines.
    original_table = runner.FULL_MODULE_TIMINGS_MS
    baseline = (
        set(module for module, _ in original_table)
        | set(_profile_inventory(tmp_path, "exhaustive"))
        | set(runner.FULL_LANE_PINS)
    )
    for module in baseline:
        path = tmp_path / module
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("", encoding="utf-8")
    additions = (
        *(
            f"tests/review_paper/test_synthetic_future_{index}.py"
            for index in range(extra_count)
        ),
        "tests/review_paper/test_future_duplicate.py",
        "tests/experiments/test_future_duplicate.py",
    )
    for module in additions:
        path = tmp_path / module
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("", encoding="utf-8")
    inventory = runner.discover_inventory(tmp_path)
    assert len(inventory) == len(set(inventory))
    assert set(inventory) == baseline | set(additions)
    profiles = runner.classify_inventory(inventory)
    runner.validate_classification(inventory, profiles)
    robinhood_future_modules = {
        *(
            module
            for module in additions
            if Path(module).name.startswith("test_synthetic_future_")
        ),
        "tests/review_paper/test_future_duplicate.py",
    }
    assert set(additions) <= set(profiles["full"])
    assert robinhood_future_modules <= set(profiles["robinhood"])
    assert set(profiles["full"]).isdisjoint(profiles["legacy"])
    assert set(profiles["full"]) | set(profiles["legacy"]) == set(inventory)
    weights = runner.full_module_weights(profiles["full"])
    assert all(weights[module] == runner.FULL_FALLBACK_MS for module in additions)
    assert all(weights[module] == ms for module, ms in original_table)
    lanes = runner.build_lanes(tmp_path, profiles["full"], "full")
    assert tuple(lanes) == tuple(f"broad-{index}" for index in range(1, 8))
    assert all(lanes.values()) and "serial" not in lanes
    runner.validate_partitions(profiles["full"], tuple(lanes.values()))
    assert lanes == runner.build_lanes(
        tmp_path, tuple(reversed(profiles["full"])), "full"
    )
    for module in additions:
        assert sum(module in lane for lane in lanes.values()) == 1
    duplicate_basename_modules = {
        module
        for module in additions
        if Path(module).name == "test_future_duplicate.py"
    }
    assert len(duplicate_basename_modules) == 2
    assert all(not (duplicate_basename_modules <= set(lane)) for lane in lanes.values())
    selections = [
        runner.select_full_lane(profiles["full"], lanes, "full", [str(index)])
        for index in range(1, 8)
    ]
    assert sorted(
        module
        for selection in selections
        for lane in selection.values()
        for module in lane
    ) == sorted(profiles["full"])
    assert (
        max(sum(weights[module] for module in lane) for lane in lanes.values()) < 300000
    )
    assert runner.FULL_MODULE_TIMINGS_MS == original_table
    historical_table = runner.FULL_C4_MODULE_TIMINGS_MS
    assert len(historical_table) == 209
    assert sum(ms for _, ms in historical_table) == 1749660
    assert hashlib.sha256(
        json.dumps(
            dict(historical_table), sort_keys=True, separators=(",", ":")
        ).encode()
    ).hexdigest() == (
        "a3b23aab842af7bb042c848b58d8aa0f17704d40937b89d85a3e11c524935710"
    )
