@echo off
chcp 65001 >nul
cd /d "%~dp0"
title Cut long silences IN-PLACE
echo This will REPLACE the original files: silent parts of 10 minutes or longer will be removed.
echo Each new file is verified before the original is replaced.
echo.
python silence_tool.py cut --in-place --dry-run %*
echo.
choice /C YN /M "Continue and cut originals in place"
if errorlevel 2 goto end
python silence_tool.py cut --in-place %*
:end
echo.
pause
