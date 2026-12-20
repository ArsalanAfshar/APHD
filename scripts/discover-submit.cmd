@echo off
setlocal
cd /d "%~dp0\.."
if not exist ".venv\Scripts\python.exe" (
  echo Create the Python environment first: python -m venv .venv
  exit /b 2
)
".venv\Scripts\python.exe" -m processor.cli submit-browser-discovery
endlocal
