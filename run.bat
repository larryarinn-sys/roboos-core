@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"

echo ============================================
echo   RoboOS Core - Startup Launcher (Windows)
echo ============================================

where python >nul 2>nul
if errorlevel 1 (
    echo Error: Python 3 is required but was not found on PATH.
    pause
    exit /b 1
)

if not exist ".venv" (
    echo [1/3] Creating virtual environment ^(.venv^)...
    python -m venv .venv
)

call .venv\Scripts\activate.bat

echo [2/3] Installing Python dependencies...
python -m pip install --quiet --upgrade pip
pip install --quiet -r requirements.txt

set PORT=8000
if not "%ROBOOS_PORT%"=="" set PORT=%ROBOOS_PORT%
set URL=http://127.0.0.1:%PORT%

echo [3/3] Launching RoboOS Core at %URL% ...
start "" cmd /c "timeout /t 2 /nobreak >nul & start %URL%"

uvicorn backend.main:app --host 127.0.0.1 --port %PORT%
