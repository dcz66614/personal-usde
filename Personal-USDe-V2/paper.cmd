@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul
py -3 -X utf8 -m lab paper
if errorlevel 1 echo Simulation failed. See the message above.
pause
