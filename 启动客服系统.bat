@echo off
cd /d "%~dp0backend"
if not exist ".venv\Scripts\python.exe" (
  echo Not installed yet. Run "install.bat" first.
  pause
  exit /b 1
)
echo.
echo ============================================
echo  SmartCS starting...
echo  Admin   http://localhost:8765/admin
echo  Phone   http://localhost:8765/mobile
echo          (open on PC, scan QR with your phone)
echo  Widget  http://localhost:8765/widget-demo.html
echo.
echo  Stop: Ctrl+C, or run "stop.bat"
echo ============================================
echo.
start "" http://localhost:8765/admin
".venv\Scripts\python.exe" -m uvicorn main:app --host 0.0.0.0 --port 8765
pause
