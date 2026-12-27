@echo off
chcp 65001 >nul
cd /d "%~dp0"
where pyw >nul 2>&1
if %errorlevel%==0 (
    start "" pyw -3 "%~dp0docguard_tray.pyw"
) else (
    start "" pythonw "%~dp0docguard_tray.pyw"
)
