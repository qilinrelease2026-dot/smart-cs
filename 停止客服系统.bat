@echo off
setlocal enabledelayedexpansion
set FOUND=0
for /f "tokens=5" %%a in ('netstat -ano ^| findstr ":8765" ^| findstr "LISTENING"') do (
  taskkill /PID %%a /F >nul 2>nul
  if not errorlevel 1 set FOUND=1
)
if "!FOUND!"=="1" (
  echo SmartCS stopped.
) else (
  echo No running SmartCS service found.
)
timeout /t 2 >nul
