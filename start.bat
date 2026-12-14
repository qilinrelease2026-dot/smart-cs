@echo off
chcp 65001 >nul
rem 兼容旧入口：实际启动逻辑统一走「启动客服系统.bat」
call "%~dp0启动客服系统.bat"
