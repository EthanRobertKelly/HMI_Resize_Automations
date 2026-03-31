@echo off
title PV Maintenance Tool — Build

echo ============================================================
echo  PV Maintenance Tool — EXE Builder
echo ============================================================
echo.

:: Check Python
python --version >nul 2>&1
if errorlevel 1 (
    echo ERROR: Python not found. Install from https://python.org
    echo        Make sure to check "Add Python to PATH" during install.
    pause
    exit /b 1
)

echo [1/3] Installing / updating dependencies...
python -m pip install --upgrade pyinstaller pywinauto sv-ttk --quiet
if errorlevel 1 (
    echo ERROR: pip install failed. Check your internet connection.
    pause
    exit /b 1
)

echo [2/3] Building executable...
python -m PyInstaller ^
    --onefile ^
    --windowed ^
    --name "PV Maintenance Tool" ^
    --clean ^
    pv_updater.py

if errorlevel 1 (
    echo.
    echo ERROR: Build failed. See output above for details.
    pause
    exit /b 1
)

echo [3/3] Copying exe to current folder...
copy /Y "dist\PV Maintenance Tool.exe" "PV Maintenance Tool.exe" >nul

echo.
echo ============================================================
echo  Done!  "PV Maintenance Tool.exe" is ready in this folder.
echo  Distribute that file alongside the XML folders.
echo  config.json will be created next to it on first run.
echo ============================================================
echo.
pause
