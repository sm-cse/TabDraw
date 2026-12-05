@echo off
rem TabDraw launcher: asks for administrator rights once (for the firewall rule), then starts.
net session >nul 2>&1
if errorlevel 1 (
  echo Asking for administrator rights...
  if "%~1"=="" (
    powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
  ) else (
    powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -ArgumentList '%*' -Verb RunAs"
  )
  exit /b
)
cd /d "%~dp0"
title TabDraw
echo.
echo   Starting TabDraw...
where python >nul 2>&1
if errorlevel 1 (
  echo.
  echo   Python was not found. Install Python 3.10+ from python.org
  echo   and tick "Add python.exe to PATH" during setup.
  echo.
  pause
  exit /b
)
python -u launch.py %*
echo.
echo   TabDraw has stopped.
pause
