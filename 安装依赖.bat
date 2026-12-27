@echo off
chcp 65001 >nul
cd /d "%~dp0"
title DocGuard 安装依赖
echo ============================================================
echo   DocGuard 本地离线语义检索依赖安装（使用国内清华镜像加速）
echo ============================================================
echo.
where py >nul 2>&1
if %errorlevel%==0 (
    py -3 -m pip install -r "%~dp0requirements.txt" -i https://pypi.tuna.tsinghua.edu.cn/simple
) else (
    python -m pip install -r "%~dp0requirements.txt" -i https://pypi.tuna.tsinghua.edu.cn/simple
)
if errorlevel 1 (
    echo.
    echo [错误] 依赖安装失败，请检查网络连接或确认已安装 Python 3.10+。
) else (
    echo.
    echo [完成] 依赖安装成功！现在可以双击「1_启动_桌面托盘版.bat」启动 DocGuard。
)
pause
