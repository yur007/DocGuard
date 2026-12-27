@echo off
chcp 65001 >nul
cd /d "%~dp0"
title DocGuard 可视化控制台
echo 正在启动 DocGuard 可视化控制台...
where py >nul 2>&1
if %errorlevel%==0 (
    py -3 "%~dp0docguard_web.py"
) else (
    python "%~dp0docguard_web.py"
)
if errorlevel 1 (
    echo.
    echo [错误] 启动失败，请确认本机已安装 Python 3.10+。
    pause
)
