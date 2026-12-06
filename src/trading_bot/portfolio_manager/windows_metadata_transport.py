"""One-session wire guard for the private PM metadata worker.

Only the pinned MCP origin and path are admitted.  One initial SSE GET may
support the SDK session; all other dispatches must be the initialize handshake
or caller-reserved, bounded ``tools/list`` requests.  OAuth/setup destinations
are not needed by this already-configured metadata observer and remain closed.
"""

from __future__ import annotations

import ipaddress
import json
from collections.abc import Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Final
from urllib.parse import urlsplit

from trading_bot.robinhood_mcp.sdk_transport import ROBINHOOD_TRADING_MCP_URL
from trading_bot.robinhood_mcp.windows_oauth import WindowsOAuthStorageError

METADATA_LIST_ATTEMPTS: Final = 20
METADATA_REQUEST_SECONDS: Final = 10.0
_MAX_CURSOR_BYTES: Final = 2048
_MCP_ENDPOINT = urlsplit(ROBINHOOD_TRADING_MCP_URL)


class MetadataTransportRejected(RuntimeError):
    """A PM metadata MCP request crossed the one-shot wire policy."""


class MetadataCredentialRejected(MetadataTransportRejected):
    """A token could not be loaded or failed the Stage 2 freshness policy."""


class MetadataHttpAuthorizationRejected(MetadataTransportRejected):
    """The provider returned HTTP 401 or 403."""


@dataclass(frozen=True, slots=True)
class LoopbackEndpoint:
    """Parent-selected fixed IPv4 loopback callback endpoint."""

    address: str
    port: int
    path: str

    def __post_init__(self) -> None:
        try:
            parsed = ipaddress.IPv4Address(self.address)
        except ipaddress.AddressValueError:
            raise ValueError("loopback endpoint address rejected") from None
        if (
            not parsed.is_loopback
            or type(self.port) is not int
            or not 1024 <= self.port <= 65535
            or type(self.path) is not str
            or self.path != "/robinhood/callback"
        ):
            raise ValueError("loopback endpoint rejected")

    @property
    def redirect_uri(self) -> str:
        return f"http://{self.address}:{self.port}{self.path}"

    @classmethod
    def from_redirect_uri(cls, value: str) -> LoopbackEndpoint:
        if type(value) is not str or len(value) > 2048:
            raise ValueError("loopback redirect URI rejected")
        try:
            parsed = urlsplit(value)
            port = parsed.port
        except ValueError:
            raise ValueError("loopback redirect URI rejected") from None
        if (
            parsed.scheme != "http"
            or parsed.hostname is None
            or port is None
            or parsed.query
            or parsed.fragment
            or parsed.username is not None
            or parsed.password is not None
            or value != f"http://{parsed.hostname}:{port}{parsed.path}"
        ):
            raise ValueError("loopback redirect URI rejected")
        return cls(parsed.hostname, port, parsed.path)


class MetadataWireGuard:
    """Reject duplicate/session-recovery or non-list MCP wire dispatches."""

    __slots__ = (
        "_deadline_ns",
        "_monotonic_ns",
        "_session_started",
        "_session_closed",
        "_failed",
        "_failure_reason",
        "_initialized",
        "_ready",
        "_request_ids",
        "_reserved_cursors",
        "_wire_cursors",
        "_sse_get_count",
        "_list_count",
    )

    def __init__(self, *, deadline_monotonic_ns: int, monotonic_ns) -> None:
        if (
            type(deadline_monotonic_ns) is not int
            or deadline_monotonic_ns <= 0
            or not callable(monotonic_ns)
        ):
            raise TypeError("metadata wire guard dependencies rejected")
        self._deadline_ns = deadline_monotonic_ns
        self._monotonic_ns = monotonic_ns
        self._session_started = False
        self._session_closed = False
        self._failed = False
        self._failure_reason: str | None = None
        self._initialized = False
        self._ready = False
        self._request_ids: set[tuple[type, object]] = set()
        self._reserved_cursors: set[str | None] = set()
        self._wire_cursors: set[str | None] = set()
        self._sse_get_count = 0
        self._list_count = 0

    @property
    def tools_list_attempts(self) -> int:
        return self._list_count

    @property
    def failed(self) -> bool:
        return self._failed

    @property
    def failure_reason(self) -> str | None:
        return self._failure_reason

    def begin_session(self) -> None:
        if self._session_started or self._session_closed or self._failed:
            self._reject()
        self._session_started = True

    def close_session(self) -> None:
        self._session_closed = True

    def fail(self, reason: str | None = None) -> None:
        self._failed = True
        if self._failure_reason is None:
            self._failure_reason = reason

    def request_timeout_seconds(self) -> float:
        remaining = self._remaining_seconds()
        return min(METADATA_REQUEST_SECONDS, remaining)

    async def before_http_request(self, request: object) -> None:
        """httpx2-compatible request hook; called before network dispatch."""
        if not self._session_started or self._session_closed or self._failed:
            self._reject()
        try:
            method = request.method
            url = str(request.url)
            headers = request.headers
            body = await request.aread()
        except Exception:
            self._reject()
        self._validate_request(method, url, body, headers)
        extensions = getattr(request, "extensions", None)
        if isinstance(extensions, dict):
            remaining = self.request_timeout_seconds()
            extensions["timeout"] = {
                "connect": remaining,
                "read": remaining,
                "write": remaining,
                "pool": remaining,
            }

    def validate_wire_request(
        self,
        method: str,
        url: str,
        body: bytes,
        *,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        """Pure seam used by fake-only tests before dispatch."""
        if not self._session_started or self._session_closed or self._failed:
            self._reject()
        self._validate_request(method, url, body, {} if headers is None else headers)

    def _validate_request(
        self, method: str, url: str, body: bytes, headers: object
    ) -> None:
        try:
            self._require_mcp_endpoint(url)
            self._accept_mcp_request(method, body, headers)
        except MetadataTransportRejected:
            self.fail("METADATA_WIRE_POLICY_REJECTED")
            raise

    def bounded_list_call(self, cursor: str | None) -> float:
        """Reserve one caller attempt and return its one-request timeout."""
        if (
            not self._session_started
            or self._session_closed
            or self._failed
            or len(self._reserved_cursors) >= METADATA_LIST_ATTEMPTS
            or cursor in self._reserved_cursors
        ):
            self._reject()
        try:
            self._validate_cursor(cursor)
        except MetadataTransportRejected:
            self.fail("METADATA_WIRE_POLICY_REJECTED")
            raise
        self._reserved_cursors.add(cursor)
        return self.request_timeout_seconds()

    def _accept_mcp_request(self, method: str, body: bytes, headers: object) -> None:
        if type(method) is not str:
            self._reject()
        if method.upper() == "GET":
            if (
                body
                or self._sse_get_count != 0
                or _contains_header(headers, "last-event-id")
            ):
                self._reject()
            self._sse_get_count += 1
            self._remaining_seconds()
            return
        if method.upper() != "POST":
            self._reject()
        if type(body) is not bytes or not body or len(body) > 16_384:
            self._reject()
        try:
            message = json.loads(body.decode("utf-8"), object_pairs_hook=_unique_object)
        except (UnicodeDecodeError, ValueError):
            self._reject()
        if type(message) is not dict or message.get("jsonrpc") != "2.0":
            self._reject()
        name = message.get("method")
        if name == "initialize":
            if set(message) != {"jsonrpc", "method", "id", "params"}:
                self._reject()
            params = message.get("params")
            # MCP 2.2 emits an empty _meta even in legacy handshake mode.
            if (
                type(params) is not dict
                or set(params)
                - {"protocolVersion", "capabilities", "clientInfo", "_meta"}
                or ("_meta" in params and params["_meta"] != {})
            ):
                self._reject()
            request_id = _request_id(message.get("id"))
            if self._initialized or self._ready:
                self._reject()
            self._remember_id(request_id)
            self._initialized = True
            return
        if name == "notifications/initialized":
            if (
                set(message) != {"jsonrpc", "method"}
                or not self._initialized
                or self._ready
            ):
                self._reject()
            self._ready = True
            return
        if name != "tools/list" or not self._ready:
            # This rejects tools/call, resume/reconnect methods, and all future
            # SDK methods before the HTTP request is sent.
            self._reject()
        request_id = _request_id(message.get("id"))
        if set(message) not in (
            {"jsonrpc", "method", "id"},
            {"jsonrpc", "method", "id", "params"},
        ):
            self._reject()
        self._remember_id(request_id)
        params = message.get("params", {})
        if type(params) is not dict or set(params) - {"cursor", "_meta"}:
            self._reject()
        cursor = params.get("cursor")
        self._validate_cursor(cursor)
        if (
            self._list_count >= METADATA_LIST_ATTEMPTS
            or cursor not in self._reserved_cursors
            or cursor in self._wire_cursors
        ):
            self._reject()
        self._wire_cursors.add(cursor)
        self._list_count += 1
        self._remaining_seconds()

    def _remember_id(self, request_id: tuple[type, object]) -> None:
        if request_id in self._request_ids:
            self._reject()
        self._request_ids.add(request_id)

    def _remaining_seconds(self) -> float:
        try:
            now = self._monotonic_ns()
        except Exception:
            now = None
        if type(now) is not int or now < 0 or now >= self._deadline_ns:
            self.fail("TOTAL_DEADLINE_EXCEEDED")
            raise MetadataTransportRejected("PM metadata deadline exceeded")
        return (self._deadline_ns - now) / 1_000_000_000

    @staticmethod
    def _validate_cursor(cursor: str | None) -> None:
        if cursor is not None and (
            type(cursor) is not str
            or not cursor
            or len(cursor.encode("utf-8")) > _MAX_CURSOR_BYTES
        ):
            raise MetadataTransportRejected("metadata cursor rejected")

    @staticmethod
    def _require_mcp_endpoint(value: str) -> None:
        try:
            parsed = urlsplit(value)
        except ValueError:
            raise MetadataTransportRejected("MCP endpoint rejected") from None
        if (
            parsed.scheme != _MCP_ENDPOINT.scheme
            or parsed.netloc != _MCP_ENDPOINT.netloc
            or parsed.path != _MCP_ENDPOINT.path
            or parsed.query
            or parsed.fragment
            or parsed.username is not None
            or parsed.password is not None
        ):
            raise MetadataTransportRejected("MCP endpoint rejected")

    def _reject(self) -> None:
        self.fail("METADATA_WIRE_POLICY_REJECTED")
        raise MetadataTransportRejected("PM metadata wire request rejected")


def _request_id(value: object) -> tuple[type, object]:
    if type(value) not in {int, str} or (type(value) is str and not value):
        raise MetadataTransportRejected("MCP request identity rejected")
    return type(value), value


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON field")
        result[key] = value
    return result


def _contains_header(headers: object, name: str) -> bool:
    if not isinstance(headers, Mapping):
        return False
    return any(type(key) is str and key.casefold() == name for key in headers)


_REVIEWED_TOKEN_TARGET: Final = "AITradingBot/Brokerage/Robinhood/MCP/OAuthTokens/v1"
_TOKEN_EXPIRY_SKEW_SECONDS: Final = 30
_DEFAULT_MAX_UNKNOWN_EXPIRY_AGE_SECONDS: Final = 3600
_WINDOWS_FILETIME_EPOCH: Final = datetime(1601, 1, 1, tzinfo=UTC)


def read_windows_credential_last_written_utc(target: str) -> datetime | None:
    """Read only the LastWritten UTC timestamp of a Windows generic credential.

    Never returns, logs, or exposes the credential secret blob; immediately frees
    the native CREDENTIALW allocation via CredFree.
    """
    import os

    if os.name != "nt" or type(target) is not str or not target:
        return None
    import ctypes
    from ctypes import wintypes

    class _CREDENTIALW(ctypes.Structure):
        _fields_ = [
            ("Flags", wintypes.DWORD),
            ("Type", wintypes.DWORD),
            ("TargetName", wintypes.LPWSTR),
            ("Comment", wintypes.LPWSTR),
            ("LastWritten", wintypes.FILETIME),
            ("CredentialBlobSize", wintypes.DWORD),
            ("CredentialBlob", ctypes.c_void_p),
            ("Persist", wintypes.DWORD),
            ("AttributeCount", wintypes.DWORD),
            ("Attributes", ctypes.c_void_p),
            ("TargetAlias", wintypes.LPWSTR),
            ("UserName", wintypes.LPWSTR),
        ]

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    advapi32.CredReadW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.POINTER(_CREDENTIALW)),
    ]
    advapi32.CredReadW.restype = wintypes.BOOL
    advapi32.CredFree.argtypes = [ctypes.c_void_p]
    advapi32.CredFree.restype = None

    cred_ptr = ctypes.POINTER(_CREDENTIALW)()
    ok = advapi32.CredReadW(target, 1, 0, ctypes.byref(cred_ptr))
    if not ok or not cred_ptr:
        return None
    try:
        ft = cred_ptr.contents.LastWritten
        ticks = (int(ft.dwHighDateTime) << 32) | int(ft.dwLowDateTime)
        if ticks <= 0:
            return None
        return _WINDOWS_FILETIME_EPOCH + timedelta(microseconds=ticks / 10)
    finally:
        advapi32.CredFree(cred_ptr)


try:
    import httpx2 as _httpx2_mod

    _Httpx2AuthBase: type = _httpx2_mod.Auth
except Exception:  # pragma: no cover - fallback when httpx2 is absent
    _Httpx2AuthBase = object


_TOKEN_FUTURE_SKEW_SECONDS: Final = 60


def evaluate_stage2_token_freshness(
    *,
    tokens: object,
    last_written_utc: datetime | None,
    now_utc: datetime,
    require_freshness_timestamp: bool = True,
    max_unknown_expiry_age_seconds: int = _DEFAULT_MAX_UNKNOWN_EXPIRY_AGE_SECONDS,
) -> tuple[int | None, str]:
    """Shared Stage 1 READY and Stage 2 Stage2TokenOnlyAuth freshness policy.

    Validates token text, Bearer type, expires_in bounds, non-future Windows
    Credential LastWritten timestamp, and non-expiration. Never invents expiry
    from an opaque token string. Raises MetadataTransportRejected on any breach.
    """
    access_token = getattr(tokens, "access_token", None) if tokens is not None else None
    token_type = getattr(tokens, "token_type", None) if tokens is not None else None
    if (
        type(access_token) is not str
        or not access_token.strip()
        or any(ch in access_token for ch in "\r\n\x00")
        or type(token_type) is not str
        or token_type.lower() != "bearer"
    ):
        raise MetadataCredentialRejected(
            "stage 2 pre-authorized bearer token missing or invalid"
        )
    if not isinstance(now_utc, datetime):
        raise MetadataCredentialRejected("stage 2 clock unavailable")
    now = (
        now_utc.replace(tzinfo=UTC)
        if now_utc.tzinfo is None
        else now_utc.astimezone(UTC)
    )

    written_utc: datetime | None = None
    if isinstance(last_written_utc, datetime):
        written_utc = (
            last_written_utc.replace(tzinfo=UTC)
            if last_written_utc.tzinfo is None
            else last_written_utc.astimezone(UTC)
        )
        if written_utc > now + timedelta(seconds=_TOKEN_FUTURE_SKEW_SECONDS):
            raise MetadataCredentialRejected(
                "stage 2 credential timestamp is in the future; refresh is disabled"
            )
    elif require_freshness_timestamp:
        raise MetadataCredentialRejected(
            "stage 2 token freshness timestamp unavailable; refresh is disabled"
        )

    expires_in = getattr(tokens, "expires_in", None)
    if expires_in is not None:
        if type(expires_in) is not int or expires_in <= 0:
            raise MetadataCredentialRejected(
                "stage 2 token expires_in is non-positive; refresh is disabled"
            )
        if written_utc is not None:
            skew = min(_TOKEN_EXPIRY_SKEW_SECONDS, max(0, expires_in // 10))
            expires_at = written_utc + timedelta(seconds=expires_in - skew)
            if now >= expires_at:
                raise MetadataCredentialRejected(
                    "stage 2 stored access token expired; run Stage 1 OAuth readiness"
                )
            return expires_in, "WINDOWS_CREDENTIAL_LAST_WRITTEN_PLUS_EXPIRES_IN"
        return expires_in, "RELATIVE_EXPIRES_IN_ONLY_NO_LAST_WRITTEN_TIMESTAMP"

    if written_utc is not None:
        if (now - written_utc).total_seconds() >= max_unknown_expiry_age_seconds:
            raise MetadataCredentialRejected(
                "stage 2 token without expires_in exceeded max age; run Stage 1"
            )
        return (
            None,
            "WINDOWS_CREDENTIAL_LAST_WRITTEN_MAX_AGE_SERVER_401_403_AUTHORITATIVE",
        )
    return None, "NO_EXPIRES_IN_REPORTED_SERVER_401_403_AUTHORITATIVE"


class Stage2TokenOnlyAuth(_Httpx2AuthBase):
    """Token-only, refresh-disabled httpx2.Auth for Stage 2 metadata workers.

    Subclasses httpx2.Auth so httpx2.AsyncClient(auth=...) accepts it directly.
    Reads a pre-authorized Bearer token from an injected TokenStorage, enforces
    the shared Stage 1/2 freshness policy against OAuthToken.expires_in +
    Windows Credential LastWritten metadata, and fails closed on missing,
    expired, future-timestamped, or malformed tokens or HTTP 401/403 with zero
    refresh, zero OAuth discovery, zero client registration, and zero browser
    or loopback activity.
    """

    def __init__(
        self,
        storage: object,
        *,
        token_target: str = _REVIEWED_TOKEN_TARGET,
        last_written_reader: Callable[[str], datetime | None] | None = None,
        now_utc: Callable[[], datetime] | None = None,
        require_freshness_timestamp: bool = True,
        max_unknown_expiry_age_seconds: int = _DEFAULT_MAX_UNKNOWN_EXPIRY_AGE_SECONDS,
    ) -> None:
        if not callable(getattr(storage, "get_tokens", None)):
            raise TypeError("token storage with async get_tokens() required")
        self._storage = storage
        self._token_target = token_target
        self._last_written_reader = (
            read_windows_credential_last_written_utc
            if last_written_reader is None
            else last_written_reader
        )
        self._now_utc = (lambda: datetime.now(UTC)) if now_utc is None else now_utc
        self._require_freshness_timestamp = bool(require_freshness_timestamp)
        self._max_unknown_expiry_age_seconds = int(max_unknown_expiry_age_seconds)

    def _validate_token_freshness(self, tokens: object) -> None:
        evaluate_stage2_token_freshness(
            tokens=tokens,
            last_written_utc=self._last_written_reader(self._token_target),
            now_utc=self._now_utc(),
            require_freshness_timestamp=self._require_freshness_timestamp,
            max_unknown_expiry_age_seconds=self._max_unknown_expiry_age_seconds,
        )

    async def async_auth_flow(self, request):
        try:
            tokens = await self._storage.get_tokens()
            self._validate_token_freshness(tokens)
            request.headers["Authorization"] = f"Bearer {tokens.access_token}"
        except (WindowsOAuthStorageError, OSError, UnicodeError):
            raise MetadataCredentialRejected("stage 2 credential rejected") from None
        response = yield request
        status = getattr(response, "status_code", None)
        if status in {401, 403}:
            raise MetadataHttpAuthorizationRejected(
                "stage 2 bearer token rejected; refresh is disabled"
            )


@asynccontextmanager
async def open_guarded_robinhood_client(oauth_auth: object, guard: MetadataWireGuard):
    """Open one standard MCP session with the PM wire guard installed."""
    guard.begin_session()
    try:
        import httpx2
        from mcp import Client
        from mcp.client.streamable_http import streamable_http_client
    except ImportError:
        guard.fail("METADATA_DEPENDENCY_IMPORT_FAILED")
        guard.close_session()
        raise RuntimeError("reviewed MCP dependencies are unavailable") from None

    class _GuardedAsyncClient(httpx2.AsyncClient):
        async def send(self, request, **kwargs):
            # SDK background tasks may handle HTTP errors without re-raising
            # them at the session boundary. Record only fixed reason codes.
            try:
                return await super().send(request, **kwargs)
            except MetadataCredentialRejected:
                guard.fail("METADATA_CREDENTIAL_REJECTED")
                raise
            except MetadataHttpAuthorizationRejected:
                guard.fail("METADATA_HTTP_AUTHORIZATION_REJECTED")
                raise
            except httpx2.TransportError:
                guard.fail("METADATA_HTTP_TRANSPORT_FAILED")
                raise
            except ImportError:
                guard.fail("METADATA_DEPENDENCY_IMPORT_FAILED")
                raise

    phase = "METADATA_SDK_COMPOSITION_FAILED"
    try:
        async with _GuardedAsyncClient(
            auth=oauth_auth,
            event_hooks={"request": [guard.before_http_request]},
            trust_env=False,
        ) as http_client:
            stream = streamable_http_client(
                ROBINHOOD_TRADING_MCP_URL,
                http_client=http_client,
                terminate_on_close=False,
            )
            # mcp>=2.2 defaults Client.mode to "auto" (which probes server/discover
            # before initialize). Pin mode="legacy" when supported so only
            # initialize + notifications/initialized + tools/list cross
            # MetadataWireGuard.
            import inspect

            client_kwargs: dict[str, object] = {}
            if "mode" in inspect.signature(Client).parameters:
                client_kwargs["mode"] = "legacy"
            client_context = Client(stream, **client_kwargs)
            phase = "METADATA_MCP_INITIALIZE_FAILED"
            async with client_context as client:
                phase = "METADATA_PAGINATION_FAILED"
                yield client
    except ImportError:
        guard.fail("METADATA_DEPENDENCY_IMPORT_FAILED")
        raise
    except Exception as exc:
        if isinstance(exc, BaseExceptionGroup) and exc.subgroup(ImportError):
            phase = "METADATA_DEPENDENCY_IMPORT_FAILED"
        guard.fail(phase)
        raise
    except BaseException:
        guard.fail()
        raise
    finally:
        guard.close_session()
