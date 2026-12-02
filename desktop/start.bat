@echo off
setlocal
set "DESKTOP_DIR=%~dp0"
for %%I in ("%DESKTOP_DIR%..") do set "REPO_ROOT=%%~fI"
if not exist "%REPO_ROOT%\.venv\Scripts\python.exe" (
  echo Run desktop\install.bat first.
  exit /b 1
)
cd /d "%DESKTOP_DIR%"
set "SMARTTEST_REPO_ROOT=%REPO_ROOT%"
set "SMARTTEST_PYTHON=%REPO_ROOT%\.venv\Scripts\python.exe"
call npm run build || exit /b 1
call npm run desktop
