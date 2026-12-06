"""Private, one-shot bootstrap for the contained PM metadata worker.

The module is inert when imported.  The Windows parent launches it by absolute
interpreter and script paths with a two-handle inheritance allowlist.
"""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Final

_ARGUMENTS: Final = {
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
}
_FLAG_ARGUMENTS: Final = {"--no-loopback-listener", "--stage2-metadata-operation"}
_REQUIRED_ARGUMENTS = _ARGUMENTS - {"--trusted-import-root", "--loopback-redirect-uri"}
_CHILD_IO_QUARANTINE: list[tuple[object, ...]] = []
_STAGE2_ALLOWED_THIRD_PARTY: Final = frozenset(
    {
        "_cffi_backend",
        "_win32sysloader",
        "annotated_types",
        "anyio",
        "click",
        "cryptography",
        "h11",
        "httpcore2",
        "httpx2",
        "idna",
        "jsonschema",
        "jsonschema_specifications",
        "jwt",
        "mcp",
        "mcp_types",
        "opentelemetry",
        "pydantic",
        "pydantic_core",
        "python_multipart",
        "pywin32_system32",
        "pywintypes",
        "referencing",
        "rpds",
        "sse_starlette",
        "starlette",
        "truststore",
        "typing_extensions",
        "typing_inspection",
        "tzdata",
        "uvicorn",
        "win32api",
        "win32con",
        "win32file",
        "win32job",
        "win32process",
    }
)


class _WorkerEntryError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class _ValidatedRuntimeIdentity:
    source_root: str
    trusted_import_roots: tuple[str, ...]
    runtime_fingerprint: str
    entry_sha256: str
    executable_sha256: str


def build_stage2_metadata_worker_operation(
    *,
    storage_factory=None,
    session_opener=None,
    last_written_reader=None,
    now_utc=None,
    monotonic_ns=time.monotonic_ns,
):
    """Build the reservation-bound Stage 2 callback-free metadata operation.

    Connects reviewed WindowsOAuthStorage -> Stage2TokenOnlyAuth (refresh
    disabled) -> open_guarded_robinhood_client -> run_pm2a_metadata_worker_operation
    in callback-free mode (loopback_redirect_uri=None).
    """

    def _operation(reservation, deadline_monotonic_ns, source_witness):
        from trading_bot.portfolio_manager.metadata_observation import (
            run_pm2a_metadata_worker_operation,
        )
        from trading_bot.portfolio_manager.windows_metadata_transport import (
            MetadataCredentialRejected,
            Stage2TokenOnlyAuth,
            open_guarded_robinhood_client,
        )
        from trading_bot.robinhood_mcp.windows_oauth import (
            WindowsOAuthStorage,
            WindowsOAuthStorageError,
        )

        def _oauth_factory():
            try:
                storage = (
                    WindowsOAuthStorage()
                    if storage_factory is None
                    else storage_factory()
                )
            except (WindowsOAuthStorageError, OSError):
                raise MetadataCredentialRejected(
                    "stage 2 credential store unavailable"
                ) from None
            return Stage2TokenOnlyAuth(
                storage,
                last_written_reader=last_written_reader,
                now_utc=now_utc,
            )

        opener = (
            open_guarded_robinhood_client if session_opener is None else session_opener
        )
        return run_pm2a_metadata_worker_operation(
            reservation,
            deadline_monotonic_ns,
            loopback_redirect_uri=None,
            source_witness=source_witness,
            oauth_factory=_oauth_factory,
            session_opener=opener,
            monotonic_ns=monotonic_ns,
        )

    return _operation


def main(argv: list[str] | None = None) -> int:
    try:
        args = _parse_arguments(sys.argv[1:] if argv is None else argv)
        identity = _validate_runtime(args)
        sys.path[:] = list(identity.trusted_import_roots)
        operation = None
        if args.get("--stage2-metadata-operation") is True:
            if args.get("--loopback-redirect-uri") is not None:
                return 2
            install_stage2_import_closure_guard(identity.trusted_import_roots)
            operation = build_stage2_metadata_worker_operation()
        return _run_worker(args, runtime_identity=identity, operation=operation)
    except Exception:
        return 2


def _parse_arguments(argv: list[str]) -> dict[str, object]:
    if type(argv) is not list or len(argv) < len(_REQUIRED_ARGUMENTS) * 2 + 1:
        raise _WorkerEntryError("worker arguments rejected")
    parsed: dict[str, object] = {}
    roots: list[str] = []
    no_listener = False
    stage2_operation = False
    index = 0
    while index < len(argv):
        key = argv[index]
        if key in _FLAG_ARGUMENTS:
            if key == "--no-loopback-listener":
                if no_listener:
                    raise _WorkerEntryError("duplicate worker argument")
                no_listener = True
            elif key == "--stage2-metadata-operation":
                if stage2_operation:
                    raise _WorkerEntryError("duplicate worker argument")
                stage2_operation = True
            index += 1
            continue
        if key not in _ARGUMENTS or index + 1 >= len(argv):
            raise _WorkerEntryError("worker arguments rejected")
        value = argv[index + 1]
        if type(value) is not str or not value or "\x00" in value:
            raise _WorkerEntryError("worker arguments rejected")
        if key == "--trusted-import-root":
            roots.append(value)
        elif key in parsed:
            raise _WorkerEntryError("duplicate worker argument")
        else:
            parsed[key] = value
        index += 2
    has_redirect = "--loopback-redirect-uri" in parsed
    if has_redirect == no_listener:
        raise _WorkerEntryError("loopback listener mode ambiguous")
    if stage2_operation and not no_listener:
        raise _WorkerEntryError(
            "stage 2 metadata operation requires callback-free mode"
        )
    expected_keys = (
        _REQUIRED_ARGUMENTS | {"--loopback-redirect-uri"}
        if has_redirect
        else _REQUIRED_ARGUMENTS
    )
    if set(parsed) != expected_keys or not roots:
        raise _WorkerEntryError("worker arguments incomplete")
    if no_listener:
        parsed["--loopback-redirect-uri"] = None
    parsed["--stage2-metadata-operation"] = stage2_operation
    try:
        request_handle = int(parsed["--request-handle"])
        reply_handle = int(parsed["--reply-handle"])
        deadline = int(parsed["--deadline-monotonic-ns"])
    except (TypeError, ValueError):
        raise _WorkerEntryError("worker numeric argument rejected") from None
    if (
        request_handle <= 0
        or reply_handle <= 0
        or request_handle == reply_handle
        or deadline <= 0
    ):
        raise _WorkerEntryError("worker handle or deadline rejected")
    parsed["--request-handle"] = request_handle
    parsed["--reply-handle"] = reply_handle
    parsed["--deadline-monotonic-ns"] = deadline
    parsed["--trusted-import-roots"] = tuple(roots)
    return parsed


def install_stage2_import_closure_guard(
    trusted_import_roots: tuple[str, ...],
) -> object:
    """Restrict third-party imports to the reviewed Stage 2 dependency closure
    and verify resolved module origins remain inside trusted roots.

    Also registers pywin32_system32 via os.add_dll_directory when present inside
    a trusted site-packages root so pywintypes loads under python -I -S -B.
    """
    import importlib.abc
    import importlib.machinery

    canonical_roots: list[str] = []
    site_roots: list[Path] = []
    for root in trusted_import_roots:
        p = Path(root)
        resolved = str(p.resolve(strict=True))
        canonical_roots.append(os.path.normcase(resolved))
        if p.name.casefold() == "site-packages" or (p / "pywin32_system32").is_dir():
            dll_dir = p / "pywin32_system32"
            if (
                dll_dir.is_dir()
                and not dll_dir.is_symlink()
                and hasattr(os, "add_dll_directory")
            ):
                resolved_dll = str(dll_dir.resolve(strict=True))
                os.add_dll_directory(resolved_dll)
                canonical_roots.append(os.path.normcase(resolved_dll))
            site_roots.append(p)
        elif p.name.casefold() in {"win32", "lib"} and p.parent.name.casefold() in {
            "site-packages",
            "win32",
        }:
            site_roots.append(p)

    def _within_trusted_roots(raw_path: str) -> bool:
        try:
            resolved = os.path.normcase(str(Path(raw_path).resolve(strict=True)))
        except OSError:
            return False
        for root_norm in canonical_roots:
            if resolved == root_norm or resolved.startswith(root_norm + os.sep):
                return True
        return False

    class _Stage2ClosureGuard(importlib.abc.MetaPathFinder):
        def __init__(self) -> None:
            self._active: set[str] = set()
            self.verified_origins: dict[str, str] = {}

        def find_spec(self, fullname: str, path, target=None):
            del target
            if fullname in self._active:
                return None
            top = fullname.split(".", 1)[0]
            allowed = (
                top in sys.stdlib_module_names
                or top == "trading_bot"
                or top in _STAGE2_ALLOWED_THIRD_PARTY
            )
            if not allowed:
                for sp in site_roots:
                    if (
                        (sp / top).exists()
                        or (sp / f"{top}.py").exists()
                        or any(sp.glob(f"{top}.*.pyd"))
                        or (sp / f"{top}.pyd").exists()
                    ):
                        raise ModuleNotFoundError(
                            f"blocked non-allowlisted third-party module: {top}",
                            name=fullname,
                        )
                raise ModuleNotFoundError(
                    f"blocked non-allowlisted module outside Stage 2 closure: {top}",
                    name=fullname,
                )
            self._active.add(fullname)
            try:
                spec = importlib.machinery.PathFinder.find_spec(fullname, path)
            finally:
                self._active.discard(fullname)
            if spec is None:
                return None
            origin = getattr(spec, "origin", None)
            if isinstance(origin, str) and origin not in {"built-in", "frozen"}:
                if not _within_trusted_roots(origin):
                    raise ImportError(
                        f"module origin outside trusted Stage 2 roots: {fullname}"
                    )
                self.verified_origins[fullname] = os.path.normcase(
                    str(Path(origin).resolve(strict=True))
                )
            locations = getattr(spec, "submodule_search_locations", None)
            if locations is not None:
                for loc in locations:
                    if not _within_trusted_roots(str(loc)):
                        raise ImportError(
                            "package location outside trusted Stage 2 roots: "
                            f"{fullname}"
                        )
            return spec

    guard = _Stage2ClosureGuard()
    sys.meta_path.insert(0, guard)
    return guard


def _validate_runtime(args: dict[str, object]) -> _ValidatedRuntimeIdentity:
    roots_value = args["--trusted-import-roots"]
    assert type(roots_value) is tuple
    roots = tuple(_canonical_directory(value) for value in roots_value)
    normalized_roots = tuple(os.path.normcase(value) for value in roots)
    source_root = _canonical_directory(args["--source-root"])
    expected_entry = (
        Path(source_root)
        / "src"
        / "trading_bot"
        / "portfolio_manager"
        / "windows_metadata_worker_entry.py"
    ).resolve(strict=True)
    actual_entry = Path(__file__).resolve(strict=True)
    if (
        expected_entry != actual_entry
        or roots[0] != _canonical_directory(str(Path(source_root) / "src"))
        or len(set(normalized_roots)) != len(roots)
        or os.path.normcase(str(actual_entry.parents[3]))
        != os.path.normcase(source_root)
    ):
        raise _WorkerEntryError("worker source identity rejected")
    if (
        _sha256_file(actual_entry) != args["--entry-sha256"]
        or not Path(sys.executable).is_absolute()
        or os.path.normcase(str(Path(sys.executable).resolve(strict=True)))
        != os.path.normcase(str(Path(sys._base_executable).resolve(strict=True)))
        or _sha256_file(Path(sys.executable)) != args["--executable-sha256"]
        or ".".join(str(value) for value in sys.version_info[:3])
        != args["--python-version"]
    ):
        raise _WorkerEntryError("worker interpreter identity rejected")
    identity_material = {
        "direct_executable": os.path.normcase(
            str(Path(sys.executable).resolve(strict=True))
        ),
        "launcher_executable": os.path.normcase(
            str(Path(args["--launcher-executable"]).resolve(strict=True))
        ),
        "executable_sha256": args["--executable-sha256"],
        "python_version": args["--python-version"],
        "source_root": os.path.normcase(source_root),
        "trusted_import_roots": [os.path.normcase(path) for path in roots],
    }
    fingerprint = hashlib.sha256(
        (
            json.dumps(
                identity_material,
                ensure_ascii=True,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            )
        ).encode("ascii")
    ).hexdigest()
    if fingerprint != args["--runtime-fingerprint"]:
        raise _WorkerEntryError("worker runtime fingerprint rejected")
    return _ValidatedRuntimeIdentity(
        source_root=source_root,
        trusted_import_roots=roots,
        runtime_fingerprint=fingerprint,
        entry_sha256=_sha256_file(actual_entry),
        executable_sha256=args["--executable-sha256"],
    )


def _run_worker(
    args: dict[str, object],
    *,
    runtime_identity: _ValidatedRuntimeIdentity | None = None,
    operation=None,
    read_frame=None,
    write_frame=None,
    monotonic_ns=time.monotonic_ns,
) -> int:
    # The private bootstrap intentionally has no production OAuth/provider
    # composition. Without an explicitly supplied operation it exits before
    # touching the inherited handles, credential store, or network.
    if not callable(operation):
        return 2
    if (
        os.name != "nt"
        or type(runtime_identity) is not _ValidatedRuntimeIdentity
        or not callable(monotonic_ns)
    ):
        return 2
    if read_frame is None:
        read_frame = _read_single_frame
    if write_frame is None:
        write_frame = _write_one_frame
    if not callable(read_frame) or not callable(write_frame):
        return 2
    from trading_bot.portfolio_manager.windows_metadata_worker import (
        _execute_metadata_worker_request_from_parent_witness,
        decode_metadata_worker_request,
        encode_metadata_worker_reply,
    )

    deadline = args["--deadline-monotonic-ns"]
    request_handle = args["--request-handle"]
    reply_handle = args["--reply-handle"]
    raw_request = read_frame(request_handle, 4096, deadline)
    request = decode_metadata_worker_request(raw_request)
    if (
        request.deadline_monotonic_ns != deadline
        or request.loopback_redirect_uri != args["--loopback-redirect-uri"]
    ):
        raise _WorkerEntryError("parent request identity rejected")
    reply = _execute_metadata_worker_request_from_parent_witness(
        request,
        operation=operation,
        monotonic_ns=monotonic_ns,
        source_root=runtime_identity.source_root,
        runtime_fingerprint=runtime_identity.runtime_fingerprint,
        entry_sha256=runtime_identity.entry_sha256,
        executable_sha256=runtime_identity.executable_sha256,
    )
    if reply is None:
        return 2
    payload = encode_metadata_worker_reply(reply)
    write_frame(reply_handle, payload, 16_384, deadline)
    return 0


def _read_single_frame(handle: int, max_bytes: int, deadline_ns: int) -> bytes:
    frame = bytearray()
    saw_newline = False
    while True:
        capacity = 1 if saw_newline else min(1024, max_bytes + 1 - len(frame))
        chunk = _transfer(handle, capacity, None, deadline_ns)
        if not chunk:
            if not saw_newline:
                raise _WorkerEntryError("request frame ended early")
            return bytes(frame)
        frame.extend(chunk)
        if len(frame) > max_bytes:
            raise _WorkerEntryError("request frame exceeded its bound")
        if b"\n" in frame:
            if frame.count(b"\n") != 1 or not frame.endswith(b"\n"):
                raise _WorkerEntryError("request trailing frame rejected")
            saw_newline = True


def _write_one_frame(
    handle: int, payload: bytes, max_bytes: int, deadline_ns: int
) -> None:
    if (
        type(payload) is not bytes
        or not payload.endswith(b"\n")
        or len(payload) > max_bytes
    ):
        raise _WorkerEntryError("reply frame rejected")
    count = _transfer(handle, len(payload), payload, deadline_ns)
    if count != len(payload):
        raise _WorkerEntryError("reply write incomplete")


def _transfer(
    handle: int, size: int, payload: bytes | None, deadline_ns: int
) -> bytes | int:
    if type(handle) is not int or handle <= 0 or size <= 0:
        raise _WorkerEntryError("pipe transfer arguments rejected")
    from ctypes import wintypes

    class OVERLAPPED(ctypes.Structure):
        _fields_ = [
            ("Internal", ctypes.c_size_t),
            ("InternalHigh", ctypes.c_size_t),
            ("Offset", wintypes.DWORD),
            ("OffsetHigh", wintypes.DWORD),
            ("hEvent", wintypes.HANDLE),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateEventW.argtypes = [
        wintypes.LPVOID,
        wintypes.BOOL,
        wintypes.BOOL,
        wintypes.LPCWSTR,
    ]
    kernel32.CreateEventW.restype = wintypes.HANDLE
    kernel32.ReadFile.argtypes = [
        wintypes.HANDLE,
        wintypes.LPVOID,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(OVERLAPPED),
    ]
    kernel32.ReadFile.restype = wintypes.BOOL
    kernel32.WriteFile.argtypes = kernel32.ReadFile.argtypes
    kernel32.WriteFile.restype = wintypes.BOOL
    kernel32.GetOverlappedResult.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(OVERLAPPED),
        ctypes.POINTER(wintypes.DWORD),
        wintypes.BOOL,
    ]
    kernel32.GetOverlappedResult.restype = wintypes.BOOL
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.CancelIoEx.argtypes = [wintypes.HANDLE, ctypes.POINTER(OVERLAPPED)]
    kernel32.CancelIoEx.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    event = kernel32.CreateEventW(None, True, False, None)
    if not event:
        raise _WorkerEntryError("pipe event unavailable")
    overlapped = OVERLAPPED()
    overlapped.hEvent = event
    if payload is None:
        buffer = ctypes.create_string_buffer(size)
    else:
        buffer = ctypes.create_string_buffer(len(payload))
        buffer.raw = payload
    transferred = wintypes.DWORD()
    if payload is None:
        started = kernel32.ReadFile(
            wintypes.HANDLE(handle),
            buffer,
            size,
            ctypes.byref(transferred),
            ctypes.byref(overlapped),
        )
    else:
        started = kernel32.WriteFile(
            wintypes.HANDLE(handle),
            buffer,
            size,
            ctypes.byref(transferred),
            ctypes.byref(overlapped),
        )
    error = ctypes.get_last_error() if not started else 0
    if not started and error != 997:
        kernel32.CloseHandle(event)
        if error == 109 and payload is None:
            return b""
        raise _WorkerEntryError("pipe transfer did not start")
    if not started:
        remaining_ms = _remaining_ms(deadline_ns)
        if remaining_ms <= 0 or kernel32.WaitForSingleObject(event, remaining_ms) != 0:
            kernel32.CancelIoEx(wintypes.HANDLE(handle), ctypes.byref(overlapped))
            _CHILD_IO_QUARANTINE.append(
                (kernel32, handle, event, overlapped, buffer, payload)
            )
            os._exit(2)
        if not kernel32.GetOverlappedResult(
            wintypes.HANDLE(handle),
            ctypes.byref(overlapped),
            ctypes.byref(transferred),
            False,
        ):
            error = ctypes.get_last_error()
            kernel32.CloseHandle(event)
            if error == 109 and payload is None:
                return b""
            raise _WorkerEntryError("pipe transfer completion failed")
    count = int(transferred.value)
    kernel32.CloseHandle(event)
    if count > size:
        raise _WorkerEntryError("pipe transfer count rejected")
    return bytes(buffer.raw[:count]) if payload is None else count


def _remaining_ms(deadline_ns: int) -> int:
    remaining = deadline_ns - time.monotonic_ns()
    if remaining <= 0:
        return 0
    return max(1, min(0xFFFFFFFE, (remaining + 999_999) // 1_000_000))


def _canonical_directory(value: object) -> str:
    if type(value) is not str or not Path(value).is_absolute():
        raise _WorkerEntryError("worker directory rejected")
    path = Path(value)
    if path.is_symlink() or not path.is_dir():
        raise _WorkerEntryError("worker directory rejected")
    return str(path.resolve(strict=True))


def _sha256_file(value: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(value).open("rb") as stream:
        while chunk := stream.read(1_048_576):
            digest.update(chunk)
    return digest.hexdigest()


if __name__ == "__main__":
    raise SystemExit(main())
