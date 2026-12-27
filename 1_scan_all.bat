@echo off
chcp 65001 >nul
cd /d "%~dp0"
title Meeting silence scanner
python silence_tool.py scan %*
echo.
echo Done. Open reports\report.html to see the results.
pause
