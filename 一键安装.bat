@echo off
cd /d "%~dp0"
echo ============================================
echo   SmartCS - One-click Install
echo ============================================
echo.

where python >nul 2>nul
if errorlevel 1 (
  echo [ERROR] Python not found.
  echo Install Python 3.10+ from https://www.python.org/downloads/
  echo and CHECK "Add Python to PATH", then run this file again.
  pause
  exit /b 1
)

if not exist "backend\.venv\Scripts\python.exe" (
  echo [1/4] Creating virtual environment...
  python -m venv backend\.venv
  if errorlevel 1 goto fail
) else (
  echo [1/4] Virtual environment exists, skip
)

echo [2/4] Installing dependencies, about 1-3 minutes...
backend\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
if errorlevel 1 goto fail

echo [3/4] Initializing database...
backend\.venv\Scripts\python.exe -c "import sys;sys.path.insert(0,'backend');import db;db.init_db();print('  DB ready')"
if errorlevel 1 goto fail

echo [4/4] Creating desktop shortcut...
powershell -NoProfile -Command "$w=New-Object -ComObject WScript.Shell; $s=$w.CreateShortcut([IO.Path]::Combine([Environment]::GetFolderPath('Desktop'),'SmartCS.lnk')); $s.TargetPath='%~dp0start.bat'; $s.WorkingDirectory='%~dp0'; $s.Description='SmartCS Admin'; $s.Save()"

echo.
echo ============================================
echo  DONE. Double-click desktop shortcut "SmartCS" to start.
echo  Admin: admin - initial password in backend/data/admin-initial-password.txt
echo ============================================
echo.
pause
exit /b 0

:fail
echo.
echo [FAILED] See the error above and send a screenshot for support.
pause
exit /b 1
