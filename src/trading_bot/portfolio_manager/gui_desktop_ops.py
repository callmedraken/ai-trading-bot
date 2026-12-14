"""Always-on desktop reliability helpers for PortfolioManager.exe (Phase 3).

Provides cross-platform (Windows + POSIX CI) operational building blocks:
- ``SingleInstanceLock``: OS-level non-blocking exclusive lock on
  ``<data_root>/state/portfolio_manager.lock`` preventing duplicate instances.
- ``DesktopOperationalLogger`` & ``read_recent_log_lines``: secret-redacted
  structured rotating log file (``5 MB x 5``) in ``<data_root>/logs/``.
- Optional Windows Startup launcher helper (``install_startup_shortcut`` /
  ``remove_startup_shortcut``) that strictly boots in disarmed
  ``READ_ONLY_SHADOW`` mode (never auto-arming live trading on reboot).
"""

from __future__ import annotations

import logging
import os
import re
from datetime import UTC, datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Final

from trading_bot.portfolio_manager.gui_preferences import (
    DEFAULT_PM_DATA_ROOT,
    resolve_data_dirs,
)

LOG_FILENAME: Final[str] = "portfolio_manager.log"
LOCK_FILENAME: Final[str] = "portfolio_manager.lock"
STARTUP_SCRIPT_NAME: Final[str] = "PortfolioManagerShadowStartup.cmd"
DEFAULT_LOG_MAX_BYTES: Final[int] = 5 * 1024 * 1024
DEFAULT_LOG_BACKUP_COUNT: Final[int] = 5

_SECRET_KV_RE: Final[re.Pattern[str]] = re.compile(
    r"(?i)\b(access_token|refresh_token|id_token|api_key|api_secret|"
    r"secret_key|password|authorization|bearer|token)\s*([:=]\s*)([^\s,;\"']+)"
)
_BEARER_RE: Final[re.Pattern[str]] = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._\-+/=]+")
_RAW_ACCOUNT_RE: Final[re.Pattern[str]] = re.compile(
    r"(?i)\b(account_number|account_id)\s*([:=]\s*)([A-Za-z0-9\-]{6,20})"
)


class SingleInstanceLockError(RuntimeError):
    """Raised when another Portfolio Manager instance already holds the lock."""


def redact_operational_text(text: str) -> str:
    """Scrub tokens, secrets, and raw account numbers from log text."""
    cleaned = _BEARER_RE.sub("Bearer [REDACTED]", str(text))
    cleaned = _SECRET_KV_RE.sub(r"\1\2[REDACTED]", cleaned)
    cleaned = _RAW_ACCOUNT_RE.sub(r"\1\2[REDACTED]", cleaned)
    return cleaned.replace("\r", " ").replace("\n", " ").strip()


class SingleInstanceLock:
    """OS-enforced non-blocking exclusive lock preventing duplicate app launches."""

    def __init__(self, data_root: str | Path = DEFAULT_PM_DATA_ROOT) -> None:
        dirs = resolve_data_dirs(data_root)
        dirs.ensure_exists()
        self._lock_path = dirs.state_dir / LOCK_FILENAME
        self._fd: int | None = None

    @property
    def lock_path(self) -> Path:
        return self._lock_path

    @property
    def acquired(self) -> bool:
        return self._fd is not None

    def acquire(self) -> None:
        """Acquire exclusive lock or raise ``SingleInstanceLockError``."""
        if self._fd is not None:
            return
        self._lock_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(
            str(self._lock_path),
            os.O_RDWR | os.O_CREAT,
            0o600,
        )
        try:
            if os.name == "nt":
                import msvcrt

                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            os.lseek(fd, 0, os.SEEK_SET)
            os.ftruncate(fd, 0)
            os.write(fd, f"pid={os.getpid()}\n".encode("ascii"))
        except OSError as exc:
            os.close(fd)
            raise SingleInstanceLockError("PORTFOLIO_MANAGER_ALREADY_RUNNING") from exc
        self._fd = fd

    def release(self) -> None:
        """Release the OS lock cleanly."""
        if self._fd is None:
            return
        fd = self._fd
        self._fd = None
        try:
            if os.name == "nt":
                import msvcrt

                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        finally:
            os.close(fd)

    def __enter__(self) -> SingleInstanceLock:
        self.acquire()
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.release()


class DesktopOperationalLogger:
    """Secret-redacted rotating operational log writer for the desktop app."""

    def __init__(
        self,
        data_root: str | Path = DEFAULT_PM_DATA_ROOT,
        *,
        max_bytes: int = DEFAULT_LOG_MAX_BYTES,
        backup_count: int = DEFAULT_LOG_BACKUP_COUNT,
    ) -> None:
        dirs = resolve_data_dirs(data_root)
        dirs.ensure_exists()
        self._log_path = dirs.logs_dir / LOG_FILENAME
        self._handler = RotatingFileHandler(
            filename=str(self._log_path),
            maxBytes=max_bytes,
            backupCount=backup_count,
            encoding="utf-8",
        )
        self._handler.setFormatter(logging.Formatter("%(message)s"))
        self._logger = logging.getLogger(f"pm.desktop.ops.{id(self)}")
        self._logger.setLevel(logging.INFO)
        self._logger.propagate = False
        self._logger.addHandler(self._handler)

    @property
    def log_path(self) -> Path:
        return self._log_path

    def log(
        self,
        event: str,
        message: str,
        *,
        level: str = "INFO",
        at_utc: datetime | None = None,
    ) -> str:
        """Write one redacted UTC-timestamped operational log entry."""
        ts = datetime.now(UTC) if at_utc is None else at_utc.astimezone(UTC)
        clean_event = redact_operational_text(event).upper() or "EVENT"
        clean_msg = redact_operational_text(message)
        clean_level = str(level).strip().upper() or "INFO"
        stamp = ts.strftime("%Y-%m-%dT%H:%M:%SZ")
        line = f"{stamp} [{clean_level}] [{clean_event}] {clean_msg}"
        self._logger.info(line)
        self._handler.flush()
        return line

    def close(self) -> None:
        self._logger.removeHandler(self._handler)
        self._handler.close()


def read_recent_log_lines(
    data_root: str | Path = DEFAULT_PM_DATA_ROOT,
    *,
    max_lines: int = 80,
) -> tuple[str, ...]:
    """Read-only tail of the operational desktop log file."""
    if max_lines < 1:
        return ()
    dirs = resolve_data_dirs(data_root)
    log_path = dirs.logs_dir / LOG_FILENAME
    if not log_path.exists() or not log_path.is_file():
        return ()
    try:
        lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ()
    return tuple(lines[-max_lines:])


def default_windows_startup_dir() -> Path:
    """Resolve the current user's Windows Startup folder."""
    appdata = os.environ.get("APPDATA")
    if appdata:
        return (
            Path(appdata)
            / "Microsoft"
            / "Windows"
            / "Start Menu"
            / "Programs"
            / "Startup"
        )
    return (
        Path.home()
        / "AppData"
        / "Roaming"
        / "Microsoft"
        / "Windows"
        / "Start Menu"
        / "Programs"
        / "Startup"
    )


def startup_shortcut_path(startup_dir: str | Path | None = None) -> Path:
    base = default_windows_startup_dir() if startup_dir is None else Path(startup_dir)
    return base / STARTUP_SCRIPT_NAME


def is_startup_shortcut_installed(startup_dir: str | Path | None = None) -> bool:
    return startup_shortcut_path(startup_dir).is_file()


def install_startup_shortcut(
    exe_path: str | Path,
    *,
    data_root: str | Path = DEFAULT_PM_DATA_ROOT,
    startup_dir: str | Path | None = None,
) -> Path:
    """Install a safe disarmed Shadow-mode start-at-login launcher script."""
    target = startup_shortcut_path(startup_dir)
    target.parent.mkdir(parents=True, exist_ok=True)
    exe_str = str(Path(exe_path))
    data_str = str(Path(data_root))
    content = (
        "@echo off\r\n"
        "REM Portfolio Manager safe disarmed Read-Only Shadow startup (0 orders)\r\n"
        f'start "" "{exe_str}" --data-root "{data_str}"\r\n'
    )
    target.write_text(content, encoding="utf-8")
    return target


def remove_startup_shortcut(startup_dir: str | Path | None = None) -> bool:
    """Remove the optional start-at-login launcher script if present."""
    target = startup_shortcut_path(startup_dir)
    if target.exists():
        target.unlink()
        return True
    return False


__all__ = [
    "DEFAULT_LOG_BACKUP_COUNT",
    "DEFAULT_LOG_MAX_BYTES",
    "DesktopOperationalLogger",
    "LOCK_FILENAME",
    "LOG_FILENAME",
    "STARTUP_SCRIPT_NAME",
    "SingleInstanceLock",
    "SingleInstanceLockError",
    "default_windows_startup_dir",
    "install_startup_shortcut",
    "is_startup_shortcut_installed",
    "read_recent_log_lines",
    "redact_operational_text",
    "remove_startup_shortcut",
    "startup_shortcut_path",
]
