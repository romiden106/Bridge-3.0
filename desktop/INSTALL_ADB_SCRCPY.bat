@echo off
setlocal
cd /d "%~dp0"
title GlassBridge - Update ADB and scrcpy
echo Close GlassBridge and all scrcpy windows before continuing.
echo This installs official Android platform-tools and scrcpy into this folder.
echo It may restart the local ADB service and disconnect other debug sessions.
echo It does NOT remove your pairing keys or GlassBridge data.
echo.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0INSTALL_ADB_SCRCPY.ps1"
if errorlevel 1 (
  echo.
  echo Update did not finish. Read the error above and retry.
  pause
  exit /b 1
)
echo.
echo Installation complete. Close this window and open START_GLASSBRIDGE.bat.
pause
