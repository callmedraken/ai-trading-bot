param(
    [string]$OutputDir = "F:\AI\PortfolioManager",
    [string]$DataRoot = "F:\AI\PortfolioManagerData",
    [string]$PythonExe = "F:\AI\ai-trading-bot\.venv\Scripts\python.exe",
    [switch]$CreateDesktopShortcut,
    [switch]$InstallPyInstallerIfMissing
)

$ErrorActionPreference = "Stop"

$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$srcRoot = Join-Path $repoRoot "src"
$launcherScript = Join-Path $srcRoot "trading_bot\portfolio_manager\launcher.py"
$buildTemp = Join-Path "F:\AI\temp" ("pm-exe-build-" + [guid]::NewGuid().ToString("N"))
$distTemp = Join-Path $buildTemp "dist"
$workTemp = Join-Path $buildTemp "build"
$iconPath = Join-Path $buildTemp "PortfolioManager.ico"

if (-not (Test-Path $PythonExe)) {
    throw "Python executable not found: $PythonExe"
}
if (-not (Test-Path $launcherScript)) {
    throw "Launcher entrypoint not found: $launcherScript"
}

New-Item -ItemType Directory -Path $buildTemp -Force | Out-Null
New-Item -ItemType Directory -Path $DataRoot -Force | Out-Null

# Ensure PyInstaller is available
& $PythonExe -c "import PyInstaller" 2>$null
if ($LASTEXITCODE -ne 0) {
    if ($InstallPyInstallerIfMissing) {
        Write-Host "Installing PyInstaller into virtual environment..."
        & $PythonExe -m pip install --upgrade pyinstaller
        if ($LASTEXITCODE -ne 0) { throw "Failed to install PyInstaller ($LASTEXITCODE)" }
    } else {
        throw "PyInstaller is not installed in $PythonExe. Re-run with -InstallPyInstallerIfMissing."
    }
}

# Generate a clean PortfolioManager.ico icon using PySide6 (no extra deps)
$iconGenScript = Join-Path $buildTemp "gen_icon.py"
@"
import sys
from PySide6.QtCore import Qt, QRectF
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPixmap, QPen
from PySide6.QtWidgets import QApplication

app = QApplication(sys.argv)
pm = QPixmap(256, 256)
pm.fill(Qt.GlobalColor.transparent)
p = QPainter(pm)
p.setRenderHint(QPainter.RenderHint.Antialiasing)
grad = QLinearGradient(0, 0, 256, 256)
grad.setColorAt(0.0, QColor("#0F172A"))
grad.setColorAt(1.0, QColor("#0D4F6C"))
p.setBrush(grad)
p.setPen(QPen(QColor("#38BDF8"), 8))
p.drawRoundedRect(QRectF(12, 12, 232, 232), 44, 44)
p.setPen(QColor("#F8FAFC"))
font = QFont("Segoe UI", 92, QFont.Weight.Bold)
p.setFont(font)
p.drawText(QRectF(0, 0, 256, 256), Qt.AlignmentFlag.AlignCenter, "PM")
p.end()
ok = pm.save(sys.argv[1], "ICO")
raise SystemExit(0 if ok else 1)
"@ | Set-Content -Path $iconGenScript -Encoding UTF8

$env:QT_QPA_PLATFORM = "offscreen"
& $PythonExe $iconGenScript $iconPath
if ($LASTEXITCODE -ne 0) { throw "Icon generation failed ($LASTEXITCODE)" }
Remove-Item Env:QT_QPA_PLATFORM -ErrorAction SilentlyContinue

Write-Host "Building standalone PortfolioManager.exe (--onedir)..."
& $PythonExe -m PyInstaller `
    --noconfirm `
    --clean `
    --onedir `
    --windowed `
    --name PortfolioManager `
    --icon $iconPath `
    --paths $srcRoot `
    --distpath $distTemp `
    --workpath $workTemp `
    --specpath $buildTemp `
    --collect-submodules trading_bot.portfolio_manager `
    --collect-submodules trading_bot.market_calendar `
    --collect-submodules trading_bot.robinhood_mcp `
    $launcherScript
if ($LASTEXITCODE -ne 0) { throw "PyInstaller build failed ($LASTEXITCODE)" }

$builtFolder = Join-Path $distTemp "PortfolioManager"
if (-not (Test-Path (Join-Path $builtFolder "PortfolioManager.exe"))) {
    throw "Expected PortfolioManager.exe missing from $builtFolder"
}

if (Test-Path $OutputDir) {
    Remove-Item -Path $OutputDir -Recurse -Force
}
Copy-Item -Path $builtFolder -Destination $OutputDir -Recurse -Force
Copy-Item -Path $iconPath -Destination (Join-Path $OutputDir "PortfolioManager.ico") -Force

$pdfGuide = Join-Path $repoRoot "docs\Portfolio_Manager_Beginner_Guide.pdf"
if (Test-Path $pdfGuide) {
    $docsOut = Join-Path $OutputDir "docs"
    New-Item -ItemType Directory -Path $docsOut -Force | Out-Null
    Copy-Item -Path $pdfGuide -Destination (Join-Path $docsOut "Portfolio_Manager_Beginner_Guide.pdf") -Force
}

@"
Portfolio Manager Trading Bot — Quick Start
===========================================
1. Double-click PortfolioManager.exe to open the desktop app.
2. Default mode is Read-Only / Shadow (zero real-money orders).
3. Click "Refresh live data" to fetch settled Alpaca bars and read-only
   Robinhood account balances & live quotes.
4. Click "Prime dry-run" to wait for the next NYSE open (09:35 ET / 06:35 PT).
5. Supervised live pilot controls and the emergency Kill Switch are available
   inside the app under Risk & Safety (and the red Kill Switch header button).
6. Durable user preferences, SQLite state, and run artifacts are stored
   outside this folder in: $DataRoot
"@ | Set-Content -Path (Join-Path $OutputDir "README-QuickStart.txt") -Encoding UTF8

if ($CreateDesktopShortcut) {
    $desktop = [Environment]::GetFolderPath("Desktop")
    $shortcutPath = Join-Path $desktop "Portfolio Manager.lnk"
    $wsh = New-Object -ComObject WScript.Shell
    $sc = $wsh.CreateShortcut($shortcutPath)
    $sc.TargetPath = Join-Path $OutputDir "PortfolioManager.exe"
    $sc.WorkingDirectory = $OutputDir
    $sc.IconLocation = Join-Path $OutputDir "PortfolioManager.ico"
    $sc.Description = "AI Trading Bot - Portfolio Manager (Default: Read-Only / Shadow)"
    $sc.Save()
    Write-Host "DESKTOP_SHORTCUT=$shortcutPath"
}

Remove-Item -Path $buildTemp -Recurse -Force -ErrorAction SilentlyContinue
Write-Host "STANDALONE_APP_DIR=$OutputDir"
Write-Host "STANDALONE_EXE=$(Join-Path $OutputDir 'PortfolioManager.exe')"
Write-Host "DURABLE_DATA_ROOT=$DataRoot"
