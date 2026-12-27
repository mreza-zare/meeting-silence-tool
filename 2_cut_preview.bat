@echo off
chcp 65001 >nul
cd /d "%~dp0"
title Cut preview (dry run)
python silence_tool.py cut --dry-run %*
echo.
pause
