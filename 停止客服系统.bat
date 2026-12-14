@echo off
chcp 65001 >nul
setlocal enabledelayedexpansion
set FOUND=0
for /f "tokens=5" %%a in ('netstat -ano ^| findstr ":8765" ^| findstr "LISTENING"') do (
  taskkill /PID %%a /F >nul 2>nul
  if not errorlevel 1 set FOUND=1
)
if "!FOUND!"=="1" (
  echo 智能客服已停止。
) else (
  echo 没有发现正在运行的智能客服服务。
)
timeout /t 2 >nul
