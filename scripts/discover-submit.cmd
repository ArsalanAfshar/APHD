@echo off
setlocal
cd /d "%~dp0\.."
if not exist ".venv\Scripts\python.exe" (
  echo Create the Python environment first: python -m venv .venv, then install processor\browser-requirements.txt
  exit /b 2
)
".venv\Scripts\python.exe" -m processor.browser_cli submit-browser-discovery
endlocal
