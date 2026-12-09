@echo off
title WhatsApp Reply Assistant - Setup
cd /d "%~dp0"

where node >nul 2>&1
if errorlevel 1 (
  echo Node.js is not installed. Installing it now...
  winget install -e --id OpenJS.NodeJS.LTS --accept-source-agreements --accept-package-agreements
  if errorlevel 1 (
    echo.
    echo Could not install Node.js automatically.
    echo Please install the LTS version from https://nodejs.org and run setup.bat again.
    start https://nodejs.org
    pause
    exit /b 1
  )
  echo.
  echo Node.js installed. Close this window and double-click setup.bat again.
  pause
  exit /b 0
)

echo Installing dependencies (this takes a few minutes the first time)...
call npm install
if errorlevel 1 (
  echo.
  echo npm install failed. Check your internet connection and try again.
  pause
  exit /b 1
)

node scripts\setup.js
echo.
pause
