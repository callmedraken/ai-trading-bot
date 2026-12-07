"""Concrete Win32 containment for one source-bound PM metadata worker.

The adapter is not bound to the application. Tests inject a fake Win32 call
surface and never create a process, access credentials, or contact a provider.
"""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import re
import socket
import struct
import sys
import threading
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Protocol

from trading_bot.portfolio_manager.qualification_attempt import (
    PM2AMetadataAttemptReservation,
    PM2AMetadataLoopbackCleanupStatus,
    PMAccountScopeAttemptReservation,
    PMOperationalNativeSyntheticReservation,
    pm2a_metadata_source_is_current,
    pm_account_scope_source_is_current,
    pm_operational_native_synthetic_source_is_current,
    validate_pm_operational_native_synthetic_worker_claim,
)
from trading_bot.portfolio_manager.synthetic_native_qualification_protocol import (
    SyntheticLoopbackEndpoint,
    SyntheticNativeWorkerReply,
    decode_synthetic_native_reply,
    decode_synthetic_native_request,
)
from trading_bot.portfolio_manager.windows_metadata_transport import LoopbackEndpoint
from trading_bot.portfolio_manager.windows_metadata_worker import (
    MAX_REPLY_FRAME_BYTES,
    MAX_REQUEST_FRAME_BYTES,
    MetadataWorkerReply,
    decode_account_scope_worker_reply,
    decode_account_scope_worker_request,
    decode_metadata_worker_reply,
    decode_metadata_worker_request,
)

CREATE_SUSPENDED = 0x00000004
CREATE_UNICODE_ENVIRONMENT = 0x00000400
EXTENDED_STARTUPINFO_PRESENT = 0x00080000
CREATE_NO_WINDOW = 0x08000000
CREATE_PROCESS_FLAGS = (
    CREATE_SUSPENDED
    | CREATE_UNICODE_ENVIRONMENT
    | EXTENDED_STARTUPINFO_PRESENT
    | CREATE_NO_WINDOW
)
JOB_OBJECT_LIMIT_ACTIVE_PROCESS = 0x00000008
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
PROC_THREAD_ATTRIBUTE_HANDLE_LIST = 0x00020002
_CLEANUP_WAIT_TIMEOUT_MS = 5_000
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")


class _NativeResourceKind(StrEnum):
    HANDLE = "HANDLE"
    PIPE = "PIPE"
    PROCESS = "PROCESS"
    PRIMARY_THREAD = "PRIMARY_THREAD"


class _ProcessTerminationState(StrEnum):
    NOT_ATTEMPTED = "NOT_ATTEMPTED"
    FAILED = "FAILED"
    REQUESTED = "REQUESTED"
    AMBIGUOUS = "AMBIGUOUS"


@dataclass(slots=True, eq=False)
class _NativeProcessOwnership:
    process_handle: int | None
    process_id: int | None
    exit_confirmed: bool = False
    termination_state: _ProcessTerminationState = _ProcessTerminationState.NOT_ATTEMPTED
    primary_thread_handle: int | None = None
    process_handle_released: bool = False
    primary_thread_handle_released: bool = False


@dataclass(slots=True, eq=False)
class _RetainedNativeResource:
    api: object
    handle: int
    kind: _NativeResourceKind
    process: _NativeProcessOwnership | None = None
    release_uncertain: bool = False


@dataclass(slots=True, eq=False)
class _PendingNativeIO:
    owner: object
    operation: tuple[object, ...]
    close_requested: bool = False
    event_closed: bool = False
    handle_closed: bool = False
    event_release_uncertain: bool = False
    handle_release_uncertain: bool = False


_PENDING_IO_LOCK = threading.RLock()
_PENDING_IO: list[_PendingNativeIO] = []
_RETAINED_NATIVE_HANDLES: list[_RetainedNativeResource] = []


_POST_EXIT_IO_DRAIN_MS = 1_000
_WAIT_OBJECT_0 = 0x00000000
_WAIT_OBJECT_1 = 0x00000001
_WAIT_TIMEOUT = 0x00000102
_WAIT_FAILED = 0xFFFFFFFF

NATIVE_FAILURE_STAGES = frozenset(
    {
        "REPLY_READ_INIT_FAILED",
        "REPLY_IO_WAIT_FAILED",
        "PROCESS_EXIT_BEFORE_COMPLETE_REPLY",
        "REPLY_COMPLETION_FAILED",
        "REPLY_FRAME_VALIDATION_FAILED",
        "REPLY_DECODE_FAILED",
        "REPLY_IDENTITY_MISMATCH",
    }
)


class WindowsMetadataNativeError(RuntimeError):
    """A contained Win32 operation failed or became ambiguous."""

    def __init__(
        self,
        message: str,
        *,
        failure_stage: str | None = None,
        failure_operation: str | None = None,
        win32_error: int | None = None,
        wait_result: int | None = None,
    ) -> None:
        super().__init__(message)
        self.failure_stage = failure_stage
        self.failure_operation = failure_operation
        self.win32_error = win32_error
        self.wait_result = wait_result


@dataclass(frozen=True, slots=True)
class NativePipePair:
    parent_handle: int
    worker_handle: int


@dataclass(frozen=True, slots=True)
class NativeProcess:
    process_id: int
    process_handle: int
    primary_thread_handle: int


@dataclass(frozen=True, slots=True)
class NativeTcpRow:
    local_address: str
    local_port: int
    process_id: int
    state: int


@dataclass(frozen=True, slots=True)
class WindowsPythonRuntimeIdentity:
    """Direct interpreter and explicit import-root identity for a worker."""

    direct_executable: str
    launcher_executable: str
    executable_sha256: str
    python_version: str
    source_root: str
    trusted_import_roots: tuple[str, ...]

    @classmethod
    def from_current_process(
        cls,
        *,
        source_root: str,
        trusted_import_roots: Sequence[str],
    ) -> WindowsPythonRuntimeIdentity:
        direct = getattr(sys, "_base_executable", None)
        launcher = sys.executable
        if (
            type(direct) is not str
            or not Path(direct).is_absolute()
            or type(launcher) is not str
            or not Path(launcher).is_absolute()
        ):
            raise WindowsMetadataNativeError("Python executable identity rejected")
        direct_path = _canonical_file(direct)
        launcher_path = _canonical_file(launcher)
        if sys.prefix != sys.base_prefix:
            configured = _pyvenv_executable(Path(sys.prefix) / "pyvenv.cfg")
            if _canonical_file(configured) != direct_path:
                raise WindowsMetadataNativeError("venv direct interpreter rejected")
        elif direct_path != launcher_path:
            raise WindowsMetadataNativeError("base interpreter identity rejected")
        source = _canonical_directory(source_root)
        roots = tuple(_canonical_directory(path) for path in trusted_import_roots)
        expected_source_root = _canonical_directory(str(Path(source) / "src"))
        normalized = tuple(os.path.normcase(path) for path in roots)
        if (
            not roots
            or roots[0] != expected_source_root
            or len(set(normalized)) != len(roots)
        ):
            raise WindowsMetadataNativeError("trusted import roots rejected")
        return cls(
            direct_executable=direct_path,
            launcher_executable=launcher_path,
            executable_sha256=_sha256_file(direct_path),
            python_version=".".join(str(value) for value in sys.version_info[:3]),
            source_root=source,
            trusted_import_roots=roots,
        )

    @property
    def fingerprint(self) -> str:
        material = {
            "direct_executable": os.path.normcase(self.direct_executable),
            "launcher_executable": os.path.normcase(self.launcher_executable),
            "executable_sha256": self.executable_sha256,
            "python_version": self.python_version,
            "source_root": os.path.normcase(self.source_root),
            "trusted_import_roots": [
                os.path.normcase(path) for path in self.trusted_import_roots
            ],
        }
        return hashlib.sha256(_canonical_json(material)).hexdigest()


class Win32MetadataCalls(Protocol):
    """Low-level API seam used by fake-only native lifecycle tests."""

    def create_job(self) -> int: ...

    def set_job_limits(self, job_handle: int, *, active_process_limit: int) -> None: ...

    def create_pipe_pair(
        self, *, direction: str, buffer_bytes: int
    ) -> NativePipePair: ...

    def set_handle_inheritable(self, handle: int, *, inheritable: bool) -> None: ...

    def create_suspended_process(
        self,
        *,
        application_name: str,
        arguments: tuple[str, ...],
        environment: Mapping[str, str],
        current_directory: str,
        inherited_handles: tuple[int, int],
    ) -> NativeProcess: ...

    def assign_process_to_job(self, job_handle: int, process_handle: int) -> bool: ...

    def write_overlapped(
        self, handle: int, payload: bytes, *, timeout_ms: int
    ) -> int: ...

    def read_single_frame(
        self,
        handle: int,
        process_handle: int,
        *,
        max_bytes: int,
        timeout_ms: int,
    ) -> bytes: ...

    def resume_thread(self, thread_handle: int) -> int: ...

    def terminate_process(self, process_handle: int) -> None: ...

    def terminate_job(self, job_handle: int) -> None: ...

    def wait_process(self, process_handle: int, *, timeout_ms: int) -> bool: ...

    def get_exit_code(self, process_handle: int) -> int: ...

    def tcp_table_ipv4(self) -> tuple[NativeTcpRow, ...]: ...

    def close_handle(self, handle: int) -> None: ...


@dataclass(slots=True)
class _Job:
    handle: int
    configured: bool = False
    closed: bool = False


@dataclass(slots=True)
class _Worker:
    process: NativeProcess
    job: _Job
    request_writer: int | None
    reply_reader: int | None
    reservation: (
        PM2AMetadataAttemptReservation
        | PMAccountScopeAttemptReservation
        | PMOperationalNativeSyntheticReservation
    )
    request: object | None = None
    request_delivered: bool = False
    assigned: bool = False
    resume_attempts: int = 0
    reply_read: bool = False
    process_signaled: bool = False
    exit_code: int | None = None
    baseline_rows: tuple[NativeTcpRow, ...] | None = None
    active_listener_witness: NativeTcpRow | None = None
    closed: bool = False


STAGE2_ALLOWED_THIRD_PARTY_TOP_LEVEL: frozenset[str] = frozenset(
    {
        "_cffi_backend",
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


def stage2_metadata_trusted_import_roots(
    *,
    source_root: str,
    stdlib_dir: str,
    site_packages_dir: str,
    dlls_dir: str | None = None,
) -> tuple[str, ...]:
    """Build canonical, non-symlink trusted import roots for Stage 2 -I -S -B."""
    src = _canonical_directory(str(Path(source_root) / "src"))
    stdlib = _canonical_directory(stdlib_dir)
    site_packages = _canonical_directory(site_packages_dir)
    win32_dir = _canonical_directory(str(Path(site_packages) / "win32"))
    win32_lib_dir = _canonical_directory(str(Path(site_packages) / "win32" / "lib"))
    # Verify pywin32_system32 exists as a canonical directory for DLL loading.
    _canonical_directory(str(Path(site_packages) / "pywin32_system32"))
    roots: list[str] = [src, stdlib]
    if dlls_dir is not None:
        dlls = _canonical_directory(dlls_dir)
        if os.path.normcase(dlls) != os.path.normcase(stdlib):
            roots.append(dlls)
    roots.extend((site_packages, win32_dir, win32_lib_dir))
    return tuple(roots)


class WindowsMetadataNativeApi:
    """One-attempt ``MetadataWorkerNativeApi`` backed by concrete Win32 calls."""

    def __init__(
        self,
        *,
        reservation: PM2AMetadataAttemptReservation,
        runtime_identity: WindowsPythonRuntimeIdentity,
        loopback_endpoint: LoopbackEndpoint | SyntheticLoopbackEndpoint | None,
        monotonic_ns=time.monotonic_ns,
        win32: Win32MetadataCalls | None = None,
        worker_mode: str = "metadata",
        callback_listener_expected: bool = True,
    ) -> None:
        valid_metadata = (
            worker_mode == "metadata"
            and type(reservation) is PM2AMetadataAttemptReservation
            and (
                (
                    callback_listener_expected is True
                    and type(loopback_endpoint) is LoopbackEndpoint
                )
                or (callback_listener_expected is False and loopback_endpoint is None)
            )
        )
        valid_account_scope = (
            worker_mode == "account-scope"
            and type(reservation) is PMAccountScopeAttemptReservation
            and callback_listener_expected is False
            and loopback_endpoint is None
        )
        valid_synthetic = (
            worker_mode == "operational-synthetic"
            and callback_listener_expected is True
            and type(reservation) is PMOperationalNativeSyntheticReservation
            and type(loopback_endpoint) is SyntheticLoopbackEndpoint
        )
        if (
            not (valid_metadata or valid_account_scope or valid_synthetic)
            or type(runtime_identity) is not WindowsPythonRuntimeIdentity
            or not callable(monotonic_ns)
        ):
            raise TypeError("native metadata dependencies rejected")
        self._reservation = reservation
        self._runtime = runtime_identity
        self._endpoint = loopback_endpoint
        self._callback_listener_expected = callback_listener_expected
        self._worker_mode = worker_mode
        self._monotonic_ns = monotonic_ns
        self._win32 = _CtypesWin32Calls() if win32 is None else win32
        self._controlled_environment_value = (
            _controlled_environment()
            if worker_mode == "operational-synthetic"
            else None
        )
        self._environment_sha256 = (
            _environment_sha256(self._controlled_environment_value)
            if self._controlled_environment_value is not None
            else None
        )
        self._entry_sha256: str | None = None
        self._job: _Job | None = None
        self._worker: _Worker | None = None
        self._used = False

    @property
    def loopback_endpoint(self) -> LoopbackEndpoint | SyntheticLoopbackEndpoint:
        return self._endpoint

    @property
    def synthetic_environment_sha256(self) -> str:
        if self._environment_sha256 is None:
            raise WindowsMetadataNativeError("synthetic worker mode is not selected")
        return self._environment_sha256

    @property
    def synthetic_entry_sha256(self) -> str:
        if self._worker_mode != "operational-synthetic":
            raise WindowsMetadataNativeError("synthetic worker mode is not selected")
        if self._entry_sha256 is None:
            self._entry_sha256 = _sha256_file(
                _private_entry_path(self._runtime.source_root, synthetic=True)
            )
        return self._entry_sha256

    @property
    def synthetic_runtime_fingerprint(self) -> str:
        if self._worker_mode != "operational-synthetic":
            raise WindowsMetadataNativeError("synthetic worker mode is not selected")
        return _synthetic_runtime_fingerprint(
            self._runtime.fingerprint, self.synthetic_environment_sha256
        )

    @property
    def pending_io_resolved(self) -> bool:
        with _PENDING_IO_LOCK:
            return not any(record.owner is self._win32 for record in _PENDING_IO)

    def create_job(self, *, deadline_monotonic_ns: int) -> object | None:
        self._require_deadline(deadline_monotonic_ns)
        if self._used or self._job is not None:
            raise WindowsMetadataNativeError("native attempt is create-once")
        self._used = True
        handle = _require_handle(self._win32.create_job(), "job")
        self._job = _Job(handle)
        try:
            self._require_deadline(deadline_monotonic_ns)
        except WindowsMetadataNativeError:
            self.close_job(self._job)
            raise
        return self._job

    def set_job_limits(
        self,
        job: object,
        *,
        active_process_limit: int,
        kill_on_job_close: bool,
        deadline_monotonic_ns: int,
    ) -> bool:
        self._require_deadline(deadline_monotonic_ns)
        native_job = self._job_for(job)
        if active_process_limit != 1 or kill_on_job_close is not True:
            return False
        self._win32.set_job_limits(
            native_job.handle, active_process_limit=active_process_limit
        )
        native_job.configured = True
        self._require_deadline(deadline_monotonic_ns)
        return True

    def create_suspended_worker(self, *, deadline_monotonic_ns: int) -> object | None:
        self._require_deadline(deadline_monotonic_ns)
        job = self._job
        if job is None or not job.configured or self._worker is not None:
            raise WindowsMetadataNativeError("configured one-process job required")
        reservation = self._reservation
        if self._worker_mode == "operational-synthetic":
            source_current = pm_operational_native_synthetic_source_is_current(
                reservation
            )
        elif self._worker_mode == "account-scope":
            from trading_bot.portfolio_manager.qualification_attempt import (
                _bounded_native_git_io,
            )

            with _bounded_native_git_io(deadline_monotonic_ns, self._monotonic_ns):
                source_current = pm_account_scope_source_is_current(reservation)
        else:
            from trading_bot.portfolio_manager.qualification_attempt import (
                _bounded_native_git_io,
            )

            with _bounded_native_git_io(deadline_monotonic_ns, self._monotonic_ns):
                source_current = pm2a_metadata_source_is_current(reservation)
        self._require_deadline(deadline_monotonic_ns)
        if not source_current or os.path.normcase(
            self._runtime.source_root
        ) != os.path.normcase(str(reservation.source.repository)):
            return None
        entry = (
            _private_entry_path(self._runtime.source_root, synthetic=True)
            if self._worker_mode == "operational-synthetic"
            else _private_entry_path(self._runtime.source_root)
        )
        entry_digest = _sha256_file(entry)
        self._require_deadline(deadline_monotonic_ns)
        request_pipe: NativePipePair | None = None
        reply_pipe: NativePipePair | None = None
        process: NativeProcess | None = None
        owned_handles: set[int] = set()
        try:
            request_pipe = self._win32.create_pipe_pair(
                direction="PARENT_WRITE_WORKER_READ",
                buffer_bytes=MAX_REQUEST_FRAME_BYTES,
            )
            if type(request_pipe) is not NativePipePair:
                raise WindowsMetadataNativeError("request pipe result rejected")
            owned_handles.update(
                (request_pipe.parent_handle, request_pipe.worker_handle)
            )
            reply_pipe = self._win32.create_pipe_pair(
                direction="WORKER_WRITE_PARENT_READ",
                buffer_bytes=MAX_REPLY_FRAME_BYTES,
            )
            if type(reply_pipe) is not NativePipePair:
                raise WindowsMetadataNativeError("reply pipe result rejected")
            owned_handles.update((reply_pipe.parent_handle, reply_pipe.worker_handle))
            pipes = (
                request_pipe.parent_handle,
                request_pipe.worker_handle,
                reply_pipe.parent_handle,
                reply_pipe.worker_handle,
            )
            if len(set(pipes)) != 4:
                raise WindowsMetadataNativeError("pipe handle collision")
            for handle in pipes:
                _require_handle(handle, "pipe")
            self._win32.set_handle_inheritable(
                request_pipe.parent_handle, inheritable=False
            )
            self._win32.set_handle_inheritable(
                reply_pipe.parent_handle, inheritable=False
            )
            self._win32.set_handle_inheritable(
                request_pipe.worker_handle, inheritable=True
            )
            self._win32.set_handle_inheritable(
                reply_pipe.worker_handle, inheritable=True
            )
            if self._endpoint is not None:
                endpoint_args: tuple[str, ...] = (
                    "--loopback-redirect-uri",
                    self._endpoint.redirect_uri,
                )
            elif (
                self._worker_mode == "metadata" and not self._callback_listener_expected
            ):
                endpoint_args = (
                    "--no-loopback-listener",
                    "--stage2-metadata-operation",
                )
            elif self._worker_mode == "account-scope":
                endpoint_args = (
                    "--no-loopback-listener",
                    "--account-scope-operation",
                )
            else:
                endpoint_args = ("--no-loopback-listener",)
            arguments = (
                "-I",
                "-S",
                "-B",
                str(entry),
                "--request-handle",
                str(request_pipe.worker_handle),
                "--reply-handle",
                str(reply_pipe.worker_handle),
                "--source-root",
                self._runtime.source_root,
                "--entry-sha256",
                entry_digest,
                "--executable-sha256",
                self._runtime.executable_sha256,
                "--runtime-fingerprint",
                self.synthetic_runtime_fingerprint
                if self._worker_mode == "operational-synthetic"
                else self._runtime.fingerprint,
                "--launcher-executable",
                self._runtime.launcher_executable,
                "--python-version",
                self._runtime.python_version,
                "--deadline-monotonic-ns",
                str(deadline_monotonic_ns),
                *endpoint_args,
                *tuple(
                    part
                    for root in self._runtime.trusted_import_roots
                    for part in ("--trusted-import-root", root)
                ),
            )
            if self._worker_mode == "operational-synthetic":
                arguments = (
                    *arguments,
                    "--attempt-directory",
                    str(reservation.attempt_directory.resolve(strict=True)),
                    "--environment-sha256",
                    self._environment_sha256,
                )
            process = self._win32.create_suspended_process(
                application_name=self._runtime.direct_executable,
                arguments=arguments,
                environment=dict(
                    _controlled_environment()
                    if self._controlled_environment_value is None
                    else self._controlled_environment_value
                ),
                current_directory=self._runtime.source_root,
                inherited_handles=(
                    request_pipe.worker_handle,
                    reply_pipe.worker_handle,
                ),
            )
            _validate_process(process)
            self._require_deadline(deadline_monotonic_ns)
            owned_handles.update(
                (process.primary_thread_handle, process.process_handle)
            )
            for handle in (request_pipe.worker_handle, reply_pipe.worker_handle):
                owned_handles.discard(handle)
                if not _close_unique(
                    self._win32, (handle,), kind=_NativeResourceKind.PIPE
                ):
                    raise WindowsMetadataNativeError(
                        "worker pipe handle cleanup unresolved"
                    )
            self._require_deadline(deadline_monotonic_ns)
            self._worker = _Worker(
                process=process,
                job=job,
                request_writer=request_pipe.parent_handle,
                reply_reader=reply_pipe.parent_handle,
                reservation=reservation,
            )
            owned_handles.clear()
            return self._worker
        except KeyboardInterrupt:
            if type(process) is NativeProcess:
                owned_handles.discard(process.process_handle)
                owned_handles.discard(process.primary_thread_handle)
                _retain_native_process_handles(
                    self._win32,
                    process_handle=process.process_handle,
                    primary_thread_handle=process.primary_thread_handle,
                    process_id=process.process_id,
                )
            _close_unique(
                self._win32,
                tuple(owned_handles),
                kind=_NativeResourceKind.PIPE,
            )
            raise
        except Exception:
            process_cleanup_complete = True
            interrupt_during_cleanup = False
            if process is not None:
                terminated = False
                termination_state = _ProcessTerminationState.NOT_ATTEMPTED
                try:
                    try:
                        self._win32.terminate_process(process.process_handle)
                    except KeyboardInterrupt:
                        termination_state = _ProcessTerminationState.AMBIGUOUS
                        raise
                    except Exception:
                        termination_state = _ProcessTerminationState.FAILED
                        raise
                    termination_state = _ProcessTerminationState.REQUESTED
                    signaled = self._win32.wait_process(
                        process.process_handle,
                        timeout_ms=_cleanup_wait_ms(
                            self._monotonic_ns, deadline_monotonic_ns
                        ),
                    )
                    exit_code = (
                        self._win32.get_exit_code(process.process_handle)
                        if signaled is True
                        else None
                    )
                    terminated = (
                        signaled is True and type(exit_code) is int and exit_code != 259
                    )
                except KeyboardInterrupt:
                    terminated = False
                    interrupt_during_cleanup = True
                except Exception:
                    terminated = False
                process_handles = (
                    process.primary_thread_handle,
                    process.process_handle,
                )
                if terminated is True:
                    owned_handles.update(process_handles)
                else:
                    for handle in process_handles:
                        owned_handles.discard(handle)
                    _retain_native_process_handles(
                        self._win32,
                        process_handle=process.process_handle,
                        primary_thread_handle=process.primary_thread_handle,
                        process_id=process.process_id,
                        termination_state=termination_state,
                    )
                for handle in process_handles:
                    owned_handles.discard(handle)
                if terminated is True:
                    process_cleanup_complete = _close_process_handles(
                        self._win32,
                        _NativeProcessOwnership(
                            process.process_handle,
                            process.process_id,
                            exit_confirmed=True,
                        ),
                        primary_thread_handle=process.primary_thread_handle,
                    )
            cleanup_complete = (
                _close_unique(
                    self._win32,
                    tuple(owned_handles),
                    kind=_NativeResourceKind.PIPE,
                )
                and process_cleanup_complete
            )
            if not cleanup_complete:
                raise WindowsMetadataNativeError(
                    "worker creation cleanup unresolved"
                ) from None
            if interrupt_during_cleanup:
                raise KeyboardInterrupt from None
            raise

    def assign_process_to_job(
        self, job: object, worker: object, *, deadline_monotonic_ns: int
    ) -> bool:
        self._require_deadline(deadline_monotonic_ns)
        native_job = self._job_for(job)
        native_worker = self._worker_for(worker)
        if native_worker.job is not native_job or native_worker.assigned:
            return False
        assigned = self._win32.assign_process_to_job(
            native_job.handle, native_worker.process.process_handle
        )
        self._require_deadline(deadline_monotonic_ns)
        if assigned is True:
            native_worker.assigned = True
            return True
        if assigned is not False:
            raise WindowsMetadataNativeError("job assignment result invalid")
        return False

    def deliver_request(
        self, worker: object, payload: bytes, *, deadline_monotonic_ns: int
    ) -> bool:
        self._require_deadline(deadline_monotonic_ns)
        native_worker = self._worker_for(worker)
        if not native_worker.assigned or native_worker.request_delivered:
            return False
        reservation = native_worker.reservation
        if self._worker_mode == "operational-synthetic":
            request = decode_synthetic_native_request(payload)
            if (
                type(reservation) is not PMOperationalNativeSyntheticReservation
                or request.attempt_id != reservation.attempt_id
                or request.expected_source_head != reservation.expected_source_head
                or request.expected_source_tree != reservation.expected_source_tree
                or request.source_certification_run_id
                != reservation.source.source_certification_run_id
                or request.attempt_record_sha256 != reservation.attempt_record_sha256
                or request.deadline_monotonic_ns != deadline_monotonic_ns
                or request.runtime_fingerprint != self.synthetic_runtime_fingerprint
                or request.environment_sha256 != self._environment_sha256
                or request.entry_sha256 != self.synthetic_entry_sha256
                or request.executable_sha256 != self._runtime.executable_sha256
                or request.loopback_address != self._endpoint.address
                or request.loopback_port != self._endpoint.port
                or not validate_pm_operational_native_synthetic_worker_claim(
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
                    deadline_monotonic_ns=request.deadline_monotonic_ns,
                )
            ):
                return False
        elif self._worker_mode == "account-scope":
            request = decode_account_scope_worker_request(payload)
            if (
                type(reservation) is not PMAccountScopeAttemptReservation
                or request.attempt_id != reservation.attempt_id
                or request.expected_source_head != reservation.expected_source_head
                or request.expected_source_tree != reservation.expected_source_tree
                or request.source_certification_run_id
                != reservation.source.source_certification_run_id
                or request.selected_account_fingerprint
                != reservation.selected_account_fingerprint
                or request.attempt_record_sha256 != reservation.attempt_record_sha256
                or request.deadline_monotonic_ns != deadline_monotonic_ns
            ):
                return False
        else:
            request = decode_metadata_worker_request(payload)
            expected_uri = (
                self._endpoint.redirect_uri if self._endpoint is not None else None
            )
            if (
                type(reservation) is not PM2AMetadataAttemptReservation
                or request.attempt_id != reservation.attempt_id
                or request.expected_source_head != reservation.expected_source_head
                or request.expected_source_tree != reservation.expected_source_tree
                or request.source_certification_run_id
                != reservation.source.source_certification_run_id
                or request.attempt_record_sha256 != reservation.attempt_record_sha256
                or request.deadline_monotonic_ns != deadline_monotonic_ns
                or request.loopback_redirect_uri != expected_uri
            ):
                return False
        writer = native_worker.request_writer
        if writer is None:
            return False
        count = self._win32.write_overlapped(
            writer,
            payload,
            timeout_ms=_remaining_ms(self._monotonic_ns, deadline_monotonic_ns),
        )
        self._require_deadline(deadline_monotonic_ns)
        if type(count) is not int or count != len(payload):
            raise WindowsMetadataNativeError("one-shot request write unresolved")
        native_worker.request = request
        native_worker.request_delivered = True
        if not _close_unique(self._win32, (writer,), kind=_NativeResourceKind.PIPE):
            raise WindowsMetadataNativeError("request writer cleanup unresolved")
        native_worker.request_writer = None
        self._require_deadline(deadline_monotonic_ns)
        return True

    def resume_thread(self, worker: object, *, deadline_monotonic_ns: int) -> int:
        self._require_deadline(deadline_monotonic_ns)
        native_worker = self._worker_for(worker)
        if (
            not native_worker.assigned
            or not native_worker.request_delivered
            or native_worker.resume_attempts != 0
        ):
            raise WindowsMetadataNativeError("worker release preconditions rejected")
        baseline = self._tcp_rows()
        # The synchronous TCP table call can consume the remaining budget.
        # Recheck at the final release point after observing that baseline.
        self._require_deadline(deadline_monotonic_ns)
        if self._endpoint is not None and _matching_endpoint(baseline, self._endpoint):
            raise WindowsMetadataNativeError("loopback endpoint baseline conflicts")
        native_worker.baseline_rows = baseline
        self._require_deadline(deadline_monotonic_ns)
        native_worker.resume_attempts = 1
        previous_count = self._win32.resume_thread(
            native_worker.process.primary_thread_handle
        )
        self._require_deadline(deadline_monotonic_ns)
        return previous_count

    def read_worker_reply(
        self, worker: object, *, deadline_monotonic_ns: int
    ) -> MetadataWorkerReply | SyntheticNativeWorkerReply | None:
        self._require_deadline(deadline_monotonic_ns)
        native_worker = self._worker_for(worker)
        if (
            not native_worker.request_delivered
            or native_worker.resume_attempts != 1
            or native_worker.reply_read
        ):
            return None
        reader = native_worker.reply_reader
        request = native_worker.request
        if reader is None or request is None:
            return None
        frame = self._win32.read_single_frame(
            reader,
            native_worker.process.process_handle,
            max_bytes=MAX_REPLY_FRAME_BYTES,
            timeout_ms=_remaining_ms(self._monotonic_ns, deadline_monotonic_ns),
        )
        self._require_deadline(deadline_monotonic_ns)
        native_worker.reply_read = True
        reply = (
            decode_synthetic_native_reply(frame)
            if self._worker_mode == "operational-synthetic"
            else decode_account_scope_worker_reply(frame)
            if self._worker_mode == "account-scope"
            else decode_metadata_worker_reply(frame)
        )
        if (
            reply.attempt_id != request.attempt_id
            or reply.expected_source_head != request.expected_source_head
            or reply.expected_source_tree != request.expected_source_tree
            or reply.source_certification_run_id != request.source_certification_run_id
            or reply.attempt_record_sha256 != request.attempt_record_sha256
            or (
                self._worker_mode == "account-scope"
                and reply.selected_account_fingerprint
                != request.selected_account_fingerprint
            )
            or (
                self._worker_mode == "operational-synthetic"
                and (
                    reply.worker_claim_sha256 != request.worker_claim_sha256
                    or reply.runtime_fingerprint != request.runtime_fingerprint
                    or reply.environment_sha256 != request.environment_sha256
                    or reply.process_id != native_worker.process.process_id
                )
            )
        ):
            raise WindowsMetadataNativeError(
                "worker reply claim identity mismatch",
                failure_stage="REPLY_IDENTITY_MISMATCH",
                failure_operation="validate_reply_identity",
            )
        return reply

    def verify_active_synthetic_listener(
        self, worker: object, *, deadline_monotonic_ns: int
    ) -> NativeTcpRow | None:
        """Independently witness the exact child PID owning the loopback LISTEN row."""
        self._require_deadline(deadline_monotonic_ns)
        if self._worker_mode != "operational-synthetic":
            return None
        native_worker = self._worker_for(worker)
        if native_worker.resume_attempts != 1 or native_worker.process_signaled:
            return None
        rows = _matching_endpoint(self._tcp_rows(), self._endpoint)
        if (
            len(rows) != 1
            or rows[0].process_id != native_worker.process.process_id
            or rows[0].state != 2
        ):
            return None
        self._require_deadline(deadline_monotonic_ns)
        native_worker.active_listener_witness = rows[0]
        return rows[0]

    def connect_synthetic_listener(
        self, worker: object, *, deadline_monotonic_ns: int
    ) -> bool:
        """Send the fixed local handshake only after an exact active PID witness."""
        self._require_deadline(deadline_monotonic_ns)
        if self._worker_mode != "operational-synthetic":
            return False
        native_worker = self._worker_for(worker)
        witness = native_worker.active_listener_witness
        if (
            witness is None
            or witness.process_id != native_worker.process.process_id
            or witness.local_address != self._endpoint.address
            or witness.local_port != self._endpoint.port
            or witness.state != 2
        ):
            return False
        timeout = _remaining_ms(self._monotonic_ns, deadline_monotonic_ns) / 1000
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as connection:
                connection.settimeout(timeout)
                connection.connect((self._endpoint.address, self._endpoint.port))
                connection.sendall(b"PM-SYNTHETIC-NATIVE-QUALIFICATION/V1")
                connection.shutdown(socket.SHUT_WR)
        except OSError:
            return False
        self._require_deadline(deadline_monotonic_ns)
        return True

    def verify_loopback_cleanup(
        self, worker: object, *, deadline_monotonic_ns: int
    ) -> PM2AMetadataLoopbackCleanupStatus:
        self._require_deadline(deadline_monotonic_ns)
        native_worker = self._worker_for(worker)
        if (
            not native_worker.process_signaled
            or native_worker.exit_code is None
            or native_worker.baseline_rows is None
        ):
            return PM2AMetadataLoopbackCleanupStatus.UNRESOLVED
        if self._endpoint is None:
            # Explicit callback-free Stage 2 mode: verify the worker owns zero
            # lingering TCP rows, and report NOT_REQUIRED rather than falsely
            # claiming VERIFIED_CLOSED for an unobserved listener.
            after = self._tcp_rows()
            if any(row.process_id == native_worker.process.process_id for row in after):
                return PM2AMetadataLoopbackCleanupStatus.UNRESOLVED
            self._require_deadline(deadline_monotonic_ns)
            return PM2AMetadataLoopbackCleanupStatus.NOT_REQUIRED
        if _matching_endpoint(native_worker.baseline_rows, self._endpoint):
            return PM2AMetadataLoopbackCleanupStatus.UNRESOLVED
        after = self._tcp_rows()
        if _matching_endpoint(after, self._endpoint) or any(
            row.process_id == native_worker.process.process_id for row in after
        ):
            return PM2AMetadataLoopbackCleanupStatus.UNRESOLVED
        self._require_deadline(deadline_monotonic_ns)
        return PM2AMetadataLoopbackCleanupStatus.VERIFIED_CLOSED

    def terminate_process(self, worker: object, *, deadline_monotonic_ns: int) -> None:
        del deadline_monotonic_ns
        native_worker = self._worker_for(worker)
        self._win32.terminate_process(native_worker.process.process_handle)

    def terminate_job(self, job: object, *, deadline_monotonic_ns: int) -> None:
        del deadline_monotonic_ns
        self._win32.terminate_job(self._job_for(job).handle)

    def poll_process_exit(self, worker: object) -> int | None:
        """Nonblocking observation of whether the worker process has already exited."""
        native_worker = self._worker_for(worker)
        if native_worker.process_signaled and native_worker.exit_code is not None:
            return native_worker.exit_code
        signaled = self._win32.wait_process(
            native_worker.process.process_handle, timeout_ms=0
        )
        if signaled is not True:
            return None
        native_worker.process_signaled = True
        code = self._win32.get_exit_code(native_worker.process.process_handle)
        if type(code) is not int or code == 259:
            return None
        native_worker.exit_code = code
        return code

    def wait_for_process_exit(
        self, worker: object, *, deadline_monotonic_ns: int
    ) -> int | None:
        native_worker = self._worker_for(worker)
        timeout_ms = _cleanup_wait_ms(self._monotonic_ns, deadline_monotonic_ns)
        signaled = self._win32.wait_process(
            native_worker.process.process_handle, timeout_ms=timeout_ms
        )
        if signaled is not True:
            return None
        native_worker.process_signaled = True
        code = self._win32.get_exit_code(native_worker.process.process_handle)
        if type(code) is not int or code == 259:
            return None
        native_worker.exit_code = code
        return code

    def close_worker(self, worker: object) -> bool:
        native_worker = self._worker_for(worker)
        if native_worker.closed:
            return False
        native_worker.closed = True
        pipe_handles = [
            handle
            for handle in (
                native_worker.request_writer,
                native_worker.reply_reader,
            )
            if handle is not None
        ]
        native_worker.request_writer = None
        native_worker.reply_reader = None
        if not (native_worker.process_signaled and native_worker.exit_code is not None):
            _retain_native_process_handles(
                self._win32,
                process_handle=native_worker.process.process_handle,
                primary_thread_handle=native_worker.process.primary_thread_handle,
                process_id=native_worker.process.process_id,
            )
            _close_unique(self._win32, pipe_handles, kind=_NativeResourceKind.PIPE)
            return False
        process_ownership = _retain_native_process_handles(
            self._win32,
            process_handle=native_worker.process.process_handle,
            primary_thread_handle=native_worker.process.primary_thread_handle,
            process_id=native_worker.process.process_id,
            exit_confirmed=True,
        )
        pipe_closed = _close_unique(
            self._win32, pipe_handles, kind=_NativeResourceKind.PIPE
        )
        process_closed = _close_process_ownership(self._win32, process_ownership)
        return pipe_closed and process_closed

    def close_job(self, job: object) -> bool:
        native_job = self._job_for(job)
        if native_job.closed:
            return False
        native_job.closed = True
        return _close_unique(
            self._win32, (native_job.handle,), kind=_NativeResourceKind.HANDLE
        )

    def _job_for(self, value: object) -> _Job:
        if type(value) is not _Job or value is not self._job or value.closed:
            raise WindowsMetadataNativeError("job identity rejected")
        return value

    def _worker_for(self, value: object) -> _Worker:
        if type(value) is not _Worker or value is not self._worker or value.closed:
            raise WindowsMetadataNativeError("worker identity rejected")
        return value

    def _require_deadline(self, deadline_ns: int) -> None:
        if (
            type(deadline_ns) is not int
            or _remaining_ns(self._monotonic_ns, deadline_ns) <= 0
        ):
            raise WindowsMetadataNativeError("metadata deadline expired")

    def _tcp_rows(self) -> tuple[NativeTcpRow, ...]:
        rows = self._win32.tcp_table_ipv4()
        if type(rows) is not tuple or any(
            type(row) is not NativeTcpRow for row in rows
        ):
            raise WindowsMetadataNativeError("IPv4 TCP table unavailable")
        return rows


class WindowsSyntheticQualificationNativeApi(WindowsMetadataNativeApi):
    """Explicit provider-free mode over the existing Job/process/IPC backend."""

    def __init__(
        self,
        *,
        reservation: PMOperationalNativeSyntheticReservation,
        runtime_identity: WindowsPythonRuntimeIdentity,
        loopback_endpoint: SyntheticLoopbackEndpoint,
        monotonic_ns=time.monotonic_ns,
        win32: Win32MetadataCalls | None = None,
    ) -> None:
        super().__init__(
            reservation=reservation,
            runtime_identity=runtime_identity,
            loopback_endpoint=loopback_endpoint,
            monotonic_ns=monotonic_ns,
            win32=win32,
            worker_mode="operational-synthetic",
        )

    def worker_process_id(self, worker: object) -> int:
        return self._worker_for(worker).process.process_id


def _matching_endpoint(
    rows: tuple[NativeTcpRow, ...],
    endpoint: LoopbackEndpoint | SyntheticLoopbackEndpoint,
) -> tuple[NativeTcpRow, ...]:
    return tuple(
        row
        for row in rows
        if row.local_address == endpoint.address and row.local_port == endpoint.port
    )


def _remaining_ns(monotonic_ns, deadline_ns: int) -> int:
    try:
        now = monotonic_ns()
    except Exception:
        return -1
    return deadline_ns - now if type(now) is int else -1


def _remaining_ms(monotonic_ns, deadline_ns: int) -> int:
    remaining = _remaining_ns(monotonic_ns, deadline_ns)
    if remaining <= 0:
        return 0
    return max(1, min(0xFFFFFFFE, (remaining + 999_999) // 1_000_000))


def _cleanup_wait_ms(monotonic_ns, deadline_ns: int) -> int:
    return max(_remaining_ms(monotonic_ns, deadline_ns), _CLEANUP_WAIT_TIMEOUT_MS)


def _close_unique(
    api: Win32MetadataCalls,
    handles: Sequence[int],
    *,
    kind: _NativeResourceKind = _NativeResourceKind.HANDLE,
) -> bool:
    success = True
    seen: set[int] = set()
    for handle in handles:
        if type(handle) is not int or handle <= 0 or handle in seen:
            continue
        seen.add(handle)
        with _PENDING_IO_LOCK:
            if any(
                record.owner is api and record.operation[1] == handle
                for record in _PENDING_IO
            ):
                success = False
                continue
            pending_record = _pending_io_for_handle(api, handle)
            retained = (
                None
                if pending_record is not None
                else _retain_native_handle(api, handle, kind)
            )
            if retained is not None and retained.release_uncertain:
                success = False
                continue
            try:
                api.close_handle(handle)
            except KeyboardInterrupt:
                if pending_record is not None:
                    pending_record.handle_release_uncertain = True
                else:
                    record = retained or _retain_native_handle(api, handle, kind)
                    if record is not None:
                        record.release_uncertain = True
                raise
            except Exception:
                success = False
                if _pending_io_for_handle(api, handle) is not None:
                    if retained is not None:
                        _remove_retained_resource(retained)
                elif retained is None:
                    _retain_native_handle(api, handle, kind)
            else:
                if retained is not None:
                    _remove_retained_resource(retained)
    return success


def _pending_io_for_handle(api: object, handle: int) -> _PendingNativeIO | None:
    return next(
        (
            record
            for record in _PENDING_IO
            if record.owner is api and record.operation[0] == handle
        ),
        None,
    )


def _pending_io_for_event(api: object, handle: int) -> _PendingNativeIO | None:
    return next(
        (
            record
            for record in _PENDING_IO
            if record.owner is api and record.operation[1] == handle
        ),
        None,
    )


def _retain_native_handle(
    api: object,
    handle: int,
    kind: _NativeResourceKind,
    *,
    process: _NativeProcessOwnership | None = None,
) -> _RetainedNativeResource | None:
    if type(handle) is not int or handle <= 0:
        return None
    with _PENDING_IO_LOCK:
        current = next(
            (
                record
                for record in _RETAINED_NATIVE_HANDLES
                if record.api is api and record.handle == handle
            ),
            None,
        )
        if current is not None:
            if current.process is None and process is not None:
                current.process = process
            elif current.process is not process and process is not None:
                current.release_uncertain = True
            if current.kind is not kind:
                current.release_uncertain = True
            return current
        record = _RetainedNativeResource(api, handle, kind, process)
        _RETAINED_NATIVE_HANDLES.append(record)
        return record


def _retain_native_process_handles(
    api: object,
    *,
    process_handle: int | None,
    primary_thread_handle: int | None,
    process_id: int | None,
    exit_confirmed: bool = False,
    termination_state: _ProcessTerminationState = (
        _ProcessTerminationState.NOT_ATTEMPTED
    ),
) -> _NativeProcessOwnership:
    with _PENDING_IO_LOCK:
        process = _NativeProcessOwnership(
            process_handle
            if type(process_handle) is int and process_handle > 0
            else None,
            process_id if type(process_id) is int and process_id > 0 else None,
            exit_confirmed=exit_confirmed,
            termination_state=termination_state,
            primary_thread_handle=(
                primary_thread_handle
                if type(primary_thread_handle) is int and primary_thread_handle > 0
                else None
            ),
        )
        if process.process_handle is not None:
            _retain_native_handle(
                api,
                process.process_handle,
                _NativeResourceKind.PROCESS,
                process=process,
            )
        if type(primary_thread_handle) is int and primary_thread_handle > 0:
            _retain_native_handle(
                api,
                primary_thread_handle,
                _NativeResourceKind.PRIMARY_THREAD,
                process=process,
            )
        return process


def _close_process_handles(
    api: object,
    process: _NativeProcessOwnership,
    *,
    primary_thread_handle: int | None,
) -> bool:
    with _PENDING_IO_LOCK:
        if not process.exit_confirmed:
            return False
        process.primary_thread_handle = (
            primary_thread_handle
            if type(primary_thread_handle) is int and primary_thread_handle > 0
            else None
        )
        if process.process_handle is not None:
            _retain_native_handle(
                api,
                process.process_handle,
                _NativeResourceKind.PROCESS,
                process=process,
            )
        if type(primary_thread_handle) is int and primary_thread_handle > 0:
            _retain_native_handle(
                api,
                primary_thread_handle,
                _NativeResourceKind.PRIMARY_THREAD,
                process=process,
            )
        return _close_process_ownership(api, process)


def _close_process_ownership(api: object, process: _NativeProcessOwnership) -> bool:
    with _PENDING_IO_LOCK:
        if not process.exit_confirmed:
            return False
        expected: tuple[tuple[int, _NativeResourceKind, bool], ...] = tuple(
            item
            for item in (
                (
                    process.process_handle,
                    _NativeResourceKind.PROCESS,
                    process.process_handle_released,
                ),
                (
                    process.primary_thread_handle,
                    _NativeResourceKind.PRIMARY_THREAD,
                    process.primary_thread_handle_released,
                ),
            )
            if item[0] is not None and not item[2]
        )
        records = tuple(
            record
            for record in _RETAINED_NATIVE_HANDLES
            if record.api is api and record.process is process
        )
        if any(
            not any(
                record.handle == handle and record.kind is kind for record in records
            )
            for handle, kind, _released in expected
        ):
            return False
        records = tuple(record for record in records if not record.release_uncertain)
        success = len(records) == sum(
            record.api is api and record.process is process
            for record in _RETAINED_NATIVE_HANDLES
        )
        for record in records:
            if not _close_retained_resource(record):
                success = False
        return success


def _remove_retained_resource(record: _RetainedNativeResource) -> None:
    with _PENDING_IO_LOCK:
        for index, current in enumerate(_RETAINED_NATIVE_HANDLES):
            if current is record:
                del _RETAINED_NATIVE_HANDLES[index]
                if record.process is not None:
                    if record.kind is _NativeResourceKind.PROCESS:
                        record.process.process_handle_released = True
                    elif record.kind is _NativeResourceKind.PRIMARY_THREAD:
                        record.process.primary_thread_handle_released = True
                return


def _close_retained_resource(record: _RetainedNativeResource) -> bool:
    if record.release_uncertain:
        return False
    try:
        record.api.close_handle(record.handle)
    except KeyboardInterrupt:
        # CloseHandle may have taken effect before the interrupt was delivered.
        # Retain the identity and never issue a second close for this handle.
        record.release_uncertain = True
        raise
    except Exception:
        return False
    _remove_retained_resource(record)
    return True


def _confirm_process_exit(
    process: _NativeProcessOwnership, api: object, timeout: int
) -> bool:
    if process.exit_confirmed:
        return True
    handle = process.process_handle
    if handle is None:
        return False
    if not any(
        record.api is api
        and record.handle == handle
        and record.kind is _NativeResourceKind.PROCESS
        and record.process is process
        and not record.release_uncertain
        for record in _RETAINED_NATIVE_HANDLES
    ):
        return False
    terminate_fn = getattr(api, "terminate_process", None)
    wait_fn = getattr(api, "wait_process", None)
    exit_code_fn = getattr(api, "get_exit_code", None)
    if callable(terminate_fn) and process.termination_state in {
        _ProcessTerminationState.NOT_ATTEMPTED,
        _ProcessTerminationState.FAILED,
    }:
        try:
            terminate_fn(handle)
        except KeyboardInterrupt:
            process.termination_state = _ProcessTerminationState.AMBIGUOUS
            raise
        except Exception:
            process.termination_state = _ProcessTerminationState.FAILED
        else:
            process.termination_state = _ProcessTerminationState.REQUESTED
    if not callable(wait_fn) or not callable(exit_code_fn):
        return False
    try:
        signaled = wait_fn(handle, timeout_ms=timeout)
        if signaled is not True:
            return False
        exit_code = exit_code_fn(handle)
    except Exception:
        return False
    if type(exit_code) is not int or exit_code == 259:
        return False
    process.exit_confirmed = True
    return True


def unresolved_native_resource_count() -> int:
    """Return retained handle records plus unresolved pending-I/O operations."""
    with _PENDING_IO_LOCK:
        return len(_RETAINED_NATIVE_HANDLES) + len(_PENDING_IO)


def retained_unresolved_resource_counts() -> tuple[int, int]:
    """Return (retained handle records, unresolved pending-I/O operations)."""
    with _PENDING_IO_LOCK:
        return len(_RETAINED_NATIVE_HANDLES), len(_PENDING_IO)


def reconcile_retained_native_handles(*, wait_timeout_ms: int = 500) -> int:
    """Reconcile pending I/O and explicitly typed retained native resources."""
    if type(wait_timeout_ms) is not int or wait_timeout_ms < 0:
        raise ValueError("wait_timeout_ms must be a non-negative integer")
    with _PENDING_IO_LOCK:
        owners: list[object] = []
        for record in _PENDING_IO:
            if not any(owner is record.owner for owner in owners):
                owners.append(record.owner)
        for owner in owners:
            settle = getattr(owner, "_settle_quarantined_io", None)
            if callable(settle):
                try:
                    settle()
                except Exception:
                    pass

        process_groups: list[tuple[object, _NativeProcessOwnership]] = []
        for record in tuple(_RETAINED_NATIVE_HANDLES):
            process = record.process
            if process is not None and not any(
                owner is record.api and current is process
                for owner, current in process_groups
            ):
                process_groups.append((record.api, process))

        for owner, process in process_groups:
            records = [
                record
                for record in tuple(_RETAINED_NATIVE_HANDLES)
                if record.api is owner and record.process is process
            ]
            if any(record.release_uncertain for record in records):
                continue
            if not _confirm_process_exit(process, owner, wait_timeout_ms):
                continue
            for record in records:
                _close_retained_resource(record)

        for record in tuple(_RETAINED_NATIVE_HANDLES):
            if (
                record.process is not None
                or _pending_io_for_handle(record.api, record.handle) is not None
            ):
                continue
            _close_retained_resource(record)
        return len(_RETAINED_NATIVE_HANDLES) + len(_PENDING_IO)


def _require_handle(value: object, label: str) -> int:
    if type(value) is not int or value <= 0:
        raise WindowsMetadataNativeError(f"{label} handle rejected")
    return value


def _validate_process(process: object) -> None:
    if (
        type(process) is not NativeProcess
        or type(process.process_id) is not int
        or process.process_id <= 0
        or type(process.process_handle) is not int
        or process.process_handle <= 0
        or type(process.primary_thread_handle) is not int
        or process.primary_thread_handle <= 0
        or process.process_handle == process.primary_thread_handle
    ):
        raise WindowsMetadataNativeError("CreateProcessW result rejected")


def _private_entry_path(source_root: str, *, synthetic: bool = False) -> Path:
    return _private_entry_path_for_name(
        source_root,
        "windows_synthetic_qualification_worker_entry.py"
        if synthetic
        else "windows_metadata_worker_entry.py",
    )


def _private_entry_path_for_name(source_root: str, entry_name: str) -> Path:
    path = Path(source_root) / "src" / "trading_bot" / "portfolio_manager" / entry_name
    if not path.is_absolute() or path.is_symlink() or not path.is_file():
        raise WindowsMetadataNativeError("private worker bootstrap rejected")
    return path.resolve(strict=True)


def _synthetic_runtime_fingerprint(
    base_runtime_fingerprint: str, environment_sha256: str
) -> str:
    return hashlib.sha256(
        _canonical_json(
            {
                "base_runtime_fingerprint": base_runtime_fingerprint,
                "environment_sha256": environment_sha256,
            }
        )
    ).hexdigest()


def _environment_sha256(environment: Mapping[str, str]) -> str:
    variables = sorted(
        ((key.casefold(), value) for key, value in environment.items()),
        key=lambda item: item[0],
    )
    return hashlib.sha256(_canonical_json({"variables": variables})).hexdigest()


def _canonical_file(value: str) -> str:
    path = Path(value)
    if not path.is_absolute() or path.is_symlink() or not path.is_file():
        raise WindowsMetadataNativeError("runtime file identity rejected")
    return str(path.resolve(strict=True))


def _canonical_directory(value: str) -> str:
    path = Path(value)
    if not path.is_absolute() or path.is_symlink() or not path.is_dir():
        raise WindowsMetadataNativeError("runtime directory identity rejected")
    return str(path.resolve(strict=True))


def _pyvenv_executable(config: Path) -> str:
    try:
        lines = config.read_text(encoding="utf-8").splitlines()
    except OSError:
        raise WindowsMetadataNativeError("venv identity file unavailable") from None
    values = [
        line.partition("=")[2].strip()
        for line in lines
        if line.partition("=")[0].strip() == "executable"
    ]
    if len(values) != 1 or not Path(values[0]).is_absolute():
        raise WindowsMetadataNativeError("venv direct executable ambiguous")
    return values[0]


def _sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    try:
        with Path(path).open("rb") as stream:
            while chunk := stream.read(1024 * 1024):
                digest.update(chunk)
    except OSError:
        raise WindowsMetadataNativeError("runtime file unreadable") from None
    return digest.hexdigest()


def _canonical_json(value: object) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("ascii")


def _controlled_environment() -> dict[str, str]:
    system_root = os.environ.get("SystemRoot") or os.environ.get("WINDIR")
    if type(system_root) is not str or not Path(system_root).is_absolute():
        raise WindowsMetadataNativeError("Windows system root unavailable")
    return {
        "SystemRoot": system_root,
        "WINDIR": system_root,
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONNOUSERSITE": "1",
    }


class _CtypesWin32Calls:
    """Private bindings for the restricted process and overlapped pipes."""

    def __init__(self) -> None:
        if os.name != "nt":
            raise WindowsMetadataNativeError("native metadata backend is Windows-only")
        from ctypes import wintypes

        self._w = wintypes
        self._k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
        self._iphlpapi = ctypes.WinDLL("iphlpapi", use_last_error=True)
        self._configure_prototypes()

    def _configure_prototypes(self) -> None:
        w = self._w
        k32 = self._k32
        k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, w.LPCWSTR]
        k32.CreateJobObjectW.restype = w.HANDLE
        k32.SetInformationJobObject.argtypes = [
            w.HANDLE,
            ctypes.c_int,
            ctypes.c_void_p,
            w.DWORD,
        ]
        k32.SetInformationJobObject.restype = w.BOOL
        k32.CreateNamedPipeW.argtypes = [
            w.LPCWSTR,
            w.DWORD,
            w.DWORD,
            w.DWORD,
            w.DWORD,
            w.DWORD,
            w.DWORD,
            ctypes.c_void_p,
        ]
        k32.CreateNamedPipeW.restype = w.HANDLE
        k32.CreateFileW.argtypes = [
            w.LPCWSTR,
            w.DWORD,
            w.DWORD,
            ctypes.c_void_p,
            w.DWORD,
            w.DWORD,
            w.HANDLE,
        ]
        k32.CreateFileW.restype = w.HANDLE
        k32.SetHandleInformation.argtypes = [w.HANDLE, w.DWORD, w.DWORD]
        k32.SetHandleInformation.restype = w.BOOL
        k32.InitializeProcThreadAttributeList.argtypes = [
            ctypes.c_void_p,
            w.DWORD,
            w.DWORD,
            ctypes.POINTER(ctypes.c_size_t),
        ]
        k32.InitializeProcThreadAttributeList.restype = w.BOOL
        k32.UpdateProcThreadAttribute.argtypes = [
            ctypes.c_void_p,
            w.DWORD,
            ctypes.c_size_t,
            ctypes.c_void_p,
            ctypes.c_size_t,
            ctypes.c_void_p,
            ctypes.c_void_p,
        ]
        k32.UpdateProcThreadAttribute.restype = w.BOOL
        k32.DeleteProcThreadAttributeList.argtypes = [ctypes.c_void_p]
        k32.CreateProcessW.argtypes = [
            w.LPCWSTR,
            w.LPWSTR,
            ctypes.c_void_p,
            ctypes.c_void_p,
            w.BOOL,
            w.DWORD,
            ctypes.c_void_p,
            w.LPCWSTR,
            ctypes.c_void_p,
            ctypes.c_void_p,
        ]
        k32.CreateProcessW.restype = w.BOOL
        k32.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]
        k32.AssignProcessToJobObject.restype = w.BOOL
        k32.ResumeThread.argtypes = [w.HANDLE]
        k32.ResumeThread.restype = w.DWORD
        k32.TerminateProcess.argtypes = [w.HANDLE, w.UINT]
        k32.TerminateProcess.restype = w.BOOL
        k32.TerminateJobObject.argtypes = [w.HANDLE, w.UINT]
        k32.TerminateJobObject.restype = w.BOOL
        k32.WaitForSingleObject.argtypes = [w.HANDLE, w.DWORD]
        k32.WaitForSingleObject.restype = w.DWORD
        k32.WaitForMultipleObjects.argtypes = [
            w.DWORD,
            ctypes.c_void_p,
            w.BOOL,
            w.DWORD,
        ]
        k32.WaitForMultipleObjects.restype = w.DWORD
        k32.GetExitCodeProcess.argtypes = [w.HANDLE, ctypes.POINTER(w.DWORD)]
        k32.GetExitCodeProcess.restype = w.BOOL
        k32.CloseHandle.argtypes = [w.HANDLE]
        k32.CloseHandle.restype = w.BOOL
        k32.CreateEventW.argtypes = [ctypes.c_void_p, w.BOOL, w.BOOL, w.LPCWSTR]
        k32.CreateEventW.restype = w.HANDLE
        k32.ConnectNamedPipe.argtypes = [w.HANDLE, ctypes.c_void_p]
        k32.ConnectNamedPipe.restype = w.BOOL
        k32.ReadFile.argtypes = [
            w.HANDLE,
            ctypes.c_void_p,
            w.DWORD,
            ctypes.POINTER(w.DWORD),
            ctypes.c_void_p,
        ]
        k32.ReadFile.restype = w.BOOL
        k32.WriteFile.argtypes = [
            w.HANDLE,
            ctypes.c_void_p,
            w.DWORD,
            ctypes.POINTER(w.DWORD),
            ctypes.c_void_p,
        ]
        k32.WriteFile.restype = w.BOOL
        k32.GetOverlappedResult.argtypes = [
            w.HANDLE,
            ctypes.c_void_p,
            ctypes.POINTER(w.DWORD),
            w.BOOL,
        ]
        k32.GetOverlappedResult.restype = w.BOOL
        k32.CancelIoEx.argtypes = [w.HANDLE, ctypes.c_void_p]
        k32.CancelIoEx.restype = w.BOOL
        self._iphlpapi.GetExtendedTcpTable.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(w.ULONG),
            w.BOOL,
            w.ULONG,
            ctypes.c_int,
            w.ULONG,
        ]
        self._iphlpapi.GetExtendedTcpTable.restype = w.DWORD
        self._advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
            w.LPCWSTR,
            w.DWORD,
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(w.ULONG),
        ]
        self._advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.restype = (
            w.BOOL
        )
        self._k32.LocalFree.argtypes = [ctypes.c_void_p]
        self._k32.LocalFree.restype = ctypes.c_void_p

        class OVERLAPPED(ctypes.Structure):
            _fields_ = [
                ("Internal", ctypes.c_size_t),
                ("InternalHigh", ctypes.c_size_t),
                ("Offset", w.DWORD),
                ("OffsetHigh", w.DWORD),
                ("hEvent", w.HANDLE),
            ]

        self._overlapped = OVERLAPPED

    def create_job(self) -> int:
        handle = self._k32.CreateJobObjectW(None, None)
        if not handle:
            raise self._error("CreateJobObjectW")
        return _handle_value(handle)

    def set_job_limits(self, job_handle: int, *, active_process_limit: int) -> None:
        if active_process_limit != 1:
            raise WindowsMetadataNativeError("active process limit rejected")
        w = self._w

        class IO_COUNTERS(ctypes.Structure):
            _fields_ = [
                (name, ctypes.c_ulonglong)
                for name in (
                    "ReadOperationCount",
                    "WriteOperationCount",
                    "OtherOperationCount",
                    "ReadTransferCount",
                    "WriteTransferCount",
                    "OtherTransferCount",
                )
            ]

        class BASIC_LIMITS(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_longlong),
                ("PerJobUserTimeLimit", ctypes.c_longlong),
                ("LimitFlags", w.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", w.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", w.DWORD),
                ("SchedulingClass", w.DWORD),
            ]

        class EXTENDED_LIMITS(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", BASIC_LIMITS),
                ("IoInfo", IO_COUNTERS),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        limits = EXTENDED_LIMITS()
        limits.BasicLimitInformation.LimitFlags = (
            JOB_OBJECT_LIMIT_ACTIVE_PROCESS | JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        )
        limits.BasicLimitInformation.ActiveProcessLimit = active_process_limit
        if not self._k32.SetInformationJobObject(
            self._w.HANDLE(job_handle),
            JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
            ctypes.byref(limits),
            ctypes.sizeof(limits),
        ):
            raise self._error("SetInformationJobObject")

    def create_pipe_pair(self, *, direction: str, buffer_bytes: int) -> NativePipePair:
        if (
            direction not in {"PARENT_WRITE_WORKER_READ", "WORKER_WRITE_PARENT_READ"}
            or type(buffer_bytes) is not int
            or not 1 <= buffer_bytes <= MAX_REPLY_FRAME_BYTES
        ):
            raise WindowsMetadataNativeError("named pipe input rejected")
        pipe_name = rf"\\.\pipe\ai-pm-metadata-{__import__('secrets').token_hex(32)}"

        class SECURITY_ATTRIBUTES(ctypes.Structure):
            _fields_ = [
                ("nLength", self._w.DWORD),
                ("lpSecurityDescriptor", ctypes.c_void_p),
                ("bInheritHandle", self._w.BOOL),
            ]

        descriptor = ctypes.c_void_p()
        if not self._advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(
            "D:P(A;;GA;;;SY)(A;;GA;;;BA)(A;;GA;;;OW)",
            1,
            ctypes.byref(descriptor),
            None,
        ):
            raise self._error("ConvertStringSecurityDescriptorToSecurityDescriptorW")
        try:
            server_sa = SECURITY_ATTRIBUTES(
                ctypes.sizeof(SECURITY_ATTRIBUTES), descriptor, False
            )
            # Both pipe directions use a unidirectional INBOUND server (reads)
            # paired with a GENERIC_WRITE client (writes). Return order assigns
            # parent vs worker ends according to direction.
            server_access = 0x00000001
            server = self._k32.CreateNamedPipeW(
                pipe_name,
                server_access | 0x40000000 | 0x00080000,
                0x00000008,
                1,
                buffer_bytes,
                buffer_bytes,
                0,
                ctypes.byref(server_sa),
            )
        finally:
            self._k32.LocalFree(descriptor)
        server_handle = _handle_value(server, allow_invalid=True)
        if server_handle == ctypes.c_void_p(-1).value:
            raise self._error("CreateNamedPipeW")
        client_sa = SECURITY_ATTRIBUTES(ctypes.sizeof(SECURITY_ATTRIBUTES), None, True)
        client_access = 0x40000000
        client = self._k32.CreateFileW(
            pipe_name,
            client_access,
            0,
            ctypes.byref(client_sa),
            3,
            0x40000000,
            None,
        )
        client_handle = _handle_value(client, allow_invalid=True)
        if client_handle == ctypes.c_void_p(-1).value:
            self._close_unconnected_pipe_pair(None, server_handle)
            raise self._error("CreateFileW(named pipe)")
        event = self._k32.CreateEventW(None, True, False, None)
        if not event:
            self._close_unconnected_pipe_pair(client_handle, server_handle)
            raise self._error("CreateEventW")
        overlapped = self._overlapped()
        overlapped.hEvent = event
        operation = (
            server_handle,
            _handle_value(event),
            overlapped,
            ctypes.create_string_buffer(1),
            "CONNECT",
            0,
            False,
        )
        connected = self._k32.ConnectNamedPipe(
            self._w.HANDLE(server_handle), ctypes.byref(overlapped)
        )
        error = ctypes.get_last_error()
        if connected or (not connected and error == 535):
            self._close_event_handle(operation[1])
        elif error == 997:
            if int(self._k32.WaitForSingleObject(self._w.HANDLE(event), 1000)) == 0:
                try:
                    self._complete_io(operation)
                except Exception:
                    self._close_unconnected_pipe_pair(client_handle, server_handle)
                    raise
            else:
                self._cancel_or_quarantine(operation)
                self._close_unconnected_pipe_pair(client_handle, server_handle)
                raise WindowsMetadataNativeError("pipe connection unresolved")
        else:
            self._close_event_handle(operation[1])
            self._close_unconnected_pipe_pair(client_handle, server_handle)
            raise self._error("ConnectNamedPipe", error)
        if direction == "PARENT_WRITE_WORKER_READ":
            return NativePipePair(client_handle, server_handle)
        return NativePipePair(server_handle, client_handle)

    def _close_unconnected_pipe_pair(
        self, client_handle: int | None, server_handle: int
    ) -> None:
        for handle in (server_handle, client_handle):
            if handle is None:
                continue
            _close_unique(self, (handle,), kind=_NativeResourceKind.PIPE)

    def set_handle_inheritable(self, handle: int, *, inheritable: bool) -> None:
        if type(inheritable) is not bool or not self._k32.SetHandleInformation(
            self._w.HANDLE(handle), 1, 1 if inheritable else 0
        ):
            raise self._error("SetHandleInformation")

    def create_suspended_process(
        self,
        *,
        application_name: str,
        arguments: tuple[str, ...],
        environment: Mapping[str, str],
        current_directory: str,
        inherited_handles: tuple[int, int],
    ) -> NativeProcess:
        if (
            not Path(application_name).is_absolute()
            or not Path(current_directory).is_absolute()
            or type(inherited_handles) is not tuple
            or len(inherited_handles) != 2
            or len(set(inherited_handles)) != 2
            or any(type(item) is not str or "\x00" in item for item in arguments)
        ):
            raise WindowsMetadataNativeError("CreateProcessW input rejected")
        size = ctypes.c_size_t()
        self._k32.InitializeProcThreadAttributeList(None, 1, 0, ctypes.byref(size))
        error = ctypes.get_last_error()
        if size.value <= 0 or error not in (0, 122):
            raise self._error("InitializeProcThreadAttributeList", error)
        buffer = ctypes.create_string_buffer(size.value)
        attributes = ctypes.cast(buffer, ctypes.c_void_p)
        initialized = False
        try:
            if not self._k32.InitializeProcThreadAttributeList(
                attributes, 1, 0, ctypes.byref(size)
            ):
                raise self._error("InitializeProcThreadAttributeList")
            initialized = True
            handles = (self._w.HANDLE * 2)(
                *(self._w.HANDLE(value) for value in inherited_handles)
            )
            if not self._k32.UpdateProcThreadAttribute(
                attributes,
                0,
                PROC_THREAD_ATTRIBUTE_HANDLE_LIST,
                ctypes.cast(handles, ctypes.c_void_p),
                ctypes.sizeof(handles),
                None,
                None,
            ):
                raise self._error("UpdateProcThreadAttribute(HANDLE_LIST)")

            class STARTUPINFO(ctypes.Structure):
                _fields_ = [
                    ("cb", self._w.DWORD),
                    ("lpReserved", self._w.LPWSTR),
                    ("lpDesktop", self._w.LPWSTR),
                    ("lpTitle", self._w.LPWSTR),
                    ("dwX", self._w.DWORD),
                    ("dwY", self._w.DWORD),
                    ("dwXSize", self._w.DWORD),
                    ("dwYSize", self._w.DWORD),
                    ("dwXCountChars", self._w.DWORD),
                    ("dwYCountChars", self._w.DWORD),
                    ("dwFillAttribute", self._w.DWORD),
                    ("dwFlags", self._w.DWORD),
                    ("wShowWindow", ctypes.c_ushort),
                    ("cbReserved2", ctypes.c_ushort),
                    ("lpReserved2", ctypes.c_void_p),
                    ("hStdInput", self._w.HANDLE),
                    ("hStdOutput", self._w.HANDLE),
                    ("hStdError", self._w.HANDLE),
                ]

            class STARTUPINFOEX(ctypes.Structure):
                _fields_ = [
                    ("StartupInfo", STARTUPINFO),
                    ("lpAttributeList", ctypes.c_void_p),
                ]

            class PROCESS_INFORMATION(ctypes.Structure):
                _fields_ = [
                    ("hProcess", self._w.HANDLE),
                    ("hThread", self._w.HANDLE),
                    ("dwProcessId", self._w.DWORD),
                    ("dwThreadId", self._w.DWORD),
                ]

            startup = STARTUPINFOEX()
            startup.StartupInfo.cb = ctypes.sizeof(startup)
            startup.lpAttributeList = attributes
            command = " ".join(
                _quote_windows_arg(value) for value in (application_name, *arguments)
            )
            command_buffer = ctypes.create_unicode_buffer(command)
            environment_block = (
                "\x00".join(
                    f"{key}={value}"
                    for key, value in sorted(
                        environment.items(), key=lambda item: item[0].casefold()
                    )
                )
                + "\x00\x00"
            )
            environment_buffer = ctypes.create_unicode_buffer(environment_block)
            process_info = PROCESS_INFORMATION()
            created = False
            try:
                created = bool(
                    self._k32.CreateProcessW(
                        application_name,
                        command_buffer,
                        None,
                        None,
                        True,
                        CREATE_PROCESS_FLAGS,
                        environment_buffer,
                        current_directory,
                        ctypes.byref(startup),
                        ctypes.byref(process_info),
                    )
                )
            except BaseException:
                raw_ph = _raw_valid_handle(process_info.hProcess)
                raw_th = _raw_valid_handle(process_info.hThread)
                if raw_ph is not None or raw_th is not None:
                    try:
                        raw_pid = int(process_info.dwProcessId)
                    except Exception:
                        raw_pid = 0
                    _retain_native_process_handles(
                        self,
                        process_handle=raw_ph,
                        primary_thread_handle=raw_th,
                        process_id=raw_pid if raw_pid > 0 else None,
                    )
                raise
            if not created:
                raise self._error("CreateProcessW")
            process_handle: int | None = None
            thread_handle: int | None = None
            process_id: int | None = None
            try:
                process_handle = _raw_valid_handle(process_info.hProcess)
                thread_handle = _raw_valid_handle(process_info.hThread)
                raw_pid = int(process_info.dwProcessId)
                process_id = raw_pid if raw_pid > 0 else None
                if (
                    process_handle is None
                    or thread_handle is None
                    or process_id is None
                ):
                    raise WindowsMetadataNativeError(
                        "CreateProcessW returned a partial handle set"
                    )
                return NativeProcess(
                    process_id,
                    process_handle,
                    thread_handle,
                )
            except KeyboardInterrupt:
                if process_handle is None:
                    process_handle = _raw_valid_handle(process_info.hProcess)
                if thread_handle is None:
                    thread_handle = _raw_valid_handle(process_info.hThread)
                if process_id is None:
                    try:
                        raw_pid = int(process_info.dwProcessId)
                        process_id = raw_pid if raw_pid > 0 else None
                    except Exception:
                        process_id = None
                _retain_native_process_handles(
                    self,
                    process_handle=process_handle,
                    primary_thread_handle=thread_handle,
                    process_id=process_id,
                )
                raise
            except BaseException as exc:
                if process_handle is None:
                    process_handle = _raw_valid_handle(process_info.hProcess)
                if thread_handle is None:
                    thread_handle = _raw_valid_handle(process_info.hThread)
                if process_id is None:
                    try:
                        raw_pid = int(process_info.dwProcessId)
                        process_id = raw_pid if raw_pid > 0 else None
                    except Exception:
                        process_id = None
                cleanup_complete = self._cleanup_partial_createprocess_handles(
                    process_handle,
                    thread_handle,
                    process_id,
                )
                if isinstance(exc, Exception):
                    if not cleanup_complete:
                        raise WindowsMetadataNativeError(
                            "CreateProcessW partial handle cleanup unresolved"
                        ) from None
                    raise WindowsMetadataNativeError(
                        "CreateProcessW returned a partial handle set"
                    ) from None
                raise
        finally:
            if initialized:
                self._k32.DeleteProcThreadAttributeList(attributes)

    def _cleanup_partial_createprocess_handles(
        self,
        process_handle: int | None,
        thread_handle: int | None,
        process_id: int | None,
    ) -> bool:
        valid_process_handle = (
            process_handle
            if type(process_handle) is int and process_handle > 0
            else None
        )
        valid_thread_handle = (
            thread_handle if type(thread_handle) is int and thread_handle > 0 else None
        )
        ownership = _NativeProcessOwnership(
            valid_process_handle,
            process_id if type(process_id) is int and process_id > 0 else None,
        )
        if valid_process_handle is None:
            _retain_native_process_handles(
                self,
                process_handle=None,
                primary_thread_handle=valid_thread_handle,
                process_id=ownership.process_id,
            )
            return False
        try:
            try:
                self.terminate_process(valid_process_handle)
            except KeyboardInterrupt:
                ownership.termination_state = _ProcessTerminationState.AMBIGUOUS
                raise
            except Exception:
                ownership.termination_state = _ProcessTerminationState.FAILED
                raise
            ownership.termination_state = _ProcessTerminationState.REQUESTED
            signaled = self.wait_process(
                valid_process_handle, timeout_ms=_CLEANUP_WAIT_TIMEOUT_MS
            )
            exit_code = self.get_exit_code(valid_process_handle) if signaled else None
        except KeyboardInterrupt:
            _retain_native_process_handles(
                self,
                process_handle=valid_process_handle,
                primary_thread_handle=valid_thread_handle,
                process_id=ownership.process_id,
                termination_state=ownership.termination_state,
            )
            raise
        except Exception:
            signaled = False
            exit_code = None
        if signaled is True and type(exit_code) is int and exit_code != 259:
            ownership.exit_confirmed = True
            return _close_process_handles(
                self,
                ownership,
                primary_thread_handle=valid_thread_handle,
            )
        _retain_native_process_handles(
            self,
            process_handle=valid_process_handle,
            primary_thread_handle=valid_thread_handle,
            process_id=ownership.process_id,
            termination_state=ownership.termination_state,
        )
        return False

    def assign_process_to_job(self, job_handle: int, process_handle: int) -> bool:
        return bool(
            self._k32.AssignProcessToJobObject(
                self._w.HANDLE(job_handle), self._w.HANDLE(process_handle)
            )
        )

    def write_overlapped(self, handle: int, payload: bytes, *, timeout_ms: int) -> int:
        if (
            type(payload) is not bytes
            or not payload
            or len(payload) > MAX_REQUEST_FRAME_BYTES
            or timeout_ms <= 0
        ):
            raise WindowsMetadataNativeError("request frame rejected")
        operation = self._begin_io(handle, "WRITE", payload, len(payload))
        if not self._wait_io(operation, timeout_ms):
            self._cancel_or_quarantine(operation)
            raise WindowsMetadataNativeError("overlapped request write unresolved")
        count, _ = self._complete_io(operation)
        return count

    def read_single_frame(
        self,
        handle: int,
        process_handle: int,
        *,
        max_bytes: int,
        timeout_ms: int,
    ) -> bytes:
        if max_bytes != MAX_REPLY_FRAME_BYTES or timeout_ms <= 0:
            raise WindowsMetadataNativeError(
                "reply read bounds rejected",
                failure_stage="REPLY_READ_INIT_FAILED",
                failure_operation="read_bounds_check",
            )
        data = bytearray()
        stop_at = time.monotonic() + timeout_ms / 1000
        saw_newline = False
        while True:
            remaining = max(0, int((stop_at - time.monotonic()) * 1000))
            if remaining <= 0:
                raise WindowsMetadataNativeError(
                    "overlapped reply read timed out",
                    failure_stage="REPLY_IO_WAIT_FAILED",
                    failure_operation="deadline_check",
                    wait_result=_WAIT_TIMEOUT,
                )
            capacity = 1 if saw_newline else min(1024, max_bytes + 1 - len(data))
            operation = self._begin_io(handle, "READ", None, capacity)
            wait_ok, wait_code, wait_error, process_exited = (
                self._wait_io_or_process_status(operation, process_handle, remaining)
            )
            if not wait_ok:
                self._cancel_or_quarantine(operation)
                if process_exited:
                    raise WindowsMetadataNativeError(
                        "worker exited before reply I/O completed",
                        failure_stage="PROCESS_EXIT_BEFORE_COMPLETE_REPLY",
                        failure_operation="WaitForSingleObject",
                        wait_result=wait_code,
                        win32_error=wait_error,
                    )
                raise WindowsMetadataNativeError(
                    "overlapped reply read unresolved",
                    failure_stage="REPLY_IO_WAIT_FAILED",
                    failure_operation="WaitForMultipleObjects",
                    wait_result=wait_code,
                    win32_error=wait_error,
                )
            count, chunk = self._complete_io(
                operation, allow_broken_pipe_eof=saw_newline
            )
            if count == 0:
                if not saw_newline:
                    raise WindowsMetadataNativeError(
                        "reply frame ended before newline",
                        failure_stage="PROCESS_EXIT_BEFORE_COMPLETE_REPLY",
                        failure_operation="ReadFile",
                        win32_error=109 if operation[4] == "EOF" else None,
                    )
                return bytes(data)
            data.extend(chunk)
            if len(data) > max_bytes:
                raise WindowsMetadataNativeError(
                    "reply frame exceeded its byte bound",
                    failure_stage="REPLY_FRAME_VALIDATION_FAILED",
                    failure_operation="frame_size_bound",
                )
            if b"\n" in data:
                if data.count(b"\n") != 1 or not data.endswith(b"\n"):
                    raise WindowsMetadataNativeError(
                        "reply trailing frame rejected",
                        failure_stage="REPLY_FRAME_VALIDATION_FAILED",
                        failure_operation="trailing_bytes_rejected",
                    )
                saw_newline = True

    def resume_thread(self, thread_handle: int) -> int:
        previous = int(self._k32.ResumeThread(self._w.HANDLE(thread_handle)))
        if previous == 0xFFFFFFFF:
            raise self._error("ResumeThread")
        return previous

    def terminate_process(self, process_handle: int) -> None:
        if not self._k32.TerminateProcess(self._w.HANDLE(process_handle), 1):
            raise self._error("TerminateProcess")

    def terminate_job(self, job_handle: int) -> None:
        if not self._k32.TerminateJobObject(self._w.HANDLE(job_handle), 1):
            raise self._error("TerminateJobObject")

    def wait_process(self, process_handle: int, *, timeout_ms: int) -> bool:
        result = int(
            self._k32.WaitForSingleObject(self._w.HANDLE(process_handle), timeout_ms)
        )
        if result == 0:
            return True
        if result == 0x00000102:
            return False
        raise self._error("WaitForSingleObject(process)")

    def get_exit_code(self, process_handle: int) -> int:
        code = self._w.DWORD()
        if not self._k32.GetExitCodeProcess(
            self._w.HANDLE(process_handle), ctypes.byref(code)
        ):
            raise self._error("GetExitCodeProcess")
        return int(code.value)

    def tcp_table_ipv4(self) -> tuple[NativeTcpRow, ...]:
        size = self._w.ULONG(0)
        result = int(
            self._iphlpapi.GetExtendedTcpTable(None, ctypes.byref(size), False, 2, 5, 0)
        )
        if result == 232:
            return ()
        if result not in (0, 122) or size.value <= 0:
            raise self._error("GetExtendedTcpTable", result)
        buffer = ctypes.create_string_buffer(size.value)
        result = int(
            self._iphlpapi.GetExtendedTcpTable(
                buffer, ctypes.byref(size), False, 2, 5, 0
            )
        )
        if result != 0:
            raise self._error("GetExtendedTcpTable", result)
        count = struct.unpack_from("<I", buffer.raw, 0)[0]
        row_size = 24
        if count > (len(buffer.raw) - 4) // row_size:
            raise WindowsMetadataNativeError("IPv4 TCP table shape rejected")
        rows: list[NativeTcpRow] = []
        for index in range(count):
            state, local_address, local_port, _remote_address, _remote_port, pid = (
                struct.unpack_from("<IIIIII", buffer.raw, 4 + index * row_size)
            )
            rows.append(
                NativeTcpRow(
                    local_address=socket.inet_ntoa(struct.pack("<I", local_address)),
                    local_port=socket.ntohs(local_port & 0xFFFF),
                    process_id=pid,
                    state=state,
                )
            )
        return tuple(rows)

    def close_handle(self, handle: int) -> None:
        with _PENDING_IO_LOCK:
            if any(
                record.owner is self and record.operation[1] == handle
                for record in _PENDING_IO
            ):
                raise WindowsMetadataNativeError(
                    "event handle retained for unresolved overlapped I/O"
                )
            retained = next(
                (
                    record
                    for record in _RETAINED_NATIVE_HANDLES
                    if record.api is self and record.handle == handle
                ),
                None,
            )
            if retained is None:
                retained = _retain_native_handle(
                    self, handle, _NativeResourceKind.HANDLE
                )
            if retained is None:
                raise WindowsMetadataNativeError("handle result invalid")
            if retained.release_uncertain:
                raise WindowsMetadataNativeError("handle release remains uncertain")
            settled_closed = self._settle_quarantined_io()
            if handle in settled_closed:
                _remove_retained_resource(retained)
                return
            pending_records = [
                record
                for record in _PENDING_IO
                if record.owner is self and record.operation[0] == handle
            ]
            for record in pending_records:
                record.close_requested = True
            if pending_records:
                _remove_retained_resource(retained)
                raise WindowsMetadataNativeError(
                    "handle retained for unresolved overlapped I/O"
                )
            try:
                self._close_raw_handle(handle)
            except KeyboardInterrupt:
                retained.release_uncertain = True
                raise
            except Exception:
                raise
            _remove_retained_resource(retained)

    def _close_raw_handle(self, handle: int) -> None:
        if not self._k32.CloseHandle(self._w.HANDLE(handle)):
            raise self._error("CloseHandle")

    def _close_event_handle(self, handle: int) -> None:
        with _PENDING_IO_LOCK:
            if any(
                record.owner is self and record.operation[1] == handle
                for record in _PENDING_IO
            ):
                raise WindowsMetadataNativeError(
                    "event handle retained for unresolved overlapped I/O"
                )
            retained = _retain_native_handle(self, handle, _NativeResourceKind.HANDLE)
            if retained is None:
                raise WindowsMetadataNativeError("event handle result invalid")
            if retained.release_uncertain:
                raise WindowsMetadataNativeError(
                    "event handle release remains uncertain"
                )
            try:
                self._close_raw_handle(handle)
            except KeyboardInterrupt:
                retained.release_uncertain = True
                raise
            _remove_retained_resource(retained)

    def _begin_io(
        self, handle: int, kind: str, payload: bytes | None, size: int
    ) -> tuple[object, ...]:
        event = self._k32.CreateEventW(None, True, False, None)
        if not event:
            raise self._error(
                "CreateEventW",
                failure_stage="REPLY_READ_INIT_FAILED" if kind == "READ" else None,
            )
        overlapped = self._overlapped()
        overlapped.hEvent = event
        buffer = (
            ctypes.create_string_buffer(size)
            if payload is None
            else ctypes.create_string_buffer(payload, size)
        )
        operation = [
            handle,
            _handle_value(event),
            overlapped,
            buffer,
            kind,
            size,
            False,
        ]
        ctypes.set_last_error(0)
        if kind == "WRITE":
            succeeded = self._k32.WriteFile(
                self._w.HANDLE(handle),
                ctypes.cast(buffer, ctypes.c_void_p),
                size,
                None,
                ctypes.byref(overlapped),
            )
        else:
            succeeded = self._k32.ReadFile(
                self._w.HANDLE(handle),
                ctypes.cast(buffer, ctypes.c_void_p),
                size,
                None,
                ctypes.byref(overlapped),
            )
        error = ctypes.get_last_error()
        if succeeded:
            operation[6] = True
            return tuple(operation)
        if kind == "READ" and error == 109:
            self._close_event_handle(operation[1])
            return (handle, 0, overlapped, buffer, "EOF", 0, True)
        if error != 997:
            self._close_event_handle(operation[1])
            raise self._error(
                f"{kind.title()}File",
                error,
                failure_stage="REPLY_READ_INIT_FAILED" if kind == "READ" else None,
            )
        return tuple(operation)

    def _wait_io(self, operation: tuple[object, ...], timeout_ms: int) -> bool:
        if operation[1] == 0 or operation[6] is True:
            return True
        return (
            int(self._k32.WaitForSingleObject(self._w.HANDLE(operation[1]), timeout_ms))
            == 0
        )

    def _wait_io_or_process(
        self,
        operation: tuple[object, ...],
        process_handle: int,
        timeout_ms: int,
    ) -> bool:
        ok, _wait_code, _wait_error, _process_exited = self._wait_io_or_process_status(
            operation, process_handle, timeout_ms
        )
        return ok

    def _wait_io_or_process_status(
        self,
        operation: tuple[object, ...],
        process_handle: int,
        timeout_ms: int,
    ) -> tuple[bool, int | None, int | None, bool]:
        if operation[1] == 0 or operation[6] is True:
            return True, _WAIT_OBJECT_0, None, False
        handles = (self._w.HANDLE * 2)(
            self._w.HANDLE(operation[1]), self._w.HANDLE(process_handle)
        )
        wait_result = int(
            self._k32.WaitForMultipleObjects(2, handles, False, timeout_ms)
        )
        if wait_result == _WAIT_OBJECT_0:
            return True, wait_result, None, False
        if wait_result == _WAIT_OBJECT_1:
            # Process signaled while overlapped ReadFile was pending. Do not
            # accept the process signal as proof of I/O completion; wait on the
            # I/O event within a bounded drain window so buffered data or
            # ERROR_BROKEN_PIPE EOF is positively established via GetOverlappedResult.
            post_exit_ms = min(timeout_ms, _POST_EXIT_IO_DRAIN_MS)
            io_wait = int(
                self._k32.WaitForSingleObject(
                    self._w.HANDLE(operation[1]), post_exit_ms
                )
            )
            if io_wait == _WAIT_OBJECT_0:
                return True, io_wait, None, True
            io_error = ctypes.get_last_error() if io_wait == _WAIT_FAILED else None
            return False, io_wait, io_error, True
        wait_error = ctypes.get_last_error() if wait_result == _WAIT_FAILED else None
        return False, wait_result, wait_error, False

    def _complete_io(
        self,
        operation: tuple[object, ...],
        *,
        allow_broken_pipe_eof: bool = False,
    ) -> tuple[int, bytes]:
        handle, event, overlapped, buffer, kind, requested, _settled = operation
        if kind == "EOF":
            return 0, b""
        transferred = self._w.DWORD()
        if not self._k32.GetOverlappedResult(
            self._w.HANDLE(handle),
            ctypes.byref(overlapped),
            ctypes.byref(transferred),
            False,
        ):
            error = ctypes.get_last_error()
            if error == 996:  # ERROR_IO_INCOMPLETE: the buffer remains owned.
                self._retain_quarantined_io(operation)
                raise WindowsMetadataNativeError(
                    "overlapped completion remains unresolved",
                    failure_stage="REPLY_COMPLETION_FAILED" if kind == "READ" else None,
                    failure_operation="GetOverlappedResult",
                    win32_error=996,
                )
            self._close_event_handle(event)
            if error == 109 and kind == "READ":
                if allow_broken_pipe_eof:
                    return 0, b""
                raise self._error(
                    "GetOverlappedResult",
                    error,
                    failure_stage="PROCESS_EXIT_BEFORE_COMPLETE_REPLY",
                )
            raise self._error(
                "GetOverlappedResult",
                error,
                failure_stage="REPLY_COMPLETION_FAILED" if kind == "READ" else None,
            )
        count = int(transferred.value)
        if count > requested:
            self._close_event_handle(event)
            raise WindowsMetadataNativeError(
                "overlapped transfer count rejected",
                failure_stage="REPLY_COMPLETION_FAILED" if kind == "READ" else None,
                failure_operation="GetOverlappedResult",
            )
        data = bytes(buffer.raw[:count]) if kind == "READ" else b""
        self._close_event_handle(event)
        return count, data

    def _cancel_or_quarantine(self, operation: tuple[object, ...]) -> None:
        handle, event, overlapped, _buffer, _kind, _requested, _settled = operation
        if event == 0:
            return
        ctypes.set_last_error(0)
        cancelled = self._k32.CancelIoEx(
            self._w.HANDLE(handle), ctypes.byref(overlapped)
        )
        error = ctypes.get_last_error()
        if not cancelled and error != 1168:
            self._retain_quarantined_io(operation)
            return
        if int(self._k32.WaitForSingleObject(self._w.HANDLE(event), 0)) != 0:
            self._retain_quarantined_io(operation)
            return
        transferred = self._w.DWORD()
        if not self._k32.GetOverlappedResult(
            self._w.HANDLE(handle),
            ctypes.byref(overlapped),
            ctypes.byref(transferred),
            False,
        ):
            completion_error = ctypes.get_last_error()
            if completion_error == 996:
                self._retain_quarantined_io(operation)
                return
        self._close_event_handle(event)

    def _retain_quarantined_io(self, operation: tuple[object, ...]) -> None:
        # Keep this adapter plus the OVERLAPPED, event and buffer reachable even
        # if the higher-level attempt returns ambiguous cleanup.
        with _PENDING_IO_LOCK:
            if not any(
                record.owner is self and record.operation is operation
                for record in _PENDING_IO
            ):
                _PENDING_IO.append(_PendingNativeIO(self, operation))

    def _settle_quarantined_io(self) -> set[int]:
        closed_handles: set[int] = set()
        close_failed = False
        with _PENDING_IO_LOCK:
            for record in tuple(_PENDING_IO):
                if record.owner is not self:
                    continue
                operation = record.operation
                close_handle_when_settled = record.close_requested
                handle, event, overlapped, buffer, kind, requested, _settled = operation
                try:
                    if (
                        record.event_release_uncertain
                        or record.handle_release_uncertain
                    ):
                        continue
                    if not record.event_closed:
                        if (
                            int(self._k32.WaitForSingleObject(self._w.HANDLE(event), 0))
                            != 0
                        ):
                            continue
                        transferred = self._w.DWORD()
                        completed = self._k32.GetOverlappedResult(
                            self._w.HANDLE(handle),
                            ctypes.byref(overlapped),
                            ctypes.byref(transferred),
                            False,
                        )
                        if not completed and ctypes.get_last_error() == 996:
                            continue
                        try:
                            self._close_raw_handle(event)
                        except KeyboardInterrupt:
                            record.event_release_uncertain = True
                            raise
                        record.event_closed = True
                        record.operation = (
                            handle,
                            0,
                            overlapped,
                            buffer,
                            kind,
                            requested,
                            True,
                        )
                        closed_handles.add(event)
                    if close_handle_when_settled and not record.handle_closed:
                        try:
                            self._close_raw_handle(handle)
                        except KeyboardInterrupt:
                            record.handle_release_uncertain = True
                            raise
                        except Exception:
                            _retain_native_handle(
                                self, handle, _NativeResourceKind.PIPE
                            )
                            close_failed = True
                        else:
                            record.handle_closed = True
                            record.operation = (
                                0,
                                0,
                                overlapped,
                                buffer,
                                kind,
                                requested,
                                True,
                            )
                            closed_handles.add(handle)
                    if record in _PENDING_IO:
                        _PENDING_IO.remove(record)
                except Exception:
                    continue
        if close_failed:
            raise WindowsMetadataNativeError("quarantined handle cleanup unresolved")
        return closed_handles

    def _error(
        self,
        operation: str,
        code: int | None = None,
        *,
        failure_stage: str | None = None,
    ) -> WindowsMetadataNativeError:
        error = ctypes.get_last_error() if code is None else code
        return WindowsMetadataNativeError(
            f"{operation} failed with Win32 error {error}",
            failure_stage=failure_stage,
            failure_operation=operation,
            win32_error=error if type(error) is int else None,
        )


def _handle_value(value: object, *, allow_invalid: bool = False) -> int:
    raw = value.value if hasattr(value, "value") else value
    if type(raw) is not int:
        raise WindowsMetadataNativeError("Win32 handle result invalid")
    invalid = ctypes.c_void_p(-1).value
    if raw == invalid and allow_invalid:
        return raw
    return _require_handle(raw, "Win32")


def _raw_valid_handle(value: object) -> int | None:
    raw = value.value if hasattr(value, "value") else value
    invalid = ctypes.c_void_p(-1).value
    if type(raw) is not int or raw <= 0 or raw == invalid:
        return None
    return raw


def _quote_windows_arg(value: str) -> str:
    if type(value) is not str or "\x00" in value:
        raise WindowsMetadataNativeError("process argument rejected")
    if value and not any(char in value for char in ' \t\n\v"'):
        return value
    result = '"'
    slashes = 0
    for char in value:
        if char == "\\":
            slashes += 1
        elif char == '"':
            result += "\\" * (slashes * 2 + 1) + '"'
            slashes = 0
        else:
            result += "\\" * slashes + char
            slashes = 0
    result += "\\" * (slashes * 2) + '"'
    return result
