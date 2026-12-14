@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo ============================================
echo  卸载智能客服
echo ============================================
echo.
echo 本操作会删除：桌面快捷方式、Python 运行环境（.venv）
echo 本操作【不会】删除：店铺数据、知识库、订单、会话
echo   数据位置：%~dp0backend\data\
echo   如需彻底删除，请手动删除上面这个目录。
echo.
set /p CONFIRM=确认卸载请输入 y 后回车：
if /i not "%CONFIRM%"=="y" (
  echo 已取消。
  timeout /t 2 >nul
  exit /b 0
)
powershell -NoProfile -Command "$p=[IO.Path]::Combine([Environment]::GetFolderPath('Desktop'),'智能客服.lnk'); if(Test-Path $p){Remove-Item $p -Force}"
if exist "backend\.venv" rmdir /s /q "backend\.venv"
echo 卸载完成，业务数据已保留。
timeout /t 3 >nul
