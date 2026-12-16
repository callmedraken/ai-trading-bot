"""Bot 2 Discord webhook notifier with strict ``[BOT 2 INTRADAY]`` branding.

Security & isolation invariants:
- Never logs, prints, or returns webhook URLs or tokens in records or errors.
- Injectable ``DiscordTransportProtocol`` keeps unit tests 100% offline.
- Defaults to disabled unless an explicit Discord webhook URL is supplied.
- Completely separate from Bot 1 (``src/trading_bot/portfolio_manager/``).
"""

from __future__ import annotations

import json
import urllib.request
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Final, Protocol

BOT2_DISCORD_PREFIX: Final[str] = "[BOT 2 INTRADAY]"
_ALLOWED_WEBHOOK_PREFIXES: Final[tuple[str, ...]] = (
    "https://discord.com/api/webhooks/",
    "https://discordapp.com/api/webhooks/",
)
_SEVERITY_COLORS: Final[dict[str, int]] = {
    "INFO": 0x2563EB,
    "WARNING": 0xD97706,
    "CRITICAL": 0xDC2626,
}


class DiscordTransportProtocol(Protocol):
    """Injectable HTTP transport for delivering Discord webhook JSON payloads."""

    def post_json(
        self,
        *,
        webhook_url: str,
        payload: Mapping[str, object],
        timeout_seconds: float,
    ) -> bool: ...


@dataclass(frozen=True, slots=True)
class AlertDeliveryRecord:
    """Sanitized delivery audit record (never contains webhook URLs or secrets)."""

    recorded_at_utc: datetime
    event_type: str
    severity: str
    headline: str
    delivered: bool
    reason: str


def is_valid_discord_webhook_url(url: str | None) -> bool:
    """Return True only for official HTTPS Discord webhook endpoints."""
    if not url or not isinstance(url, str):
        return False
    stripped = url.strip()
    return any(stripped.startswith(prefix) for prefix in _ALLOWED_WEBHOOK_PREFIXES)


def build_discord_payload(
    *,
    event_type: str,
    severity: str,
    summary: str,
    details: Mapping[str, str] | None = None,
    now_utc: datetime | None = None,
) -> dict[str, object]:
    """Construct a branded ``[BOT 2 INTRADAY]`` Discord webhook embed payload."""
    sev = severity.upper().strip() or "INFO"
    ts = (now_utc or datetime.now(UTC)).astimezone(UTC).isoformat()
    headline = f"{BOT2_DISCORD_PREFIX} [{sev}] {event_type}: {summary}"
    fields: list[dict[str, object]] = []
    if details:
        for key in sorted(details.keys()):
            fields.append(
                {
                    "name": str(key)[:256],
                    "value": str(details[key])[:1024],
                    "inline": True,
                }
            )
    return {
        "content": headline[:2000],
        "embeds": [
            {
                "title": f"{BOT2_DISCORD_PREFIX} {event_type}"[:256],
                "description": summary[:4096],
                "color": _SEVERITY_COLORS.get(sev, _SEVERITY_COLORS["INFO"]),
                "fields": fields[:25],
                "timestamp": ts,
            }
        ],
    }


class _UrllibDiscordTransport:
    """Standard-library HTTPS JSON poster used only when live webhook is enabled."""

    def post_json(
        self,
        *,
        webhook_url: str,
        payload: Mapping[str, object],
        timeout_seconds: float,
    ) -> bool:
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        req = urllib.request.Request(
            webhook_url,
            data=body,
            headers={
                "Content-Type": "application/json",
                "User-Agent": "AI-Trading-Bot-Intraday-Bot2/1.0",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout_seconds) as resp:  # noqa: S310
            return 200 <= int(resp.status) < 300


class IntradayDiscordNotifier:
    """Secret-safe Discord notifier implementing ``IntradayAlertSinkProtocol``."""

    def __init__(
        self,
        *,
        webhook_url: str | None = None,
        enabled: bool = True,
        timeout_seconds: float = 5.0,
        transport: DiscordTransportProtocol | None = None,
        max_history: int = 200,
    ) -> None:
        self._webhook_url = webhook_url.strip() if webhook_url else None
        self._enabled = enabled
        self._timeout_seconds = timeout_seconds
        self._transport: DiscordTransportProtocol = (
            transport if transport is not None else _UrllibDiscordTransport()
        )
        self._history: deque[AlertDeliveryRecord] = deque(maxlen=max_history)

    @property
    def history(self) -> tuple[AlertDeliveryRecord, ...]:
        return tuple(self._history)

    def emit(
        self,
        *,
        event_type: str,
        severity: str,
        summary: str,
        details: Mapping[str, str] | None = None,
    ) -> bool:
        """Send a ``[BOT 2 INTRADAY]`` alert without ever exposing secrets."""
        now_utc = datetime.now(UTC)
        payload = build_discord_payload(
            event_type=event_type,
            severity=severity,
            summary=summary,
            details=details,
            now_utc=now_utc,
        )
        headline = str(payload["content"])

        if not self._enabled:
            self._history.append(
                AlertDeliveryRecord(
                    recorded_at_utc=now_utc,
                    event_type=event_type,
                    severity=severity.upper(),
                    headline=headline,
                    delivered=False,
                    reason="NOTIFIER_DISABLED",
                )
            )
            return False

        if not is_valid_discord_webhook_url(self._webhook_url):
            self._history.append(
                AlertDeliveryRecord(
                    recorded_at_utc=now_utc,
                    event_type=event_type,
                    severity=severity.upper(),
                    headline=headline,
                    delivered=False,
                    reason="INVALID_OR_MISSING_WEBHOOK_URL",
                )
            )
            return False

        assert self._webhook_url is not None
        try:
            ok = bool(
                self._transport.post_json(
                    webhook_url=self._webhook_url,
                    payload=payload,
                    timeout_seconds=self._timeout_seconds,
                )
            )
            reason = "DELIVERED" if ok else "TRANSPORT_RETURNED_FALSE"
        except Exception:
            # Never propagate raw exception text that could include webhook URL.
            ok = False
            reason = "DELIVERY_EXCEPTION_REDACTED"

        self._history.append(
            AlertDeliveryRecord(
                recorded_at_utc=now_utc,
                event_type=event_type,
                severity=severity.upper(),
                headline=headline,
                delivered=ok,
                reason=reason,
            )
        )
        return ok
