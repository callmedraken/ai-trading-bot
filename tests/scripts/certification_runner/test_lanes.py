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
_PM_SYNC_C1_T1_CALIBRATION_FIXTURE_SHA256 = (
    "4d3cce731cad7b0258c30e98d9ab8b34006368c8b4532ea6ccd92cd19c43d97b"
)
_PM_SYNC_C1_T1_RUNS = {
    47087594545: {
        "attempt": 1,
        "conclusion": "failure",
        "repository": "callmedraken/ai-trading-bot",
        "repository_id": 1317968317,
        "workflow_id": 370646123,
        "branch": "feature/robinhood-portfolio-manager-current",
        "head_sha": "2b37a22e630969cb67dd41ddd8b419c58aa6ab7e",
        "tree_sha": "30d9cab5c320bea1a64d53a88597dbbd81a82a1c",
        "base_head": "99adabb25a011ec4da23061aa6d5b1baf526a912",
        "inventory_sha256": (
            "f22e132454d9030a8c49d30d691b196af9badbff385c8398ef60a7a20fa97118"
        ),
        "max_canonical_wall_seconds": 353.255,
    },
    47016930395: {
        "attempt": 1,
        "conclusion": "success",
        "repository": "callmedraken/ai-trading-bot",
        "repository_id": 1317968317,
        "workflow_id": 370646123,
        "branch": (
            "feature/research-arch149-monthly-defensive-rotation-confirmation-current"
        ),
        "head_sha": "01b837b6646d443a4bab118d47133be29c2aa5a8",
        "tree_sha": "321a25e2279cb5b22e1d7634fe0f76990df12644",
        "base_head": "5f6ff6c489ad946f19f94aabd5d4c7277bfc42b3",
        "inventory_sha256": (
            "736cb52ecad83ce36f5c1a1ecf7ea12db013cc1d974f5c744b2889a0b8001661"
        ),
        "max_canonical_wall_seconds": 267.409,
    },
}
_PM_SYNC_C1_T2_CALIBRATION_FIXTURE_SHA256 = (
    "1d6714efb0f1497204c2f77d32a936dd37b47c670f7b337231a86573ff62a988"
)
_PM_SYNC_C1_T2_RUN = {
    "run_id": 47218136426,
    "attempt": 1,
    "conclusion": "failure",
    "repository": "callmedraken/ai-trading-bot",
    "repository_id": 1317968317,
    "workflow_id": 370646123,
    "branch": "feature/robinhood-portfolio-manager-current",
    "head_sha": "d7d9f098ca87fbd0c232cccb96f449b170408d82",
    "tree_sha": "65b9e6610f72d9af8753beb6c4f64e66f6165683",
    "base_head": "99adabb25a011ec4da23061aa6d5b1baf526a912",
    "inventory_sha256": (
        "f22e132454d9030a8c49d30d691b196af9badbff385c8398ef60a7a20fa97118"
    ),
    "max_canonical_wall_seconds": 372.511,
}
_PM_SYNC_C1_T2_HISTORICAL_LANES = tuple(f"broad-{i}" for i in range(1, 8))
_PM_SYNC_C1_T1_HISTORICAL_LANE_COUNT = 7
_PM_SYNC_C1_T2_SOURCE_ARTIFACTS = {
    "source-static": {
        "artifact_id": 15780900307,
        "artifact_name": "checkpoint-source-gate-static",
        "archive_sha256": (
            "41bd0a6eb13eda2fa0e05c5f96858bd103fe9fe3b790614e8858a3b6cc87f4e9"
        ),
    },
    "active-tests": {
        "artifact_id": 15781051786,
        "artifact_name": "checkpoint-source-gate-active-tests",
        "archive_sha256": (
            "527e00eb9bc5d6b5c06954860cc3a3b71e020f022fd892b6b1175cbf5853dfac"
        ),
    },
}
_PM_SYNC_C1_T2_SOURCE_REPORTS = {
    "source-static": {
        "report_path": (
            "ai-trading-bot-checkpoints/arch152-pm-parallel-portfolio-manager-"
            "completion/source-gate-20261203T223127.386225Z/report.json"
        ),
        "report_sha256": (
            "d8cdc0941e3f91c2dbe82d02329db2672ff3bcff8cec0bd2800a60051408bee4"
        ),
        "phase": "static",
    },
    "active-tests": {
        "report_path": (
            "arch152-pm-parallel-portfolio-manager-completion/source-gate-"
            "20261203T223226.274607Z/report.json"
        ),
        "report_sha256": (
            "9f66a36281e2b1c27ea33c0235aca9c9ad7bc59c79b62ea517aa75208bc562f0"
        ),
        "phase": "tests",
    },
}
_PM_SYNC_C1_T2_LANE_ARTIFACTS = {
    "broad-1": (
        15781430723,
        "1b93722f91de733117bff5ae2ee39f1d1ab8914fbc3f95b1680f5f4ec26d11ab",
        144653451039,
        "success",
        256.989,
    ),
    "broad-2": (
        15781186953,
        "b4253f082f62d69507f8ace994f4f84e9ae707f9db65f564c0fc970c5c642e53",
        144653451284,
        "success",
        274.607,
    ),
    "broad-3": (
        15781380773,
        "2b02fe601f6f27a6f7e37817b619b8df57d5b13cbd8ebba9154ba5cbb2518178",
        144653451081,
        "success",
        265.999,
    ),
    "broad-4": (
        15782515304,
        "be0c9cfdd33c01ff7fe4cf2c8573d37bfbd261979a2875a724bd53d41bb0e66c",
        144653450912,
        "failure",
        372.511,
    ),
    "broad-5": (
        15780292787,
        "989dfb2931304305cee2358a642462801c9f3a601aaf2fb589b8a235073e5033",
        144653451139,
        "success",
        193.974,
    ),
    "broad-6": (
        15780451404,
        "89c21cbd28efd0f273b859701f5b266e19995b54b730f1f2918b993e45987e1a",
        144653451128,
        "success",
        261.063,
    ),
    "broad-7": (
        15781006022,
        "175051e926d7af23e4a4c6666bce9915ae1d5cb7c91dc5bfc6e1380f8b4b03d3",
        144653451046,
        "success",
        257.990,
    ),
}


def _full_timing_calibration_from_bytes(
    raw: bytes, expected_sha256: str = _FULL_TIMING_CALIBRATION_FIXTURE_SHA256
) -> dict:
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
    if hashlib.sha256(canonical).hexdigest() != expected_sha256:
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


def _mock_t1_fixture_checkout_bytes(
    monkeypatch: pytest.MonkeyPatch, line_ending: bytes
) -> None:
    fixture_path = (
        Path(__file__).with_name("fixtures")
        / "full_timing_calibration_pm_sync_c1_t1.json"
    ).resolve()
    raw = Path.read_bytes(fixture_path)
    canonical = raw.replace(bytes((13, 10)), bytes((10,)))
    checkout = (
        canonical
        if line_ending == bytes((10,))
        else canonical.replace(bytes((10,)), bytes((13, 10)))
    )
    read_bytes = Path.read_bytes

    def read_fixture_bytes(path: Path) -> bytes:
        if path.resolve() == fixture_path:
            return checkout
        return read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", read_fixture_bytes)


def _mock_t2_fixture_checkout_bytes(
    monkeypatch: pytest.MonkeyPatch, line_ending: bytes
) -> None:
    fixture_path = (
        Path(__file__).with_name("fixtures")
        / "full_timing_calibration_pm_sync_c1_t2.json"
    ).resolve()
    raw = Path.read_bytes(fixture_path)
    canonical = raw.replace(bytes((13, 10)), bytes((10,)))
    checkout = (
        canonical
        if line_ending == bytes((10,))
        else canonical.replace(bytes((10,)), bytes((13, 10)))
    )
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


def _pm_sync_c1_t1_timing_calibration_fixture() -> dict:
    path = Path(__file__).with_name("fixtures") / (
        "full_timing_calibration_pm_sync_c1_t1.json"
    )
    return _full_timing_calibration_from_bytes(
        path.read_bytes(), _PM_SYNC_C1_T1_CALIBRATION_FIXTURE_SHA256
    )


def _derive_pm_sync_c1_t1_timing_model(
    evidence: dict, prior_timings_ms: dict[str, int]
) -> dict[str, int]:
    if (
        evidence.get("schema_version") != 1
        or evidence.get("calibration_id") != "pm-sync-c1-t1"
    ):
        raise ValueError("Unsupported PM-SYNC-C1-T1 timing evidence")
    expected_prior = {
        "fixture_path": (
            "tests/scripts/certification_runner/fixtures/"
            "full_timing_calibration_pm_par5_c1.json"
        ),
        "fixture_sha256": _FULL_TIMING_CALIBRATION_FIXTURE_SHA256,
        "timing_map_sha256": (
            "fbbbb7f14183a707748b22040f17d9622d5007e93f92ca9ed71ff5b4aaa369a2"
        ),
    }
    if evidence.get("previous_calibration") != expected_prior:
        raise ValueError("PM-SYNC-C1-T1 prior calibration identity mismatch")
    runs = evidence.get("runs")
    if not isinstance(runs, list):
        raise ValueError("Missing PM-SYNC-C1-T1 timing runs")
    run_ids = [run.get("run_id") for run in runs if isinstance(run, dict)]
    if len(run_ids) != len(runs) or len(run_ids) != len(set(run_ids)):
        raise ValueError("Duplicate or malformed PM-SYNC-C1-T1 run")
    if set(run_ids) != set(_PM_SYNC_C1_T1_RUNS):
        raise ValueError("Missing or unexpected PM-SYNC-C1-T1 run")

    if any(
        not isinstance(module, str) or type(weight) is not int or weight <= 0
        for module, weight in prior_timings_ms.items()
    ):
        raise ValueError("Malformed prior FULL calibration map")

    observations: dict[int, dict[str, Decimal]] = {}
    observed_weights: dict[int, dict[str, int]] = {}
    for run in runs:
        run_id = run["run_id"]
        expected = _PM_SYNC_C1_T1_RUNS[run_id]
        for field, value in expected.items():
            if run.get(field) != value:
                raise ValueError(
                    f"PM-SYNC-C1-T1 run identity mismatch: {run_id} {field}"
                )

        source_artifacts = run.get("source_artifacts")
        if not isinstance(source_artifacts, dict) or set(source_artifacts) != {
            "source-static",
            "active-tests",
        }:
            raise ValueError(f"Source artifact inventory mismatch: {run_id}")
        source_ids = set()
        for name, artifact in source_artifacts.items():
            if (
                not isinstance(artifact, dict)
                or artifact.get("artifact_name")
                != (
                    "checkpoint-source-gate-static"
                    if name == "source-static"
                    else "checkpoint-source-gate-active-tests"
                )
                or type(artifact.get("artifact_id")) is not int
                or artifact["artifact_id"] <= 0
                or artifact["artifact_id"] in source_ids
                or not isinstance(artifact.get("archive_sha256"), str)
                or not re.fullmatch(r"[0-9a-f]{64}", artifact["archive_sha256"])
            ):
                raise ValueError(f"Source artifact identity malformed: {run_id}")
            source_ids.add(artifact["artifact_id"])

        expected_lanes = {f"broad-{index}" for index in range(1, 8)}
        archives = run.get("artifacts")
        if not isinstance(archives, dict) or set(archives) != expected_lanes:
            raise ValueError(f"Lane archive inventory mismatch: {run_id}")
        archive_ids = set()
        for lane, artifact in archives.items():
            if (
                not isinstance(artifact, dict)
                or type(artifact.get("artifact_id")) is not int
                or artifact["artifact_id"] <= 0
                or artifact["artifact_id"] in archive_ids
                or not isinstance(artifact.get("archive_sha256"), str)
                or not re.fullmatch(r"[0-9a-f]{64}", artifact["archive_sha256"])
            ):
                raise ValueError(f"Lane archive manifest malformed: {run_id} {lane}")
            archive_ids.add(artifact["artifact_id"])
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

        lane_weights = []
        canonical_walls = []
        workflow_job_ids = set()
        for lane, result in result_by_lane.items():
            archive = archives[lane]
            if (
                result.get("artifact_id") != archive["artifact_id"]
                or result.get("artifact_name") != f"canonical-certification-full-{lane}"
                or result.get("archive_sha256") != archive["archive_sha256"]
                or type(result.get("workflow_job_id")) is not int
                or result.get("workflow_job_id") <= 0
            ):
                raise ValueError(f"Lane artifact identity mismatch: {run_id} {lane}")
            job_id = result.get("workflow_job_id")
            if type(job_id) is not int or job_id <= 0 or job_id in workflow_job_ids:
                raise ValueError(
                    f"Duplicate or malformed workflow job: {run_id} {lane}"
                )
            workflow_job_ids.add(job_id)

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

            actual_wall = result.get("wall_seconds")
            if run_id == 47016930395:
                if actual_wall is not None:
                    raise ValueError(
                        "Unknown hosted wall was replaced by another duration: "
                        f"{run_id} {lane}"
                    )
                expected_hygiene = True
            else:
                if (
                    isinstance(actual_wall, bool)
                    or not isinstance(actual_wall, (int, float))
                    or not Decimal(str(actual_wall)).is_finite()
                    or Decimal(str(actual_wall)) <= 0
                ):
                    raise ValueError(f"Malformed hosted wall: {run_id} {lane}")
                wall = Decimal(str(actual_wall))
                canonical_walls.append(wall)
                expected_hygiene = wall < (
                    Decimal(runner.FULL_LANE_MAX_MS) / Decimal(1000)
                )
            if result.get("workflow_job_conclusion") != (
                "success" if expected_hygiene else "failure"
            ):
                raise ValueError(f"Workflow job outcome mismatch: {run_id} {lane}")

            pytest_elapsed = result.get("pytest_elapsed_seconds")
            if (
                isinstance(pytest_elapsed, bool)
                or not isinstance(pytest_elapsed, (int, float))
                or not Decimal(str(pytest_elapsed)).is_finite()
                or Decimal(str(pytest_elapsed)) <= 0
            ):
                raise ValueError(f"Malformed pytest elapsed time: {run_id} {lane}")
            if result.get("hygiene_passed") is not expected_hygiene or result.get(
                "runner_status"
            ) != ("passed" if expected_hygiene else "failed"):
                raise ValueError(f"Lane hygiene identity mismatch: {run_id} {lane}")

            for count_field in ("cases", "passed", "skipped", "failed", "errors"):
                value = result.get(count_field)
                if type(value) is not int or value < 0:
                    raise ValueError(f"Malformed JUnit {count_field}: {run_id} {lane}")
            if (
                result.get("exit_code") != 0
                or result.get("failed") != 0
                or result.get("errors") != 0
                or result["passed"] + result["skipped"] != result["cases"]
            ):
                raise ValueError(f"Nonfunctional timing evidence: {run_id} {lane}")

            modules = run.get("lane_modules", {}).get(lane)
            if (
                not isinstance(modules, list)
                or not modules
                or any(not isinstance(module, str) for module in modules)
            ):
                raise ValueError(f"Missing lane module inventory: {run_id} {lane}")
            basename_counts = Counter(
                Path(module).name.casefold() for module in modules
            )
            if max(basename_counts.values()) != 1:
                raise ValueError(f"FULL lane basename collision: {run_id} {lane}")
            lane_weights.append((result["cases"], result["passed"], result["skipped"]))

        if canonical_walls:
            if max(canonical_walls) != Decimal(
                str(expected["max_canonical_wall_seconds"])
            ):
                raise ValueError(f"Maximum hosted wall mismatch: {run_id}")
        elif Decimal(str(expected["max_canonical_wall_seconds"])) >= Decimal(
            runner.FULL_LANE_MAX_MS
        ) / Decimal(1000):
            raise ValueError(f"Prior successful run exceeded FULL hygiene: {run_id}")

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
            raise ValueError(f"Incomplete or overlapping FULL inventory: {run_id}")

        pairs = run.get("module_durations_seconds")
        if not isinstance(pairs, list):
            raise ValueError(f"Missing module timing evidence: {run_id}")
        durations: dict[str, Decimal] = {}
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
            raise ValueError(f"Malformed testcase duration total: {run_id}")
        try:
            total = Decimal(raw_total)
        except InvalidOperation as exc:
            raise ValueError(f"Malformed testcase duration total: {run_id}") from exc
        if (
            not total.is_finite()
            or format(total, "f") != raw_total
            or _sum_exact_decimals(durations.values()) != total
        ):
            raise ValueError(f"Testcase duration total mismatch: {run_id}")

        run_weights = {
            module: _calibration_weight_ms(seconds)
            for module, seconds in durations.items()
        }
        if run.get("observed_module_weight_total_ms") != sum(run_weights.values()):
            raise ValueError(f"Observed module weight total mismatch: {run_id}")
        if sum(item[0] for item in lane_weights) != run.get("testcase_count"):
            raise ValueError(f"JUnit case accounting mismatch: {run_id}")
        counts = run.get("counts")
        if not isinstance(counts, dict) or counts != {
            "passed": sum(item[1] for item in lane_weights),
            "skipped": sum(item[2] for item in lane_weights),
            "failed": 0,
            "errors": 0,
        }:
            raise ValueError(f"JUnit aggregate counts mismatch: {run_id}")
        observations[run_id] = durations
        observed_weights[run_id] = run_weights

    modules = set(prior_timings_ms).union(
        *(set(values) for values in observations.values())
    )
    calibrated = {}
    for module in sorted(modules):
        candidates = []
        if module in prior_timings_ms:
            candidates.append(prior_timings_ms[module])
        for run_id, durations in observations.items():
            if module in durations:
                candidates.append(observed_weights[run_id][module])
        calibrated[module] = max(candidates)

    recorded = evidence.get("calibrated_module_timings_ms")
    if recorded != [[module, value] for module, value in calibrated.items()]:
        raise ValueError("T1 calibration does not equal conservative observed maxima")
    digest = hashlib.sha256(
        json.dumps(calibrated, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    if evidence.get("calibrated_timing_map_sha256") != digest:
        raise ValueError("T1 calibrated timing map digest mismatch")
    return calibrated


def _pm_sync_c1_t2_timing_calibration_fixture() -> dict:
    path = Path(__file__).with_name("fixtures") / (
        "full_timing_calibration_pm_sync_c1_t2.json"
    )
    return _full_timing_calibration_from_bytes(
        path.read_bytes(), _PM_SYNC_C1_T2_CALIBRATION_FIXTURE_SHA256
    )


def _derive_pm_sync_c1_t2_timing_model(
    evidence: dict, prior_timings_ms: dict[str, int]
) -> dict[str, int]:
    if (
        evidence.get("schema_version") != 1
        or evidence.get("calibration_id") != "pm-sync-c1-t2"
    ):
        raise ValueError("Unsupported PM-SYNC-C1-T2 timing evidence")
    expected_prior = {
        "fixture_path": (
            "tests/scripts/certification_runner/fixtures/"
            "full_timing_calibration_pm_sync_c1_t1.json"
        ),
        "fixture_sha256": _PM_SYNC_C1_T1_CALIBRATION_FIXTURE_SHA256,
        "timing_map_sha256": (
            "957e22fe2b47e27e5d0528d154cb133775dc4b54887be312be3bb9b30be6c129"
        ),
    }
    if evidence.get("previous_calibration") != expected_prior:
        raise ValueError("PM-SYNC-C1-T2 prior calibration identity mismatch")
    if any(
        not isinstance(module, str) or type(weight) is not int or weight <= 0
        for module, weight in prior_timings_ms.items()
    ):
        raise ValueError("Malformed prior FULL calibration map")

    runs = evidence.get("runs")
    if not isinstance(runs, list) or len(runs) != 1:
        raise ValueError("PM-SYNC-C1-T2 requires one historical run")
    run = runs[0]
    for field, value in _PM_SYNC_C1_T2_RUN.items():
        if run.get(field) != value:
            raise ValueError(f"PM-SYNC-C1-T2 run identity mismatch: {field}")

    if run.get("source_artifacts") != _PM_SYNC_C1_T2_SOURCE_ARTIFACTS:
        raise ValueError("PM-SYNC-C1-T2 source artifact identity mismatch")
    source_links = run.get("source_identity_links")
    if not isinstance(source_links, dict) or set(source_links) != set(
        _PM_SYNC_C1_T2_SOURCE_REPORTS
    ):
        raise ValueError("PM-SYNC-C1-T2 source identity link inventory mismatch")
    identity = {
        "branch": run["branch"],
        "head": run["head_sha"],
        "porcelain": "",
        "tree": run["tree_sha"],
    }
    for name, expected in _PM_SYNC_C1_T2_SOURCE_REPORTS.items():
        link = source_links[name]
        if (
            not isinstance(link, dict)
            or link.get("report_path") != expected["report_path"]
            or link.get("report_sha256") != expected["report_sha256"]
            or link.get("phase") != expected["phase"]
            or link.get("checkpoint")
            != "arch152-pm-parallel-portfolio-manager-completion"
            or link.get("status") != "PASS"
            or link.get("identity_stable") is not True
            or link.get("started_from") != identity
            or link.get("finished_at") != identity
        ):
            raise ValueError(f"PM-SYNC-C1-T2 source identity link mismatch: {name}")

    expected_lanes = set(_PM_SYNC_C1_T2_LANE_ARTIFACTS)
    artifacts = run.get("artifacts")
    if not isinstance(artifacts, dict) or set(artifacts) != expected_lanes:
        raise ValueError("PM-SYNC-C1-T2 lane archive inventory mismatch")
    artifact_ids = set()
    for lane, expected in _PM_SYNC_C1_T2_LANE_ARTIFACTS.items():
        artifact = artifacts[lane]
        if (
            not isinstance(artifact, dict)
            or artifact.get("artifact_id") != expected[0]
            or artifact.get("archive_sha256") != expected[1]
            or expected[0] in artifact_ids
        ):
            raise ValueError(f"PM-SYNC-C1-T2 lane archive identity mismatch: {lane}")
        artifact_ids.add(expected[0])

    lane_results = run.get("lane_results")
    if not isinstance(lane_results, list):
        raise ValueError("Missing PM-SYNC-C1-T2 lane results")
    result_by_lane = {}
    workflow_job_ids = set()
    for result in lane_results:
        lane = result.get("lane") if isinstance(result, dict) else None
        if lane in result_by_lane:
            raise ValueError("Duplicate or ambiguous PM-SYNC-C1-T2 lane result")
        result_by_lane[lane] = result
    if set(result_by_lane) != expected_lanes:
        raise ValueError("Incomplete PM-SYNC-C1-T2 lane result inventory")

    aggregate = Counter()
    walls = []
    for lane in _PM_SYNC_C1_T2_HISTORICAL_LANES:
        artifact_id, archive_sha256, job_id, job_conclusion, expected_wall = (
            _PM_SYNC_C1_T2_LANE_ARTIFACTS[lane]
        )
        result = result_by_lane[lane]
        if (
            result.get("artifact_id") != artifact_id
            or result.get("artifact_name") != f"canonical-certification-full-{lane}"
            or result.get("archive_sha256") != archive_sha256
            or result.get("workflow_job_id") != job_id
            or result.get("workflow_job_conclusion") != job_conclusion
        ):
            raise ValueError(f"PM-SYNC-C1-T2 lane result identity mismatch: {lane}")
        for digest_field in (
            "junit_sha256",
            "results_sha256",
            "inventory_json_sha256",
        ):
            digest = result.get(digest_field)
            if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
                raise ValueError(f"Malformed {digest_field}: {lane}")
        actual_wall = result.get("wall_seconds")
        if (
            isinstance(actual_wall, bool)
            or not isinstance(actual_wall, (int, float))
            or not Decimal(str(actual_wall)).is_finite()
            or Decimal(str(actual_wall)) != Decimal(str(expected_wall))
        ):
            raise ValueError(f"Malformed or mismatched hosted wall: {lane}")
        walls.append(Decimal(str(actual_wall)))
        pytest_elapsed = result.get("pytest_elapsed_seconds")
        if (
            isinstance(pytest_elapsed, bool)
            or not isinstance(pytest_elapsed, (int, float))
            or not Decimal(str(pytest_elapsed)).is_finite()
            or Decimal(str(pytest_elapsed)) <= 0
        ):
            raise ValueError(f"Malformed pytest elapsed time: {lane}")
        expected_hygiene = Decimal(str(actual_wall)) < Decimal(
            runner.FULL_LANE_MAX_MS
        ) / Decimal(1000)
        if (
            result.get("exit_code") != 0
            or result.get("failed") != 0
            or result.get("errors") != 0
            or result.get("hygiene_passed") is not expected_hygiene
            or result.get("runner_status")
            != ("passed" if expected_hygiene else "failed")
            or job_conclusion != ("success" if expected_hygiene else "failure")
        ):
            raise ValueError(f"Nonfunctional PM-SYNC-C1-T2 timing evidence: {lane}")
        for field in ("cases", "passed", "skipped", "failed", "errors"):
            value = result.get(field)
            if type(value) is not int or value < 0:
                raise ValueError(f"Malformed JUnit {field}: {lane}")
        if result["passed"] + result["skipped"] != result["cases"]:
            raise ValueError(f"JUnit case accounting mismatch: {lane}")
        aggregate.update(
            cases=result["cases"],
            passed=result["passed"],
            skipped=result["skipped"],
            failed=result["failed"],
            errors=result["errors"],
        )
        workflow_job_ids.add(job_id)
    if len(workflow_job_ids) != len(expected_lanes):
        raise ValueError("Duplicate PM-SYNC-C1-T2 workflow job")
    if max(walls) != Decimal(str(run["max_canonical_wall_seconds"])):
        raise ValueError("PM-SYNC-C1-T2 maximum hosted wall mismatch")

    selected = run.get("selected_modules")
    lane_modules = run.get("lane_modules")
    if (
        not isinstance(selected, list)
        or selected != sorted(set(selected))
        or not isinstance(lane_modules, dict)
        or set(lane_modules) != expected_lanes
    ):
        raise ValueError("Malformed PM-SYNC-C1-T2 FULL inventory")
    assigned = []
    for lane, modules in lane_modules.items():
        if (
            not isinstance(modules, list)
            or modules != sorted(set(modules))
            or max(Counter(Path(module).name.casefold() for module in modules).values())
            != 1
        ):
            raise ValueError(f"Malformed PM-SYNC-C1-T2 lane modules: {lane}")
        assigned.extend(modules)
    if len(assigned) != len(set(assigned)) or set(assigned) != set(selected):
        raise ValueError("Incomplete or overlapping PM-SYNC-C1-T2 lane inventory")
    testcase_count_pairs = run.get("module_testcase_counts")
    if not isinstance(testcase_count_pairs, list) or len(testcase_count_pairs) != len(
        selected
    ):
        raise ValueError("Missing PM-SYNC-C1-T2 module testcase attribution")
    testcase_counts = {}
    for pair in testcase_count_pairs:
        if not isinstance(pair, list) or len(pair) != 2:
            raise ValueError("Malformed PM-SYNC-C1-T2 module testcase attribution")
        module, count = pair
        if (
            not isinstance(module, str)
            or type(count) is not int
            or count <= 0
            or module in testcase_counts
        ):
            raise ValueError("Malformed PM-SYNC-C1-T2 module testcase attribution")
        testcase_counts[module] = count
    if list(testcase_counts) != selected:
        raise ValueError("PM-SYNC-C1-T2 testcase attribution inventory mismatch")
    inventory_sha256 = hashlib.sha256(
        json.dumps(selected, separators=(",", ":")).encode()
    ).hexdigest()
    if inventory_sha256 != run["inventory_sha256"]:
        raise ValueError("PM-SYNC-C1-T2 inventory digest mismatch")
    if set(prior_timings_ms) != set(selected):
        raise ValueError("PM-SYNC-C1-T2 inventory differs from prior T1 map")

    module_pairs = run.get("module_durations_seconds")
    if not isinstance(module_pairs, list):
        raise ValueError("Missing PM-SYNC-C1-T2 module durations")
    durations = {}
    for pair in module_pairs:
        if not isinstance(pair, list) or len(pair) != 2:
            raise ValueError("Malformed PM-SYNC-C1-T2 module duration entry")
        module, raw_seconds = pair
        if (
            not isinstance(module, str)
            or not re.fullmatch(r"tests/(?:[a-z0-9_]+/)*test_[a-z0-9_]+\.py", module)
            or module in durations
            or not isinstance(raw_seconds, str)
        ):
            raise ValueError("Malformed PM-SYNC-C1-T2 module duration identity")
        try:
            seconds = Decimal(raw_seconds)
        except InvalidOperation as error:
            raise ValueError("Malformed PM-SYNC-C1-T2 module duration") from error
        if (
            not seconds.is_finite()
            or seconds < 0
            or format(seconds, "f") != raw_seconds
        ):
            raise ValueError("Malformed PM-SYNC-C1-T2 module duration")
        durations[module] = seconds
    if set(durations) != set(selected):
        raise ValueError("Incomplete or duplicate PM-SYNC-C1-T2 module duration map")
    total_raw = run.get("total_testcase_seconds")
    if not isinstance(total_raw, str):
        raise ValueError("Malformed PM-SYNC-C1-T2 testcase duration total")
    total = Decimal(total_raw)
    if (
        not total.is_finite()
        or total < 0
        or format(total, "f") != total_raw
        or _sum_exact_decimals(durations.values()) != total
    ):
        raise ValueError("PM-SYNC-C1-T2 testcase duration total mismatch")
    if (
        run.get("testcase_count") != aggregate["cases"]
        or sum(testcase_counts.values()) != aggregate["cases"]
        or run.get("counts")
        != {key: aggregate[key] for key in ("passed", "skipped", "failed", "errors")}
    ):
        raise ValueError("PM-SYNC-C1-T2 JUnit aggregate count mismatch")

    observed_weights = {}
    for module, seconds in durations.items():
        numerator, denominator = seconds.as_integer_ratio()
        observed_weights[module] = max(
            1, (numerator * 1000 + denominator - 1) // denominator
        )
    if run.get("observed_module_weight_total_ms") != sum(observed_weights.values()):
        raise ValueError("PM-SYNC-C1-T2 observed module weight total mismatch")

    calibrated = {
        module: max(prior_timings_ms[module], observed_weights[module])
        for module in sorted(set(prior_timings_ms) | set(observed_weights))
    }
    recorded = evidence.get("calibrated_module_timings_ms")
    if recorded != [[module, value] for module, value in calibrated.items()]:
        raise ValueError("T2 calibration does not equal conservative observed maxima")
    digest = hashlib.sha256(
        json.dumps(calibrated, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    if evidence.get("calibrated_timing_map_sha256") != digest:
        raise ValueError("T2 calibrated timing map digest mismatch")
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


@pytest.mark.parametrize(
    "line_ending", (bytes((10,)), bytes((13, 10))), ids=("lf", "crlf")
)
def test_pm_sync_c1_t1_full_model_matches_prior_and_both_runs(
    monkeypatch: pytest.MonkeyPatch, line_ending: bytes
) -> None:
    _mock_fixture_checkout_bytes(monkeypatch, line_ending)
    _mock_t1_fixture_checkout_bytes(monkeypatch, line_ending)
    prior = _derive_full_timing_model(_full_timing_calibration_fixture())
    evidence = _pm_sync_c1_t1_timing_calibration_fixture()
    calibrated = _derive_pm_sync_c1_t1_timing_model(evidence, prior)
    t1_table = tuple(calibrated.items())
    historical = runner.FULL_C4_MODULE_TIMINGS_MS
    assert tuple(module for module, _ in t1_table) == tuple(
        sorted(module for module, _ in t1_table)
    )
    assert sum(calibrated.values()) == 1721543
    assert hashlib.sha256(
        json.dumps(calibrated, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest() == (
        "957e22fe2b47e27e5d0528d154cb133775dc4b54887be312be3bb9b30be6c129"
    )
    assert len(historical) == len(dict(historical)) == 209
    assert sum(dict(historical).values()) == 1749660
    assert (
        hashlib.sha256(
            json.dumps(dict(historical), sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        == "a3b23aab842af7bb042c848b58d8aa0f17704d40937b89d85a3e11c524935710"
    )
    paths = tuple(module for module, _ in t1_table)
    assert len(paths) == len(set(paths))
    t1_inventory = tuple(evidence["runs"][0]["selected_modules"])
    assert len(t1_inventory) == len(set(t1_inventory))
    assert set(paths) == set(t1_inventory)
    assert all(type(ms) is int and ms > 0 for _, ms in t1_table)
    assert set(prior) <= set(calibrated)
    assert runner.FULL_FALLBACK_MS == 1000
    historical_weights = {
        module: calibrated.get(module, runner.FULL_FALLBACK_MS)
        for module in t1_inventory
    }
    historical_lanes = runner._balance_full_with_contract(
        t1_inventory,
        historical_weights,
        lane_count=_PM_SYNC_C1_T1_HISTORICAL_LANE_COUNT,
    )
    assert len(historical_lanes) == _PM_SYNC_C1_T1_HISTORICAL_LANE_COUNT
    assert all(historical_lanes)
    runner.validate_partitions(t1_inventory, historical_lanes)
    assert sum(len(lane) for lane in historical_lanes) == len(t1_inventory)
    assert all(
        max(Counter(Path(module).name.casefold() for module in lane).values()) == 1
        for lane in historical_lanes
    )
    historical_totals = tuple(
        sum(historical_weights[module] for module in lane) for lane in historical_lanes
    )
    assert historical_totals == (
        245935,
        245935,
        245927,
        245942,
        245935,
        245934,
        245935,
    )
    assert max(historical_totals) < runner.FULL_LANE_MAX_MS


@pytest.mark.parametrize(
    "line_ending", (bytes((10,)), bytes((13, 10))), ids=("lf", "crlf")
)
def test_pm_sync_c1_t2_model_and_current_full_v2_plan(
    monkeypatch: pytest.MonkeyPatch, line_ending: bytes
) -> None:
    _mock_fixture_checkout_bytes(monkeypatch, line_ending)
    _mock_t1_fixture_checkout_bytes(monkeypatch, line_ending)
    _mock_t2_fixture_checkout_bytes(monkeypatch, line_ending)
    prior = _derive_full_timing_model(_full_timing_calibration_fixture())
    t1 = _derive_pm_sync_c1_t1_timing_model(
        _pm_sync_c1_t1_timing_calibration_fixture(), prior
    )
    evidence = _pm_sync_c1_t2_timing_calibration_fixture()
    calibrated = _derive_pm_sync_c1_t2_timing_model(evidence, t1)

    assert calibrated == dict(runner.FULL_MODULE_TIMINGS_MS)
    assert len(calibrated) == 395
    assert sum(calibrated.values()) == 1863151
    assert sum(calibrated[module] > t1[module] for module in calibrated) == 170
    assert evidence["calibrated_timing_map_sha256"] == (
        "ac84ba4d1c6d749b497fe97b09026460784e9411004bdfef672f540a49715aba"
    )
    archived_run = evidence["runs"][0]
    assert archived_run["testcase_count"] == 19504
    assert archived_run["counts"] == {
        "passed": 19494,
        "skipped": 10,
        "failed": 0,
        "errors": 0,
    }
    assert archived_run["total_testcase_seconds"] == "1759.820"
    assert sum(count for _, count in archived_run["module_testcase_counts"]) == 19504

    archived_inventory = tuple(archived_run["selected_modules"])
    assert len(archived_inventory) == len(set(archived_inventory))
    assert set(calibrated) == set(archived_inventory)

    # Current distribution follows discovery even as archived evidence stays exact.
    root = Path(runner.__file__).resolve().parents[1]
    inventory = runner.select_inventory(runner.discover_inventory(root), "full")
    assert runner.FULL_TOPOLOGY_VERSION == "distributed-full-v2"
    assert runner.FULL_LANE_COUNT == 9
    assert runner.FULL_LANE_NAMES == tuple(f"broad-{i}" for i in range(1, 10))

    lanes = runner.build_lanes(root, inventory, "full")
    assert tuple(lanes) == runner.FULL_LANE_NAMES
    assert all(lanes.values()) and "serial" not in lanes
    assert lanes == runner.build_lanes(root, tuple(reversed(inventory)), "full")
    runner.validate_partitions(inventory, tuple(lanes.values()))
    flattened = [module for modules in lanes.values() for module in modules]
    assert len(flattened) == len(set(flattened)) == len(inventory)
    assert all(
        len({Path(module).name.casefold() for module in modules}) == len(modules)
        for modules in lanes.values()
    )
    weights = runner.full_module_weights(inventory)
    modeled_totals = tuple(
        sum(weights[module] for module in modules) for modules in lanes.values()
    )
    assert len(modeled_totals) == runner.FULL_LANE_COUNT
    assert all(total > 0 for total in modeled_totals)
    assert max(modeled_totals) < runner.FULL_LANE_MAX_MS

    selections = [
        runner.select_full_lane(inventory, lanes, "full", [str(index)])
        for index in range(1, runner.FULL_LANE_COUNT + 1)
    ]
    assert [tuple(selection) for selection in selections] == [
        (name,) for name in runner.FULL_LANE_NAMES
    ]
    selected_modules = [
        module
        for selection in selections
        for modules in selection.values()
        for module in modules
    ]
    assert sorted(selected_modules) == sorted(inventory)
    assert len(selected_modules) == len(set(selected_modules)) == len(inventory)


@pytest.mark.parametrize(
    "mutation",
    [
        "prior",
        "source_link",
        "artifact",
        "inventory",
        "attribution",
        "duration",
        "total",
        "map",
    ],
)
def test_pm_sync_c1_t2_fixture_rejects_evidence_drift(mutation: str) -> None:
    prior = _derive_pm_sync_c1_t1_timing_model(
        _pm_sync_c1_t1_timing_calibration_fixture(),
        _derive_full_timing_model(_full_timing_calibration_fixture()),
    )
    evidence = copy.deepcopy(_pm_sync_c1_t2_timing_calibration_fixture())
    run = evidence["runs"][0]
    if mutation == "prior":
        evidence["previous_calibration"]["timing_map_sha256"] = "0" * 64
    elif mutation == "source_link":
        run["source_identity_links"]["active-tests"]["finished_at"]["tree"] = "0" * 40
    elif mutation == "artifact":
        run["artifacts"]["broad-4"]["archive_sha256"] = "0" * 64
    elif mutation == "inventory":
        run["lane_modules"]["broad-1"].pop()
    elif mutation == "attribution":
        run["module_testcase_counts"][0][1] += 1
    elif mutation == "duration":
        run["module_durations_seconds"][0][1] = "NaN"
    elif mutation == "total":
        run["total_testcase_seconds"] = "Infinity"
    else:
        evidence["calibrated_timing_map_sha256"] = "0" * 64
    with pytest.raises(ValueError):
        _derive_pm_sync_c1_t2_timing_model(evidence, prior)


@pytest.mark.parametrize(
    ("mutation", "message"),
    (
        ("prior", "prior calibration identity"),
        ("artifact", "Lane artifact identity"),
        ("inventory", "Malformed lane module inventory|Incomplete or overlapping"),
        ("duration", "Malformed module duration"),
        ("total", "Testcase duration total"),
        ("junit", "JUnit aggregate counts"),
        ("map", "T1 calibrated timing map digest"),
    ),
)
def test_pm_sync_c1_t1_fixture_rejects_evidence_drift(
    mutation: str, message: str
) -> None:
    prior = _derive_full_timing_model(_full_timing_calibration_fixture())
    evidence = copy.deepcopy(_pm_sync_c1_t1_timing_calibration_fixture())
    run = evidence["runs"][0]
    if mutation == "prior":
        evidence["previous_calibration"]["fixture_sha256"] = "0" * 64
    elif mutation == "artifact":
        run["artifacts"]["broad-1"]["archive_sha256"] = "0" * 64
    elif mutation == "inventory":
        run["lane_modules"]["broad-1"].pop()
    elif mutation == "duration":
        run["module_durations_seconds"][0][1] = "-1"
    elif mutation == "total":
        run["total_testcase_seconds"] = "0"
    elif mutation == "junit":
        run["counts"]["passed"] += 1
    elif mutation == "map":
        evidence["calibrated_timing_map_sha256"] = "0" * 64

    with pytest.raises(ValueError, match=message):
        _derive_pm_sync_c1_t1_timing_model(evidence, prior)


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
        sorted((*pair, *(f"tests/m{index}/test_module.py" for index in range(8))))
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
        sorted((*collisions, *(f"tests/m{index}/test_module.py" for index in range(7))))
    )
    lanes = runner.balance_full(inventory)
    for lane in lanes:
        basenames = [Path(module).name.casefold() for module in lane]
        assert len(basenames) == len(set(basenames))
    assert runner.balance_full(tuple(reversed(inventory))) == lanes
    runner.validate_partitions(inventory, lanes)


def test_full_impossible_basename_placement_fails_closed(monkeypatch) -> None:
    monkeypatch.setattr(runner, "FULL_MODULE_TIMINGS_MS", ())
    inventory = tuple(
        f"tests/future_{index}/test_unplaceable.py"
        for index in range(runner.FULL_LANE_COUNT + 1)
    )
    with pytest.raises(runner.CertificationError, match="FULL_LANE_DUPLICATE_BASENAME"):
        runner.balance_full(inventory)


def test_full_invalid_pin_target_fails_closed() -> None:
    lanes = tuple(
        (f"tests/a/test_{index}.py",) for index in range(runner.FULL_LANE_COUNT)
    )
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


def test_full_fixture_byte_size_cannot_change_nine_lane_placement(tmp_path) -> None:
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
    modules = tuple(f"tests/domain/test_{letter}.py" for letter in "abcdefghij")
    monkeypatch.setattr(runner, "FULL_MODULE_TIMINGS_MS", ((modules[1], 1000),))
    assert runner.full_module_weights(modules) == dict.fromkeys(modules, 1000)
    expected = (
        (modules[0], modules[9]),
        (modules[1],),
        (modules[2],),
        (modules[3],),
        (modules[4],),
        (modules[5],),
        (modules[6],),
        (modules[7],),
        (modules[8],),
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


def test_distributed_selectors_cover_the_current_full_plan_once():
    root = Path(runner.__file__).resolve().parents[1]
    inventory = runner.select_inventory(runner.discover_inventory(root), "full")
    lanes = runner.build_lanes(root, inventory, "full")
    selections = [
        runner.select_full_lane(inventory, lanes, "full", [str(i)])
        for i in range(1, runner.FULL_LANE_COUNT + 1)
    ]
    assert [tuple(selected) for selected in selections] == [
        (name,) for name in runner.FULL_LANE_NAMES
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
        [str(runner.FULL_LANE_COUNT + 1)],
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
    inventory = tuple(
        f"tests/a/test_{i}.py" for i in range(1, runner.FULL_LANE_COUNT + 1)
    )
    lanes = {
        f"broad-{i}": (inventory[i - 1],) for i in range(1, runner.FULL_LANE_COUNT + 1)
    }
    if mutation == "missing":
        lanes.pop(runner.FULL_LANE_NAMES[-1])
    elif mutation == "duplicate":
        lanes[runner.FULL_LANE_NAMES[-1]] = lanes[runner.FULL_LANE_NAMES[0]]
    elif mutation == "empty":
        lanes[runner.FULL_LANE_NAMES[-1]] = ()
    else:
        lanes[f"broad-{runner.FULL_LANE_COUNT + 1}"] = ("tests/a/test_extra.py",)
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
    assert tuple(lanes) == runner.FULL_LANE_NAMES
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
        for index in range(1, runner.FULL_LANE_COUNT + 1)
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


def _hosted_full_lane_identity_environment():
    branch = "feature/robinhood-portfolio-manager-current"
    return {
        "GITHUB_ACTIONS": "true",
        "GITHUB_RUN_ID": "12345",
        "GITHUB_RUN_ATTEMPT": "2",
        "GITHUB_REPOSITORY": "callmedraken/ai-trading-bot",
        "GITHUB_SHA": "a" * 40,
        "GITHUB_REF": f"refs/heads/{branch}",
        "GITHUB_REF_NAME": branch,
        "GITHUB_WORKFLOW": "Checkpoint Source Gates",
        "GITHUB_JOB": "certification-full",
        "GITHUB_WORKFLOW_REF": (
            "callmedraken/ai-trading-bot/.github/workflows/"
            f"checkpoint-source-gates.yml@refs/heads/{branch}"
        ),
    }


def test_hosted_full_lane_identity_binds_exact_run_attempt_and_lane():
    environment = _hosted_full_lane_identity_environment()
    args = SimpleNamespace(
        profile="full",
        lane=["3"],
        expected_branch=environment["GITHUB_REF_NAME"],
    )
    identity = {
        "head": "a" * 40,
        "tree": "b" * 40,
        "branch": environment["GITHUB_REF_NAME"],
    }
    result = runner._hosted_full_lane_identity(
        args,
        identity=identity,
        execution_lanes={"broad-3": ("tests/test_example.py",)},
        environment=environment,
    )
    assert result == {
        "repository": "callmedraken/ai-trading-bot",
        "workflow": "Checkpoint Source Gates",
        "run_id": 12345,
        "run_attempt": 2,
        "head": "a" * 40,
        "tree": "b" * 40,
        "branch": environment["GITHUB_REF_NAME"],
        "job": "certification-full",
        "lane": "broad-3",
    }
    with pytest.raises(runner.CertificationError):
        runner._hosted_full_lane_identity(
            args,
            identity=identity,
            execution_lanes={"broad-2": ("tests/test_example.py",)},
            environment=environment,
        )


def test_hosted_full_lane_identity_binds_detached_checkout_to_verified_ref():
    environment = _hosted_full_lane_identity_environment()
    environment["GITHUB_RUN_ATTEMPT"] = "1"
    identity = {
        "head": environment["GITHUB_SHA"],
        "tree": "b" * 40,
        "branch": "",
    }
    args = SimpleNamespace(
        profile="full",
        lane=["4"],
        expected_branch=environment["GITHUB_REF_NAME"],
    )

    result = runner._hosted_full_lane_identity(
        args,
        identity=identity,
        execution_lanes={"broad-4": ("tests/test_example.py",)},
        environment=environment,
    )

    assert result["branch"] == environment["GITHUB_REF_NAME"]
    assert identity["branch"] == ""


@pytest.mark.parametrize(
    ("field", "value"),
    (
        ("GITHUB_REF", ""),
        ("GITHUB_REF_NAME", ""),
        ("GITHUB_WORKFLOW_REF", ""),
        ("GITHUB_REF", "refs/heads/feature/other"),
        (
            "GITHUB_WORKFLOW_REF",
            "callmedraken/ai-trading-bot/.github/workflows/"
            "checkpoint-source-gates.yml@refs/heads/feature/other",
        ),
    ),
)
def test_hosted_full_lane_identity_rejects_empty_or_mismatched_detached_refs(
    field, value
):
    environment = _hosted_full_lane_identity_environment()
    environment[field] = value
    identity = {
        "head": environment["GITHUB_SHA"],
        "tree": "b" * 40,
        "branch": "",
    }
    args = SimpleNamespace(
        profile="full",
        lane=["4"],
        expected_branch="feature/robinhood-portfolio-manager-current",
    )

    with pytest.raises(runner.CertificationError, match="identity is incomplete"):
        runner._hosted_full_lane_identity(
            args,
            identity=identity,
            execution_lanes={"broad-4": ("tests/test_example.py",)},
            environment=environment,
        )


def test_hosted_full_lane_identity_rejects_nonempty_local_branch_mismatch():
    environment = _hosted_full_lane_identity_environment()
    identity = {
        "head": environment["GITHUB_SHA"],
        "tree": "b" * 40,
        "branch": "feature/other",
    }
    args = SimpleNamespace(
        profile="full",
        lane=["4"],
        expected_branch=environment["GITHUB_REF_NAME"],
    )

    with pytest.raises(runner.CertificationError, match="identity is incomplete"):
        runner._hosted_full_lane_identity(
            args,
            identity=identity,
            execution_lanes={"broad-4": ("tests/test_example.py",)},
            environment=environment,
        )
