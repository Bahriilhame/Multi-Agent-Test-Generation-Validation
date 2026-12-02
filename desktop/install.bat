@echo off
setlocal
set "DESKTOP_DIR=%~dp0"
for %%I in ("%DESKTOP_DIR%..") do set "REPO_ROOT=%%~fI"
where py >nul 2>nul || (echo Python Launcher is required. Install Python 3.12 and retry.& exit /b 1)
where node >nul 2>nul || (echo Node.js 20 or later is required.& exit /b 1)
if not exist "%REPO_ROOT%\.venv\Scripts\python.exe" py -3.12 -m venv "%REPO_ROOT%\.venv" || exit /b 1
"%REPO_ROOT%\.venv\Scripts\python.exe" -m pip install --upgrade pip || exit /b 1
"%REPO_ROOT%\.venv\Scripts\python.exe" -m pip install -r "%REPO_ROOT%\requirements.txt" -r "%DESKTOP_DIR%backend\requirements.txt" || exit /b 1
cd /d "%DESKTOP_DIR%"
call npm install || exit /b 1
echo SmartTest-AI Desktop dependencies installed.
exit /b 0
