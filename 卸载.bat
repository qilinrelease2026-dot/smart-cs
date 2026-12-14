@echo off
cd /d "%~dp0"
echo ============================================
echo  Uninstall SmartCS
echo ============================================
echo.
echo This removes: desktop shortcut, Python venv.
echo This KEEPS: your shops, knowledge, orders, conversations.
echo   Data folder: %~dp0backend\data\
echo   Delete that folder manually if you want a full wipe.
echo.
set /p CONFIRM=Type y to confirm:
if /i not "%CONFIRM%"=="y" (
  echo Cancelled.
  timeout /t 2 >nul
  exit /b 0
)
powershell -NoProfile -Command "$p=[IO.Path]::Combine([Environment]::GetFolderPath('Desktop'),'SmartCS.lnk'); if(Test-Path $p){Remove-Item $p -Force}"
if exist "backend\.venv" rmdir /s /q "backend\.venv"
echo Uninstalled. Your business data is kept.
timeout /t 3 >nul
