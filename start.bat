@echo off
setlocal
set "ORT_DISABLE_TELEMETRY=1"
set "PYTHONDONTWRITEBYTECODE=1"
set "HF_HUB_OFFLINE=1"
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo The photo sorter is not set up yet. Run setup.ps1 first; see README.md.
    pause
    exit /b 1
)
rem No window stays open: close the app with its Quit button. Problems appear in a message box.
start "" ".venv\Scripts\pythonw.exe" scripts\server.py %*
exit /b 0
