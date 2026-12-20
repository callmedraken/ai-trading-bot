"""Build a standalone Windows folder ``F:\\AI\\IntradayBot\\IntradayBot.exe``.

Uses PyInstaller ``--onedir --windowed`` to create a double-click Bot 2
desktop application completely isolated from Bot 1 (Portfolio Manager) and the
development repository, with durable state stored separately under
``F:\\AI\\intraday_bot_data``.
"""

from __future__ import annotations

import argparse
import importlib.util
import shutil
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Final
from uuid import uuid4

from trading_bot.intraday_bot.state_store import DEFAULT_BOT2_DATA_ROOT

DEFAULT_STANDALONE_OUTPUT_DIR: Final[Path] = Path(r"F:\AI\IntradayBot")
DEFAULT_BUILD_TEMP_PARENT: Final[Path] = Path(r"F:\AI\temp")


def generate_app_icon(icon_path: Path) -> Path:
    """Render a crisp 256x256 ``IntradayBot.ico`` using PySide6."""
    from PySide6.QtCore import QRectF, Qt
    from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPen, QPixmap
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    _ = app
    pixmap = QPixmap(256, 256)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    gradient = QLinearGradient(0, 0, 256, 256)
    gradient.setColorAt(0.0, QColor("#1E1B4B"))
    gradient.setColorAt(1.0, QColor("#15803D"))
    painter.setBrush(gradient)
    painter.setPen(QPen(QColor("#4ADE80"), 8))
    painter.drawRoundedRect(QRectF(12, 12, 232, 232), 44, 44)
    painter.setPen(QColor("#F8FAFC"))
    painter.setFont(QFont("Segoe UI", 92, QFont.Weight.Bold))
    painter.drawText(QRectF(0, 0, 256, 256), Qt.AlignmentFlag.AlignCenter, "B2")
    painter.end()

    icon_path.parent.mkdir(parents=True, exist_ok=True)
    if not pixmap.save(str(icon_path), "ICO"):
        raise RuntimeError(f"Failed to save icon: {icon_path}")
    return icon_path


def write_quick_start_readme(output_dir: Path, data_root: Path) -> Path:
    """Write an offline quick-start guide inside the standalone Bot 2 folder."""
    readme = output_dir / "README-QuickStart.txt"
    readme.write_text(
        "Bot 2 — Intraday Trading Bot (Path A / E1c_All24) — Quick Start\n"
        "===============================================================\n"
        "1. Double-click IntradayBot.exe to open the Bot 2 desktop console.\n"
        "2. Default mode is READ_ONLY_SHADOW (disarmed — zero live orders).\n"
        "   It reads live Alpaca SIP 24-ETF data and read-only Robinhood\n"
        "   account equity & live quotes via Windows Credential Manager.\n"
        '3. Click "Refresh Watchlist Now" to inspect current IBS rankings.\n'
        '4. Click "Start 15:50 ET Loop" to run daily 15:50 ET decisions.\n'
        "5. Bot 2 tracks its own isolated lots in SQLite and never touches\n"
        "   Bot 1 (Portfolio Manager) shares or orders.\n"
        "6. Durable SQLite state, single-instance lock, and order ownership\n"
        f"   data are stored outside this folder in: {data_root}\n",
        encoding="utf-8",
    )
    return readme


def build_pyinstaller_command(
    *,
    python_exe: Path,
    src_root: Path,
    launcher_script: Path,
    icon_path: Path,
    dist_temp: Path,
    work_temp: Path,
    spec_temp: Path,
) -> list[str]:
    """Return the deterministic PyInstaller ``--onedir --windowed`` command."""
    return [
        str(python_exe),
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onedir",
        "--windowed",
        "--name",
        "IntradayBot",
        "--icon",
        str(icon_path),
        "--paths",
        str(src_root),
        "--distpath",
        str(dist_temp),
        "--workpath",
        str(work_temp),
        "--specpath",
        str(spec_temp),
        "--collect-data",
        "trading_bot",
        "--collect-submodules",
        "trading_bot.intraday_bot",
        "--collect-submodules",
        "trading_bot.market_calendar",
        "--collect-submodules",
        "trading_bot.robinhood_mcp",
        str(launcher_script),
    ]


def _create_windows_desktop_shortcut(output_dir: Path) -> Path:
    exe_path = output_dir / "IntradayBot.exe"
    icon_path = output_dir / "IntradayBot.ico"
    ps_script = (
        '$desktop = [Environment]::GetFolderPath("Desktop"); '
        '$scPath = Join-Path $desktop "Intraday Bot (Bot 2).lnk"; '
        "$wsh = New-Object -ComObject WScript.Shell; "
        "$sc = $wsh.CreateShortcut($scPath); "
        f'$sc.TargetPath = "{exe_path}"; '
        f'$sc.WorkingDirectory = "{output_dir}"; '
        f'$sc.IconLocation = "{icon_path}"; '
        '$sc.Description = "AI Trading Bot - Bot 2 Path A (Read-Only Default)"; '
        "$sc.Save(); "
        "Write-Output $scPath"
    )
    completed = subprocess.run(
        ["powershell", "-NoProfile", "-Command", ps_script],
        check=True,
        capture_output=True,
        text=True,
    )
    return Path(completed.stdout.strip())


def build_standalone_app(
    *,
    output_dir: Path = DEFAULT_STANDALONE_OUTPUT_DIR,
    data_root: Path = DEFAULT_BOT2_DATA_ROOT,
    install_pyinstaller_if_missing: bool = False,
    create_desktop_shortcut: bool = False,
) -> dict[str, str]:
    """Package ``IntradayBot.exe`` into an isolated standalone folder."""
    src_root = Path(__file__).resolve().parents[2]
    launcher_script = Path(__file__).resolve().parent / "launcher.py"
    python_exe = Path(sys.executable)

    if importlib.util.find_spec("PyInstaller") is None:
        if not install_pyinstaller_if_missing:
            raise RuntimeError(
                "PyInstaller is not installed. Re-run with "
                "--install-pyinstaller-if-missing."
            )
        subprocess.run(
            [str(python_exe), "-m", "pip", "install", "--upgrade", "pyinstaller"],
            check=True,
        )

    build_temp = DEFAULT_BUILD_TEMP_PARENT / f"bot2-exe-build-{uuid4().hex}"
    dist_temp = build_temp / "dist"
    work_temp = build_temp / "build"
    icon_path = build_temp / "IntradayBot.ico"
    build_temp.mkdir(parents=True, exist_ok=True)
    data_root.mkdir(parents=True, exist_ok=True)

    try:
        generate_app_icon(icon_path)
        cmd = build_pyinstaller_command(
            python_exe=python_exe,
            src_root=src_root,
            launcher_script=launcher_script,
            icon_path=icon_path,
            dist_temp=dist_temp,
            work_temp=work_temp,
            spec_temp=build_temp,
        )
        subprocess.run(cmd, check=True)
        built_folder = dist_temp / "IntradayBot"
        exe_built = built_folder / "IntradayBot.exe"
        if not exe_built.exists():
            raise RuntimeError(f"Expected executable missing: {exe_built}")

        if output_dir.exists():
            shutil.rmtree(output_dir)
        shutil.copytree(built_folder, output_dir)
        shutil.copy2(icon_path, output_dir / "IntradayBot.ico")

        write_quick_start_readme(output_dir, data_root)
        result = {
            "output_dir": str(output_dir),
            "executable": str(output_dir / "IntradayBot.exe"),
            "data_root": str(data_root),
        }
        if create_desktop_shortcut:
            shortcut = _create_windows_desktop_shortcut(output_dir)
            result["desktop_shortcut"] = str(shortcut)
        return result
    finally:
        shutil.rmtree(build_temp, ignore_errors=True)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m trading_bot.intraday_bot.build_standalone",
        description="Build the standalone F:\\AI\\IntradayBot\\IntradayBot.exe.",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_STANDALONE_OUTPUT_DIR,
    )
    parser.add_argument(
        "--data-root",
        type=Path,
        default=DEFAULT_BOT2_DATA_ROOT,
    )
    parser.add_argument(
        "--install-pyinstaller-if-missing",
        action="store_true",
        default=False,
    )
    parser.add_argument(
        "--create-desktop-shortcut",
        action="store_true",
        default=False,
    )
    args = parser.parse_args(argv)
    summary = build_standalone_app(
        output_dir=args.output_dir,
        data_root=args.data_root,
        install_pyinstaller_if_missing=args.install_pyinstaller_if_missing,
        create_desktop_shortcut=args.create_desktop_shortcut,
    )
    for key, value in summary.items():
        print(f"{key.upper()}={value}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
