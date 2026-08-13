@echo off
setlocal
title Scholar Harbor
cd /d "%~dp0"

wscript.exe "%~dp0scripts\start-scholar-harbor.vbs"

powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass -Command "$deadline = (Get-Date).AddSeconds(90); while ((Get-Date) -lt $deadline) { $client = New-Object Net.Sockets.TcpClient; try { $client.Connect('127.0.0.1', 3000); exit 0 } catch { Start-Sleep -Milliseconds 500 } finally { $client.Dispose() } }; exit 1"
if errorlevel 1 (
    echo.
    echo Scholar Harbor did not become ready. See data\api.err.log and data\web.err.log.
    pause
    exit /b 1
)

cscript.exe //nologo "%~dp0scripts\open-scholar-harbor.vbs"
endlocal
