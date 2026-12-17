@echo off
setlocal
cd /d "%~dp0"

if exist "%~dp0SystemMonitor.exe" (
    start "" "%~dp0SystemMonitor.exe"
    exit /b 0
)

if exist "%~dp0stick\SystemMonitor.exe" (
    start "" "%~dp0stick\SystemMonitor.exe"
    exit /b 0
)

if exist "%~dp0dist\SystemMonitor\SystemMonitor.exe" (
    start "" "%~dp0dist\SystemMonitor\SystemMonitor.exe"
    exit /b 0
)

echo System Monitor was not found next to this file.
echo Copy the whole SystemMonitor folder, not just this bat file.
pause
exit /b 1
