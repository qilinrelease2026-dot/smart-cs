@echo off
cd /d "%~dp0backend"
if not exist ".venv\Scripts\python.exe" (
  echo Not installed. Run install.bat first.
  pause
  exit /b 1
)
echo.
echo Starting SmartCS...
echo Admin: http://localhost:8765/admin
echo Phone: http://localhost:8765/mobile
start "" http://localhost:8765/admin
".venv\Scripts\python.exe" -m uvicorn main:app --host 0.0.0.0 --port 8765
pause
