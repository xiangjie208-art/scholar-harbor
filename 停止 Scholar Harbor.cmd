@echo off
setlocal
title Stop Scholar Harbor
cd /d "%~dp0"

powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -File "%~dp0stop.ps1"
if errorlevel 1 (
    echo.
    echo Scholar Harbor failed to stop. Review the error above.
    pause
    exit /b 1
)

timeout /t 2 /nobreak >nul
endlocal
