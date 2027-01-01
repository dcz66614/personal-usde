@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul
echo Public market data only. No account or order access.
py -3 -X utf8 -m lab scan
if not errorlevel 1 start "" "%~dp0output\scan.html"
pause
