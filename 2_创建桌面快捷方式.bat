@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo 正在为您在桌面创建「DocGuard 文档助手」快捷方式...
powershell -NoProfile -ExecutionPolicy Bypass -Command "$pyw = (Get-Command pythonw.exe -ErrorAction SilentlyContinue).Source; if (-not $pyw) { $pyw = 'pythonw.exe' }; $ws = New-Object -ComObject WScript.Shell; $desktop = [Environment]::GetFolderPath('Desktop'); $lnk = $ws.CreateShortcut((Join-Path $desktop 'DocGuard 文档助手.lnk')); $lnk.TargetPath = $pyw; $lnk.Arguments = '\"' + (Join-Path '%~dp0' 'docguard_tray.pyw') + '\"'; $lnk.WorkingDirectory = '%~dp0'; $lnk.IconLocation = (Join-Path '%~dp0' 'web\docguard.ico'); $lnk.Description = 'DocGuard 本地文档安全治理与离线语义检索工作台'; $lnk.Save(); Write-Host '[完成] 已在桌面创建快捷方式: DocGuard 文档助手.lnk'"
echo.
echo 提示：你可以右键桌面快捷方式选择「固定到任务栏」，以后随时一键呼出！
pause
