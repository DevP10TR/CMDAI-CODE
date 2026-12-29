@echo off
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1" %*
if errorlevel 1 (
    echo.
    echo Installation failed.
    pause
    exit /b 1
)
"%~dp0.venv\Scripts\cmdai-code-server.exe" start
if errorlevel 1 pause
