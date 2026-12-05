"""One-shot synthetic worker; import is inert and no provider APIs are present."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import socket
import sys
import time
from pathlib import Path
from types import ModuleType

_ARGUMENTS = {
    "--request-handle",
    "--reply-handle",
    "--source-root",
    "--entry-sha256",
    "--executable-sha256",
    "--runtime-fingerprint",
    "--launcher-executable",
    "--python-version",
    "--deadline-monotonic-ns",
    "--loopback-redirect-uri",
    "--trusted-import-root",
    "--attempt-directory",
    "--environment-sha256",
}
_REQUIRED = _ARGUMENTS - {"--trusted-import-root"}
_HANDSHAKE = b"PM-SYNTHETIC-NATIVE-QUALIFICATION/V1"

# Fixed sanitized failure exit codes matching synthetic_native_qualification_protocol.
_EXIT_ARGUMENT_OR_RUNTIME = 10
_EXIT_ISOLATED_IMPORT = 11
_EXIT_REQUEST_READ_OR_DECODE = 12
_EXIT_REQUEST_BINDING = 13
_EXIT_WORKER_CLAIM = 14
_EXIT_LISTENER_BIND = 15
_EXIT_HANDSHAKE = 16
_EXIT_REPLY_PUBLICATION = 17
_EXIT_DEADLINE_EXPIRED = 18
_EXIT_UNEXPECTED = 2


class _EntryError(RuntimeError):
    def __init__(self, message: str, *, exit_code: int = _EXIT_UNEXPECTED) -> None:
        super().__init__(message)
        self.exit_code = exit_code


def _load_isolated_sibling_module(
    source_root: str, filename: str, module_name: str
) -> ModuleType:
    """Load one stdlib-only sibling module without executing package __init__.py."""
    package_dir = (
        Path(source_root) / "src" / "trading_bot" / "portfolio_manager"
    ).resolve(strict=True)
    if package_dir.is_symlink() or not package_dir.is_dir():
        raise _EntryError(
            "isolated package directory rejected", exit_code=_EXIT_ISOLATED_IMPORT
        )
    candidate = package_dir / filename
    if candidate.is_symlink() or not candidate.is_file():
        raise _EntryError(
            "isolated module path rejected", exit_code=_EXIT_ISOLATED_IMPORT
        )
    resolved = candidate.resolve(strict=True)
    if resolved.parent != package_dir:
        raise _EntryError(
            "isolated module resolution rejected", exit_code=_EXIT_ISOLATED_IMPORT
        )
    spec = importlib.util.spec_from_file_location(module_name, str(resolved))
    if spec is None or spec.loader is None:
        raise _EntryError(
            "isolated module spec unavailable", exit_code=_EXIT_ISOLATED_IMPORT
        )
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)
    except Exception:
        sys.modules.pop(module_name, None)
        raise
    return module


def main(argv: list[str] | None = None) -> int:
    try:
        try:
            args = _parse(sys.argv[1:] if argv is None else argv)
            roots = _validate_runtime(args)
        except _EntryError as exc:
            return exc.exit_code
        except Exception:
            return _EXIT_ARGUMENT_OR_RUNTIME
        sys.path[:] = list(roots)
        source_root = _canonical_directory(args["--source-root"])
        try:
            protocol_mod = _load_isolated_sibling_module(
                source_root,
                "synthetic_native_qualification_protocol.py",
                "_pm_isolated_synthetic_native_protocol",
            )
            ipc_mod = _load_isolated_sibling_module(
                source_root,
                "windows_metadata_worker_entry.py",
                "_pm_isolated_windows_metadata_worker_entry",
            )
            LOOPBACK_ADDRESS = protocol_mod.LOOPBACK_ADDRESS
            LOOPBACK_PATH = protocol_mod.LOOPBACK_PATH
            LOOPBACK_PORT = protocol_mod.LOOPBACK_PORT
            SyntheticNativeWorkerReply = protocol_mod.SyntheticNativeWorkerReply
            decode_synthetic_native_request = (
                protocol_mod.decode_synthetic_native_request
            )
            encode_synthetic_native_reply = protocol_mod.encode_synthetic_native_reply
            _read_single_frame = ipc_mod._read_single_frame
            _write_one_frame = ipc_mod._write_one_frame
        except _EntryError as exc:
            return exc.exit_code
        except Exception:
            return _EXIT_ISOLATED_IMPORT

        deadline = args["--deadline-monotonic-ns"]
        _require_remaining(deadline)
        try:
            raw = _read_single_frame(args["--request-handle"], 4096, deadline)
            request = decode_synthetic_native_request(raw)
        except Exception:
            if _is_deadline_expired(deadline):
                return _EXIT_DEADLINE_EXPIRED
            return _EXIT_REQUEST_READ_OR_DECODE
        if (
            request.deadline_monotonic_ns != deadline
            or request.runtime_fingerprint != args["--runtime-fingerprint"]
            or request.environment_sha256 != args["--environment-sha256"]
            or request.entry_sha256 != args["--entry-sha256"]
            or request.executable_sha256 != args["--executable-sha256"]
            or request.loopback_address != LOOPBACK_ADDRESS
            or request.loopback_port != LOOPBACK_PORT
        ):
            return _EXIT_REQUEST_BINDING
        if not _validate_worker_claim(
            attempt_directory=args["--attempt-directory"],
            attempt_id=request.attempt_id,
            expected_source_head=request.expected_source_head,
            expected_source_tree=request.expected_source_tree,
            source_certification_run_id=request.source_certification_run_id,
            attempt_record_sha256=request.attempt_record_sha256,
            worker_claim_sha256=request.worker_claim_sha256,
            runtime_fingerprint=request.runtime_fingerprint,
            environment_sha256=request.environment_sha256,
            entry_sha256=request.entry_sha256,
            executable_sha256=request.executable_sha256,
            deadline_monotonic_ns=deadline,
        ):
            return _EXIT_WORKER_CLAIM
        try:
            canonical_attempt_dir = str(
                Path(args["--attempt-directory"]).resolve(strict=True)
            )
        except OSError:
            return _EXIT_REQUEST_BINDING
        if args["--attempt-directory"] != canonical_attempt_dir:
            return _EXIT_REQUEST_BINDING
        endpoint = f"http://{LOOPBACK_ADDRESS}:{LOOPBACK_PORT}{LOOPBACK_PATH}"
        if args["--loopback-redirect-uri"] != endpoint:
            return _EXIT_REQUEST_BINDING
        _require_remaining(deadline)
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
            try:
                listener.bind((LOOPBACK_ADDRESS, LOOPBACK_PORT))
                listener.listen(1)
            except OSError:
                return _EXIT_LISTENER_BIND
            try:
                listener.settimeout(_remaining_ms(deadline) / 1000)
                connection, peer = listener.accept()
                with connection:
                    if peer[0] != LOOPBACK_ADDRESS:
                        return _EXIT_HANDSHAKE
                    connection.settimeout(_remaining_ms(deadline) / 1000)
                    received = bytearray()
                    while True:
                        chunk = connection.recv(256)
                        if not chunk:
                            break
                        received.extend(chunk)
                        if len(received) > len(_HANDSHAKE):
                            return _EXIT_HANDSHAKE
                    if bytes(received) != _HANDSHAKE:
                        return _EXIT_HANDSHAKE
            except _EntryError as exc:
                return exc.exit_code
            except TimeoutError:
                return _EXIT_DEADLINE_EXPIRED
            except Exception:
                if _is_deadline_expired(deadline):
                    return _EXIT_DEADLINE_EXPIRED
                return _EXIT_HANDSHAKE
        _require_remaining(deadline)
        try:
            reply = SyntheticNativeWorkerReply(
                attempt_id=request.attempt_id,
                expected_source_head=request.expected_source_head,
                expected_source_tree=request.expected_source_tree,
                source_certification_run_id=request.source_certification_run_id,
                attempt_record_sha256=request.attempt_record_sha256,
                worker_claim_sha256=request.worker_claim_sha256,
                runtime_fingerprint=request.runtime_fingerprint,
                environment_sha256=request.environment_sha256,
                process_id=os.getpid(),
                accepted_loopback_peer=True,
            )
            _write_one_frame(
                args["--reply-handle"],
                encode_synthetic_native_reply(reply),
                4096,
                deadline,
            )
        except _EntryError as exc:
            return exc.exit_code
        except Exception:
            if _is_deadline_expired(deadline):
                return _EXIT_DEADLINE_EXPIRED
            return _EXIT_REPLY_PUBLICATION
        return 0
    except _EntryError as exc:
        return exc.exit_code
    except Exception:
        return _EXIT_UNEXPECTED


def _validate_worker_claim(
    *,
    attempt_directory: str,
    attempt_id: str,
    expected_source_head: str,
    expected_source_tree: str,
    source_certification_run_id: int,
    attempt_record_sha256: str,
    worker_claim_sha256: str,
    runtime_fingerprint: str,
    environment_sha256: str,
    entry_sha256: str,
    executable_sha256: str,
    deadline_monotonic_ns: int,
) -> bool:
    """Validate only local one-shot records; never import provider code."""
    try:
        directory = Path(attempt_directory)
        if directory.is_symlink() or not directory.is_dir():
            return False
        record_path = directory / "attempt.json"
        claim_path = directory / "worker-claim.json"
        if record_path.is_symlink() or claim_path.is_symlink():
            return False
        record_raw = record_path.read_bytes()
        claim_raw = claim_path.read_bytes()
        if len(record_raw) > 16_384 or len(claim_raw) > 16_384:
            return False
        if (
            hashlib.sha256(record_raw).hexdigest() != attempt_record_sha256
            or hashlib.sha256(claim_raw).hexdigest() != worker_claim_sha256
        ):
            return False
        record = json.loads(record_raw.decode("ascii"))
        claim = json.loads(claim_raw.decode("ascii"))
        return (
            type(record) is dict
            and record.get("schema")
            == "arch152-pm-operational-native-synthetic-reservation/v1"
            and record.get("attempt_id") == attempt_id
            and record.get("expected_source_head") == expected_source_head
            and record.get("expected_source_tree") == expected_source_tree
            and record.get("consumption") == "CONSUMED_ON_RESERVATION"
            and claim
            == {
                "schema": "arch152-pm-operational-native-synthetic-worker-claim/v1",
                "attempt_id": attempt_id,
                "expected_source_head": expected_source_head,
                "expected_source_tree": expected_source_tree,
                "source_certification_run_id": source_certification_run_id,
                "attempt_record_sha256": attempt_record_sha256,
                "runtime_fingerprint": runtime_fingerprint,
                "environment_sha256": environment_sha256,
                "entry_sha256": entry_sha256,
                "executable_sha256": executable_sha256,
                "deadline_monotonic_ns": deadline_monotonic_ns,
                "loopback_address": "127.0.0.1",
                "loopback_port": 18765,
                "consumption": "CONSUMED_ON_CLAIM",
            }
        )
    except (OSError, UnicodeError, ValueError, TypeError):
        return False


def _parse(argv: list[str]) -> dict[str, object]:
    if type(argv) is not list:
        raise _EntryError("arguments rejected", exit_code=_EXIT_ARGUMENT_OR_RUNTIME)
    parsed: dict[str, object] = {}
    roots: list[str] = []
    index = 0
    while index < len(argv):
        key = argv[index]
        if key not in _ARGUMENTS or index + 1 >= len(argv):
            raise _EntryError("arguments rejected", exit_code=_EXIT_ARGUMENT_OR_RUNTIME)
        value = argv[index + 1]
        if type(value) is not str or not value or "\x00" in value:
            raise _EntryError(
                "argument value rejected", exit_code=_EXIT_ARGUMENT_OR_RUNTIME
            )
        if key == "--trusted-import-root":
            roots.append(value)
        elif key in parsed:
            raise _EntryError(
                "duplicate argument rejected", exit_code=_EXIT_ARGUMENT_OR_RUNTIME
            )
        else:
            parsed[key] = value
        index += 2
    if set(parsed) != _REQUIRED or not roots:
        raise _EntryError(
            "required arguments rejected", exit_code=_EXIT_ARGUMENT_OR_RUNTIME
        )
    parsed["--trusted-import-roots"] = tuple(roots)
    try:
        for key in ("--request-handle", "--reply-handle", "--deadline-monotonic-ns"):
            parsed[key] = int(parsed[key])
    except (TypeError, ValueError):
        raise _EntryError(
            "numeric argument rejected", exit_code=_EXIT_ARGUMENT_OR_RUNTIME
        ) from None
    if (
        parsed["--request-handle"] <= 0
        or parsed["--reply-handle"] <= 0
        or parsed["--request-handle"] == parsed["--reply-handle"]
        or parsed["--deadline-monotonic-ns"] <= 0
    ):
        raise _EntryError(
            "handle or deadline rejected", exit_code=_EXIT_ARGUMENT_OR_RUNTIME
        )
    return parsed


def _validate_runtime(args: dict[str, object]) -> tuple[str, ...]:
    roots_arg = args["--trusted-import-roots"]
    if type(roots_arg) is not tuple:
        raise _EntryError("import roots rejected", exit_code=_EXIT_ARGUMENT_OR_RUNTIME)
    roots = tuple(_canonical_directory(value) for value in roots_arg)
    source = _canonical_directory(args["--source-root"])
    entry = Path(__file__).resolve(strict=True)
    expected_entry = (
        Path(source)
        / "src"
        / "trading_bot"
        / "portfolio_manager"
        / "windows_synthetic_qualification_worker_entry.py"
    ).resolve(strict=True)
    direct = Path(sys.executable).resolve(strict=True)
    base = Path(getattr(sys, "_base_executable", "")).resolve(strict=True)
    launcher = Path(args["--launcher-executable"]).resolve(strict=True)
    if (
        os.name != "nt"
        or entry != expected_entry
        or roots[0] != _canonical_directory(str(Path(source) / "src"))
        or len({os.path.normcase(value) for value in roots}) != len(roots)
        or direct != base
        or _sha256_file(entry) != args["--entry-sha256"]
        or _sha256_file(direct) != args["--executable-sha256"]
        or ".".join(str(value) for value in sys.version_info[:3])
        != args["--python-version"]
        or _environment_sha256(os.environ) != args["--environment-sha256"]
    ):
        raise _EntryError(
            "worker runtime identity rejected", exit_code=_EXIT_ARGUMENT_OR_RUNTIME
        )
    runtime_material = {
        "direct_executable": os.path.normcase(str(direct)),
        "launcher_executable": os.path.normcase(str(launcher)),
        "executable_sha256": args["--executable-sha256"],
        "python_version": args["--python-version"],
        "source_root": os.path.normcase(source),
        "trusted_import_roots": [os.path.normcase(value) for value in roots],
    }
    base_fingerprint = hashlib.sha256(_json_bytes(runtime_material)).hexdigest()
    runtime_fingerprint = hashlib.sha256(
        _json_bytes(
            {
                "base_runtime_fingerprint": base_fingerprint,
                "environment_sha256": args["--environment-sha256"],
            }
        )
    ).hexdigest()
    if runtime_fingerprint != args["--runtime-fingerprint"]:
        raise _EntryError(
            "worker runtime fingerprint mismatch", exit_code=_EXIT_ARGUMENT_OR_RUNTIME
        )
    if any(
        key.upper() in {"PATH", "PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV"}
        for key in os.environ
    ):
        raise _EntryError(
            "inherited import or executable path environment rejected",
            exit_code=_EXIT_ARGUMENT_OR_RUNTIME,
        )
    return roots


def _canonical_directory(value: object) -> str:
    if type(value) is not str or not Path(value).is_absolute():
        raise _EntryError("directory rejected", exit_code=_EXIT_ARGUMENT_OR_RUNTIME)
    path = Path(value)
    if path.is_symlink() or not path.is_dir():
        raise _EntryError("directory rejected", exit_code=_EXIT_ARGUMENT_OR_RUNTIME)
    return str(path.resolve(strict=True))


def _sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        while chunk := stream.read(1_048_576):
            digest.update(chunk)
    return digest.hexdigest()


def _environment_sha256(environment: object) -> str:
    if not isinstance(environment, dict):
        environment = dict(environment)
    normalized = sorted(
        ((str(key).casefold(), str(value)) for key, value in environment.items()),
        key=lambda item: item[0],
    )
    return hashlib.sha256(_json_bytes({"variables": normalized})).hexdigest()


def _json_bytes(value: object) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("ascii")


def _is_deadline_expired(deadline_ns: int) -> bool:
    return deadline_ns - time.monotonic_ns() <= 0


def _remaining_ms(deadline_ns: int) -> int:
    remaining = deadline_ns - time.monotonic_ns()
    if remaining <= 0:
        raise _EntryError("worker deadline expired", exit_code=_EXIT_DEADLINE_EXPIRED)
    return max(1, min(0xFFFFFFFE, (remaining + 999_999) // 1_000_000))


def _require_remaining(deadline_ns: int) -> None:
    _remaining_ms(deadline_ns)


if __name__ == "__main__":
    raise SystemExit(main())
