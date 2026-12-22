"""Build a standalone Windows folder ``F:\\AI\\PortfolioManager\\PortfolioManager.exe``.

Uses PyInstaller ``--onedir --windowed`` to create a double-click desktop
application completely isolated from the development repository, with durable
user state stored separately under ``F:\\AI\\PortfolioManagerData``.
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

from trading_bot.portfolio_manager.gui_preferences import DEFAULT_PM_DATA_ROOT

DEFAULT_STANDALONE_OUTPUT_DIR: Final[Path] = Path(r"F:\AI\PortfolioManager")
DEFAULT_BUILD_TEMP_PARENT: Final[Path] = Path(r"F:\AI\temp")


def generate_app_icon(icon_path: Path) -> Path:
    """Render a crisp 256x256 ``PortfolioManager.ico`` using PySide6."""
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
    gradient.setColorAt(0.0, QColor("#0F172A"))
    gradient.setColorAt(1.0, QColor("#0D4F6C"))
    painter.setBrush(gradient)
    painter.setPen(QPen(QColor("#38BDF8"), 8))
    painter.drawRoundedRect(QRectF(12, 12, 232, 232), 44, 44)
    painter.setPen(QColor("#F8FAFC"))
    painter.setFont(QFont("Segoe UI", 92, QFont.Weight.Bold))
    painter.drawText(QRectF(0, 0, 256, 256), Qt.AlignmentFlag.AlignCenter, "PM")
    painter.end()

    icon_path.parent.mkdir(parents=True, exist_ok=True)
    if not pixmap.save(str(icon_path), "ICO"):
        raise RuntimeError(f"Failed to save icon: {icon_path}")
    return icon_path


def write_quick_start_readme(output_dir: Path, data_root: Path) -> Path:
    """Write an offline quick-start guide inside the standalone app folder."""
    readme = output_dir / "README-QuickStart.txt"
    readme.write_text(
        "Portfolio Manager Trading Bot (Bot 1) — Quick Start\n"
        "===================================================\n"
        "1. Double-click PortfolioManager.exe to open the desktop app.\n"
        "2. Safety invariant: every launch or PC reboot starts safely disarmed in\n"
        "   Read-Only / Shadow mode (zero automatic real-money orders).\n"
        '3. Click "Refresh live data" to fetch settled Alpaca bars and read-only\n'
        "   Robinhood account balances, holdings, & live quotes.\n"
        "4. Under Risk & Safety:\n"
        "   - Configure Live Graduation Policy (Micro-Pilot or Scaled Portfolio),\n"
        "     drawdown circuit breaker, and weekly check-in cadence (1-30 days).\n"
        '   - Click "Start continuous live" for unattended daily NYSE-open sessions\n'
        "     with 30-min pre-open health checks, SPY benchmark tracking, weekly\n"
        "     Friday challenger research, and automatic SQLite backups.\n"
        "   - Use the red Kill Switch button at any time for immediate durable halt.\n"
        "5. Under Settings:\n"
        "   - Configure Bot 2 coexistence reserve (Auto-sync, Manual, or Off),\n"
        "     Discord [BOT 1 PM] alerts (stored in Windows Credential Manager), and\n"
        "     optional Launch at Windows Login (starts safely disarmed).\n"
        "6. Durable preferences, SQLite state, backups, and run artifacts live\n"
        f"   outside this folder in: {data_root}\n",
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
        "PortfolioManager",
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
        "trading_bot.portfolio_manager",
        "--collect-submodules",
        "trading_bot.market_calendar",
        "--collect-submodules",
        "trading_bot.robinhood_mcp",
        str(launcher_script),
    ]


def _create_windows_desktop_shortcut(output_dir: Path) -> Path:
    exe_path = output_dir / "PortfolioManager.exe"
    icon_path = output_dir / "PortfolioManager.ico"
    ps_script = (
        '$desktop = [Environment]::GetFolderPath("Desktop"); '
        '$scPath = Join-Path $desktop "Portfolio Manager.lnk"; '
        "$wsh = New-Object -ComObject WScript.Shell; "
        "$sc = $wsh.CreateShortcut($scPath); "
        f'$sc.TargetPath = "{exe_path}"; '
        f'$sc.WorkingDirectory = "{output_dir}"; '
        f'$sc.IconLocation = "{icon_path}"; '
        '$sc.Description = "AI Trading Bot - Portfolio Manager (Read-Only Default)"; '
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
    data_root: Path = DEFAULT_PM_DATA_ROOT,
    install_pyinstaller_if_missing: bool = False,
    create_desktop_shortcut: bool = False,
) -> dict[str, str]:
    """Package ``PortfolioManager.exe`` into an isolated standalone folder."""
    src_root = Path(__file__).resolve().parents[2]
    repo_root = src_root.parent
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

    build_temp = DEFAULT_BUILD_TEMP_PARENT / f"pm-exe-build-{uuid4().hex}"
    dist_temp = build_temp / "dist"
    work_temp = build_temp / "build"
    icon_path = build_temp / "PortfolioManager.ico"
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
        built_folder = dist_temp / "PortfolioManager"
        exe_built = built_folder / "PortfolioManager.exe"
        if not exe_built.exists():
            raise RuntimeError(f"Expected executable missing: {exe_built}")

        if output_dir.exists():
            shutil.rmtree(output_dir)
        shutil.copytree(built_folder, output_dir)
        shutil.copy2(icon_path, output_dir / "PortfolioManager.ico")

        pdf_guide = repo_root / "docs" / "Portfolio_Manager_Beginner_Guide.pdf"
        if pdf_guide.exists():
            docs_out = output_dir / "docs"
            docs_out.mkdir(parents=True, exist_ok=True)
            shutil.copy2(pdf_guide, docs_out / pdf_guide.name)

        write_quick_start_readme(output_dir, data_root)
        result = {
            "output_dir": str(output_dir),
            "executable": str(output_dir / "PortfolioManager.exe"),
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
        prog="python -m trading_bot.portfolio_manager.build_standalone",
        description=(
            "Build the standalone F:\\AI\\PortfolioManager\\PortfolioManager.exe."
        ),
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_STANDALONE_OUTPUT_DIR,
    )
    parser.add_argument(
        "--data-root",
        type=Path,
        default=DEFAULT_PM_DATA_ROOT,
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
