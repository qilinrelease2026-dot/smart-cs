@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
echo ============================================
echo   智能客服 SaaS  -  Windows 一键安装
echo ============================================
echo.

where python >nul 2>nul
if errorlevel 1 (
  echo [错误] 没有找到 Python。
  echo 请先到 https://www.python.org/downloads/ 下载安装 Python 3.10 以上版本，
  echo 安装时务必勾选 "Add Python to PATH"，装完重新双击本文件。
  echo.
  pause
  exit /b 1
)

if not exist "backend\.venv\Scripts\python.exe" (
  echo [1/4] 创建独立运行环境（约 10 秒）...
  python -m venv backend\.venv
  if errorlevel 1 goto fail
) else (
  echo [1/4] 运行环境已存在，跳过
)

echo [2/4] 安装依赖（首次约 1-3 分钟，请耐心）...
backend\.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
if errorlevel 1 goto fail

echo [3/4] 初始化数据库...
backend\.venv\Scripts\python.exe -c "import sys;sys.path.insert(0,'backend');import db;db.init_db();print('  数据库就绪')"
if errorlevel 1 goto fail

echo [4/4] 创建桌面快捷方式...
powershell -NoProfile -Command "$w=New-Object -ComObject WScript.Shell; $s=$w.CreateShortcut([IO.Path]::Combine([Environment]::GetFolderPath('Desktop'),'智能客服.lnk')); $s.TargetPath='%~dp0启动客服系统.bat'; $s.WorkingDirectory='%~dp0'; $s.Description='智能客服 SaaS 商家后台'; $s.Save()"

echo.
echo ============================================
echo  安装完成！
echo  双击桌面上的「智能客服」即可启动。
echo  演示账号 admin / admin123
echo  正式对外前请到「店铺设置」改密码。
echo ============================================
echo.
pause
exit /b 0

:fail
echo.
echo [失败] 安装中断。请把上面的报错截图发给技术支持。
pause
exit /b 1
