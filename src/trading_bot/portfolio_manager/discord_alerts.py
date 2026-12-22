"""Optional secret-safe Discord webhook alerts for Portfolio Manager (PM-UNATTENDED-4).

Security and Architecture 147 invariants:
- The Discord webhook URL is stored exclusively in Windows Credential Manager
  (``advapi32`` ``CredReadW`` / ``CredWriteW`` / ``CredDeleteW``) — never in
  ``config/``, ``state/``, ``logs/``, or ``user_preferences.json``.
- Strict URL validation allows only HTTPS Discord webhook endpoints
  (``https://discord.com/api/webhooks/...`` or
  ``https://discordapp.com/api/webhooks/...``) with no query string or fragment.
- All outgoing text and error messages are scrubbed so webhook URLs, bearer
  tokens, or raw account numbers are never leaked.
- Delivery is bounded (5s timeout) and fail-soft: alert failures never raise
  into or disrupt live order execution or reconciliation.
"""

from __future__ import annotations

import ctypes
import json
import os
import re
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Final, Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

DISCORD_WEBHOOK_CREDENTIAL_TARGET: Final[str] = "AI_TRADING_BOT_PM_DISCORD_WEBHOOK_V1"
CRED_TYPE_GENERIC: Final[int] = 1
CRED_PERSIST_LOCAL_MACHINE: Final[int] = 2
CRED_MAX_CREDENTIAL_BLOB_SIZE: Final[int] = 5 * 512
DEFAULT_DISCORD_TIMEOUT_SECONDS: Final[float] = 5.0
MAX_DISCORD_CONTENT_LENGTH: Final[int] = 1900

_ALLOWED_HOSTS: Final[frozenset[str]] = frozenset({"discord.com", "discordapp.com"})
_WEBHOOK_PATH_RE: Final[re.Pattern[str]] = re.compile(
    r"^/api(?:/v\d+)?/webhooks/\d{15,22}/[A-Za-z0-9._-]{20,128}$"
)
_WEBHOOK_URL_SCAN_RE: Final[re.Pattern[str]] = re.compile(
    r"https?://(?:discord\.com|discordapp\.com)/api(?:/v\d+)?/webhooks/\d+/[A-Za-z0-9._-]+",
    re.IGNORECASE,
)
_BEARER_SCAN_RE: Final[re.Pattern[str]] = re.compile(
    r"(?i)\b(bearer\s+)[A-Za-z0-9._~+/=-]{8,}"
)
_ACCOUNT_NUM_SCAN_RE: Final[re.Pattern[str]] = re.compile(
    r'(?i)("?(?:account_number|accountNumber)"?\s*[:=]\s*"?)[A-Za-z0-9_-]{6,20}("?)'
)


class DiscordAlertError(ValueError):
    """Fail-closed validation or credential-storage error for Discord alerts."""


class AlertSeverity(StrEnum):
    """Severity level for Portfolio Manager operational alerts."""

    INFO = "INFO"
    WARNING = "WARNING"
    CRITICAL = "CRITICAL"


class AlertCategory(StrEnum):
    """Structured category for Portfolio Manager operational alerts."""

    SESSION_SUMMARY = "SESSION_SUMMARY"
    PRE_OPEN_WARNING = "PRE_OPEN_WARNING"
    ARMING_EXPIRY = "ARMING_EXPIRY"
    CRITICAL_HALT = "CRITICAL_HALT"
    TEST_ALERT = "TEST_ALERT"


@dataclass(frozen=True, slots=True)
class AlertEvent:
    """Secret-free operational alert event."""

    category: AlertCategory
    severity: AlertSeverity
    title: str
    message: str


@dataclass(frozen=True, slots=True)
class AlertDeliveryResult:
    """Outcome of a bounded Discord webhook alert delivery attempt."""

    sent: bool
    skipped: bool = False
    status_code: int | None = None
    error: str | None = None


class WebhookSecretBackend(Protocol):
    """Abstract secret-store backend for Windows Credential Manager or test doubles."""

    def read_secret(self, target: str) -> str | None: ...

    def write_secret(self, target: str, value: str) -> None: ...

    def delete_secret(self, target: str) -> bool: ...


def validate_discord_webhook_url(url: str) -> str:
    """Validate and return a canonical HTTPS Discord webhook URL."""
    if not isinstance(url, str):
        raise DiscordAlertError("DISCORD_WEBHOOK_URL_NOT_STRING")
    cleaned = url.strip()
    if not cleaned or any(ch.isspace() for ch in cleaned):
        raise DiscordAlertError("DISCORD_WEBHOOK_URL_INVALID")
    parts = urlsplit(cleaned)
    if parts.scheme.lower() != "https":
        raise DiscordAlertError("DISCORD_WEBHOOK_HTTPS_REQUIRED")
    host = (parts.hostname or "").lower()
    if host not in _ALLOWED_HOSTS or parts.port is not None:
        raise DiscordAlertError("DISCORD_WEBHOOK_HOST_NOT_ALLOWED")
    if parts.username or parts.password:
        raise DiscordAlertError("DISCORD_WEBHOOK_USERINFO_FORBIDDEN")
    if parts.query or parts.fragment:
        raise DiscordAlertError("DISCORD_WEBHOOK_QUERY_FORBIDDEN")
    if _WEBHOOK_PATH_RE.fullmatch(parts.path) is None:
        raise DiscordAlertError("DISCORD_WEBHOOK_PATH_INVALID")
    return f"https://{host}{parts.path}"


def redact_discord_webhook_url(url: str) -> str:
    """Replace the secret webhook token with ``<redacted>``."""
    if not isinstance(url, str):
        return "<redacted>"
    return _WEBHOOK_URL_SCAN_RE.sub(
        lambda m: m.group(0).rsplit("/", 1)[0] + "/<redacted>",
        url,
    )


def sanitize_alert_text(text: str) -> str:
    """Scrub webhook URLs, bearer tokens, and raw account numbers from text."""
    cleaned = redact_discord_webhook_url(str(text))
    cleaned = _BEARER_SCAN_RE.sub(r"\1<redacted>", cleaned)
    cleaned = _ACCOUNT_NUM_SCAN_RE.sub(r"\1<redacted>\2", cleaned)
    return cleaned


def _zero(blob: bytearray) -> None:
    for idx in range(len(blob)):
        blob[idx] = 0


class WindowsCredentialWebhookBackend:
    """Windows Credential Manager generic record store for the Discord webhook."""

    def __init__(self) -> None:
        if os.name != "nt":
            raise DiscordAlertError("WINDOWS_CREDENTIAL_STORE_UNAVAILABLE")
        from ctypes import wintypes

        class Credential(ctypes.Structure):
            _fields_ = [
                ("Flags", wintypes.DWORD),
                ("Type", wintypes.DWORD),
                ("TargetName", wintypes.LPWSTR),
                ("Comment", wintypes.LPWSTR),
                ("LastWritten", wintypes.FILETIME),
                ("CredentialBlobSize", wintypes.DWORD),
                ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
                ("Persist", wintypes.DWORD),
                ("AttributeCount", wintypes.DWORD),
                ("Attributes", ctypes.c_void_p),
                ("TargetAlias", wintypes.LPWSTR),
                ("UserName", wintypes.LPWSTR),
            ]

        self._credential = Credential
        self._api = ctypes.WinDLL("advapi32", use_last_error=True)
        pointer = ctypes.POINTER(Credential)
        self._api.CredReadW.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.POINTER(pointer),
        ]
        self._api.CredReadW.restype = wintypes.BOOL
        self._api.CredWriteW.argtypes = [pointer, wintypes.DWORD]
        self._api.CredWriteW.restype = wintypes.BOOL
        self._api.CredDeleteW.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
        ]
        self._api.CredDeleteW.restype = wintypes.BOOL
        self._api.CredFree.argtypes = [ctypes.c_void_p]
        self._api.CredFree.restype = None

    def read_secret(self, target: str) -> str | None:
        pointer = ctypes.POINTER(self._credential)()
        blob = bytearray()
        try:
            if not self._api.CredReadW(
                target, CRED_TYPE_GENERIC, 0, ctypes.byref(pointer)
            ):
                if ctypes.get_last_error() == 1168:  # ERROR_NOT_FOUND
                    return None
                raise DiscordAlertError("WINDOWS_CREDENTIAL_READ_FAILED")
            record = pointer.contents
            size = int(record.CredentialBlobSize)
            if size <= 0 or size > CRED_MAX_CREDENTIAL_BLOB_SIZE:
                raise DiscordAlertError("WINDOWS_CREDENTIAL_BLOB_INVALID")
            blob = bytearray(size)
            dest = (ctypes.c_ubyte * size).from_buffer(blob)
            ctypes.memmove(dest, record.CredentialBlob, size)
            return blob.decode("utf-8")
        finally:
            _zero(blob)
            if pointer:
                self._api.CredFree(pointer)

    def write_secret(self, target: str, value: str) -> None:
        encoded = bytearray(value.encode("utf-8"))
        try:
            if not (0 < len(encoded) <= CRED_MAX_CREDENTIAL_BLOB_SIZE):
                raise DiscordAlertError("WINDOWS_CREDENTIAL_BLOB_INVALID")
            buf = (ctypes.c_ubyte * len(encoded)).from_buffer(encoded)
            cred = self._credential()
            cred.Type = CRED_TYPE_GENERIC
            cred.TargetName = target
            cred.CredentialBlobSize = len(encoded)
            cred.CredentialBlob = ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte))
            cred.Persist = CRED_PERSIST_LOCAL_MACHINE
            cred.UserName = "PortfolioManager"
            if not self._api.CredWriteW(ctypes.byref(cred), 0):
                raise DiscordAlertError("WINDOWS_CREDENTIAL_WRITE_FAILED")
        finally:
            _zero(encoded)

    def delete_secret(self, target: str) -> bool:
        if not self._api.CredDeleteW(target, CRED_TYPE_GENERIC, 0):
            if ctypes.get_last_error() == 1168:  # ERROR_NOT_FOUND
                return False
            raise DiscordAlertError("WINDOWS_CREDENTIAL_DELETE_FAILED")
        return True


class DiscordWebhookSecretStore:
    """Secret-safe store for the optional Portfolio Manager Discord webhook."""

    def __init__(
        self,
        *,
        backend: WebhookSecretBackend | None = None,
        target: str = DISCORD_WEBHOOK_CREDENTIAL_TARGET,
    ) -> None:
        self._backend = backend
        self._target = target

    def _resolve_backend(self) -> WebhookSecretBackend | None:
        if self._backend is not None:
            return self._backend
        if os.name != "nt" or os.environ.get("PYTEST_CURRENT_TEST"):
            return None
        self._backend = WindowsCredentialWebhookBackend()
        return self._backend

    def is_configured(self) -> bool:
        """Return True if a valid Discord webhook URL is currently stored."""
        try:
            return self.read_webhook_url() is not None
        except DiscordAlertError:
            return False

    def read_webhook_url(self) -> str | None:
        """Read and validate the stored Discord webhook URL, or return None."""
        backend = self._resolve_backend()
        if backend is None:
            return None
        raw = backend.read_secret(self._target)
        if raw is None:
            return None
        return validate_discord_webhook_url(raw)

    def save_webhook_url(self, url: str) -> None:
        """Validate and store the Discord webhook URL in Windows Credential Manager."""
        validated = validate_discord_webhook_url(url)
        backend = self._resolve_backend()
        if backend is None:
            raise DiscordAlertError("WINDOWS_CREDENTIAL_STORE_UNAVAILABLE")
        backend.write_secret(self._target, validated)

    def delete_webhook_url(self) -> bool:
        """Remove the stored Discord webhook URL."""
        backend = self._resolve_backend()
        if backend is None:
            return False
        return backend.delete_secret(self._target)


def _default_http_post(
    url: str,
    payload_bytes: bytes,
    timeout_seconds: float,
) -> int:
    if os.environ.get("PYTEST_CURRENT_TEST"):
        raise DiscordAlertError("DISCORD_HTTP_DISABLED_UNDER_PYTEST")
    request = Request(
        url=url,
        data=payload_bytes,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "User-Agent": "PortfolioManagerBot/1.0",
        },
    )
    with urlopen(request, timeout=timeout_seconds) as response:  # noqa: S310
        return int(getattr(response, "status", 204))


class DiscordAlertNotifier:
    """Bounded, fail-soft Discord webhook notifier for unattended PM events."""

    def __init__(
        self,
        *,
        secret_store: DiscordWebhookSecretStore | None = None,
        http_post_fn: Callable[[str, bytes, float], int] | None = None,
        timeout_seconds: float = DEFAULT_DISCORD_TIMEOUT_SECONDS,
        bot_tag: str = "[BOT 1 PM]",
    ) -> None:
        self._secret_store = (
            DiscordWebhookSecretStore() if secret_store is None else secret_store
        )
        self._http_post_fn = (
            _default_http_post if http_post_fn is None else http_post_fn
        )
        self._timeout_seconds = float(timeout_seconds)
        self._bot_tag = bot_tag.strip()

    def format_content(self, event: AlertEvent) -> str:
        """Build a secret-scrubbed, length-bounded Discord message body."""
        tag_prefix = f"{self._bot_tag} " if self._bot_tag else ""
        prefix = f"{tag_prefix}[{event.severity.value} | {event.category.value}]"
        title = sanitize_alert_text(event.title).strip()
        body = sanitize_alert_text(event.message).strip()
        combined = f"**{prefix} {title}**\n{body}"
        if len(combined) > MAX_DISCORD_CONTENT_LENGTH:
            combined = combined[: MAX_DISCORD_CONTENT_LENGTH - 3] + "..."
        return combined

    def send_alert(self, event: AlertEvent) -> AlertDeliveryResult:
        """Send an alert if a webhook is configured. Never raises on failure."""
        try:
            webhook_url = self._secret_store.read_webhook_url()
        except DiscordAlertError as exc:
            return AlertDeliveryResult(
                sent=False,
                skipped=True,
                error=sanitize_alert_text(str(exc)),
            )
        if webhook_url is None:
            return AlertDeliveryResult(sent=False, skipped=True)

        content = self.format_content(event)
        payload = json.dumps({"content": content}).encode("utf-8")
        try:
            status = self._http_post_fn(webhook_url, payload, self._timeout_seconds)
            if 200 <= status < 300:
                return AlertDeliveryResult(sent=True, status_code=status)
            return AlertDeliveryResult(
                sent=False,
                status_code=status,
                error=f"DISCORD_HTTP_STATUS:{status}",
            )
        except HTTPError as exc:
            return AlertDeliveryResult(
                sent=False,
                status_code=int(getattr(exc, "code", 0) or 0) or None,
                error=f"DISCORD_HTTP_ERROR:{getattr(exc, 'code', 'unknown')}",
            )
        except (URLError, TimeoutError, OSError) as exc:
            return AlertDeliveryResult(
                sent=False,
                error=sanitize_alert_text(
                    f"DISCORD_NETWORK_ERROR:{type(exc).__name__}"
                ),
            )
        except Exception as exc:  # noqa: BLE001
            return AlertDeliveryResult(
                sent=False,
                error=sanitize_alert_text(f"DISCORD_ALERT_ERROR:{type(exc).__name__}"),
            )

    def send_test_alert(self) -> AlertDeliveryResult:
        """Send a zero-order test notification to verify webhook delivery."""
        return self.send_alert(
            AlertEvent(
                category=AlertCategory.TEST_ALERT,
                severity=AlertSeverity.INFO,
                title="Portfolio Manager Test Alert",
                message=(
                    "Discord webhook connection verified "
                    "(read-only test, 0 orders placed)."
                ),
            )
        )


__all__ = [
    "AlertCategory",
    "AlertDeliveryResult",
    "AlertEvent",
    "AlertSeverity",
    "DEFAULT_DISCORD_TIMEOUT_SECONDS",
    "DISCORD_WEBHOOK_CREDENTIAL_TARGET",
    "DiscordAlertError",
    "DiscordAlertNotifier",
    "DiscordWebhookSecretStore",
    "MAX_DISCORD_CONTENT_LENGTH",
    "WebhookSecretBackend",
    "WindowsCredentialWebhookBackend",
    "redact_discord_webhook_url",
    "sanitize_alert_text",
    "validate_discord_webhook_url",
]
