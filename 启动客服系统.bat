@echo off
chcp 65001 >nul
cd /d "%~dp0backend"
if not exist ".venv\Scripts\python.exe" (
  echo 还没安装，请先双击「一键安装.bat」。
  pause
  exit /b 1
)
echo.
echo ============================================
echo  智能客服正在启动...
echo  电脑后台  http://localhost:8765/admin
echo  手机扫码  http://localhost:8765/mobile
echo             （电脑打开此地址，手机扫二维码）
echo  挂件演示  http://localhost:8765/widget-demo.html
echo.
echo  停止服务：按 Ctrl+C，或双击「停止客服系统.bat」
echo ============================================
echo.
start /b cmd /c "ping -n 5 127.0.0.1 >nul && start "" http://localhost:8765/admin"
".venv\Scripts\python.exe" -m uvicorn main:app --host 0.0.0.0 --port 8765
pause
