@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo ============================================
echo   SmartCS - Remote Access Setup (Tailscale)
echo ============================================
echo.
echo  This lets your PHONE open the admin panel from
echo  anywhere (4G/5G/other WiFi), as long as THIS
echo  computer stays powered on and online.
echo.

where winget >nul 2>nul
if errorlevel 1 goto nowinget

echo [1/3] Checking Tailscale...
where tailscale >nul 2>nul
if errorlevel 1 (
  echo Installing Tailscale via winget...
  winget install --id Tailscale.Tailscale -e --accept-source-agreements --accept-package-agreements
  if errorlevel 1 goto fail
) else (
  echo Tailscale already installed, skip.
)

echo.
echo [2/3] Opening Tailscale login...
echo A browser window will open. SIGN IN with the same account
echo you will use on your phone (Google / Microsoft / email).
echo.
start "" "C:\Program Files\Tailscale\Tailscale.exe"

echo.
echo [3/3] After login, close the Tailscale window and come back here.
echo.
set /p DONE="Have you signed in on THIS computer? (y/n): "
if /I not "%DONE%"=="y" goto notsigned

"C:\Program Files\Tailscale\tailscale.exe" ip -4 > "%TEMP%\ts_ip.txt" 2>nul
set /p TSIP=<"%TEMP%\ts_ip.txt"
echo.
echo ============================================
echo   THIS COMPUTER Tailscale IP: %TSIP%
echo ============================================
echo.
echo  NEXT ON YOUR PHONE:
echo   1. Install "Tailscale" app (App Store / Google Play)
echo   2. Sign in with the SAME account as on this computer
echo   3. Open this address in phone browser:
echo        http://%TSIP%:8765/mobile
echo   4. Add to Home Screen for app-like access
echo.
echo  Then refresh the /mobile page on this computer:
echo  it will auto-show the remote QR code.
echo.
echo  NOTE: This computer must stay ON. To also turn the
echo  computer OFF, deploy to a cloud server (see DEPLOY.md).
echo.
pause
exit /b 0

:nowinget
echo [ERROR] winget not found. Windows 10/11 with App Installer required.
echo Manual install: https://tailscale.com/download/windows
pause
exit /b 1

:notsigned
echo You can run this script again after signing in.
pause
exit /b 0

:fail
echo [FAILED] See error above. Manual install: https://tailscale.com/download/windows
pause
exit /b 1
