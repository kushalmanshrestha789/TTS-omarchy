@echo off
setlocal
title Kokorotts Server
cd /d "%~dp0"

rem ===============================
rem Kokorotts Server Launcher
rem ===============================

where python >nul 2>&1
if errorlevel 1 (
    echo [kokorotts] ERROR: Python not found on PATH.
    echo.
    pause
    exit /b 1
)

rem Kill leftover Kokorotts server processes from previous sessions.
rem Only LISTENING sockets, never PID 0/4 (System), errors suppressed.
for /f "tokens=5" %%a in ('netstat -aon ^| findstr ":8082" ^| findstr "LISTENING"') do (
    if not "%%a"=="0" if not "%%a"=="4" taskkill /f /pid %%a >nul 2>&1
)
timeout /t 1 >nul

rem Start server in its own window; log output so failures are visible.
start "Kokorotts Server" python -m app.server

rem Wait briefly, then report status (robust errorlevel check).
timeout /t 3 >nul
netstat -aon | findstr ":8082" | findstr "LISTENING" >nul 2>&1
if errorlevel 1 (
    echo [kokorotts] Server failed to start - run "python -m app.server" manually to see the error.
) else (
    echo [kokorotts] Server is listening on http://127.0.0.1:8082
    echo [kokorotts] Endpoints: /health /status /playing /pause /resume /stop /speak
    echo [kokorotts] Close the "Kokorotts Server" window to stop it.
)
echo.
pause
endlocal
