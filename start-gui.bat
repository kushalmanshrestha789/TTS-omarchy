@echo off
REM Kokorotts GUI launcher (double-click this). Starts the desktop app.
setlocal
title Kokorotts GUI

cd /d "%~dp0"
set ROOT=%CD%
set LOG=%ROOT%\gui-last-run.log

REM Use a local venv if present, otherwise the system python.
if exist "venv\Scripts\python.exe" (
    set PY=venv\Scripts\python.exe
) else if exist "app\venv\Scripts\python.exe" (
    set PY=app\venv\Scripts\python.exe
) else (
    set PY=python
)

where "%PY%" >nul 2>&1
if errorlevel 1 (
    echo [Kokorotts] ERROR: Python not found -- "%PY%". > "%LOG%" 2>&1
    echo [Kokorotts] ERROR: Python not found -- "%PY%".
    echo [Kokorotts] Install Python 3.12/3.13 and ensure it is on PATH,
    echo [Kokorotts] or create a venv at venv\ or app\venv\.
    echo.
    pause
    exit /b 1
)

echo [Kokorotts] Launching GUI with %PY% ...
echo [Kokorotts] Loading model - CPU first run takes ~30s, please wait...
echo [Kokorotts] If no window appears, see gui-last-run.log
echo --- %DATE% %TIME% --- > "%LOG%"
"%PY%" -m app.main >> "%LOG%" 2>&1
set CODE=%errorlevel%
echo [Kokorotts] Exit code: %CODE% >> "%LOG%"
echo.
if not "%CODE%"=="0" (
    echo [Kokorotts] Exited with code %CODE%. Log:
    echo ----------------------------------------
    type "%LOG%"
    echo ----------------------------------------
) else (
    echo [Kokorotts] Closed cleanly. Full log: gui-last-run.log
)
echo.
pause
endlocal
