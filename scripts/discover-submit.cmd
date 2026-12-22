@echo off
setlocal
cd /d "%~dp0\.."
set "DISCOVERY_BATCH_SIZE=200"

where py >nul 2>nul
if errorlevel 1 (
  echo Python Launcher was not found. Install Python 3.12 and try again.
  pause
  exit /b 2
)

if not exist ".venv\Scripts\python.exe" (
  echo Preparing APHD URL discovery for first use...
  py -3.12 -m venv .venv
  if errorlevel 1 (
    echo Could not create the Python environment.
    pause
    exit /b 2
  )
)

".venv\Scripts\python.exe" -c "import playwright, requests, dotenv" >nul 2>nul
if errorlevel 1 (
  echo Installing the small URL-discovery dependencies...
  ".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -r processor\browser-requirements.txt
  if errorlevel 1 (
    echo Dependency installation failed. Check your network and try again.
    pause
    exit /b 2
  )
)

if not exist ".env" (
  copy /Y ".env.example" ".env" >nul
  echo Created .env from the example. Set WORKER_BASE_URL and PROCESSOR_API_KEY there, then run this file again.
  pause
  exit /b 2
)

echo Opening visible Chrome on this PC for manual age confirmation. Images, thumbnails, and video remain hidden.
".venv\Scripts\python.exe" -m processor.browser_cli submit-browser-discovery
set "result=%errorlevel%"
if not "%result%"=="0" echo URL collection did not complete. See the message above.
pause
exit /b %result%
