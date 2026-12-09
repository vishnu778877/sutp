@echo off
setlocal EnableExtensions
title SUTP - start
cd /d "%~dp0"

if not exist ".runtime\pgsql\bin\pg_ctl.exe" ( echo Portable Postgres missing in .runtime & pause & exit /b 1 )
if not exist "backend\.venv\Scripts\python.exe" ( echo Backend venv missing & pause & exit /b 1 )

echo Starting SUTP in the background (database, API, worker, dashboard)...
wscript.exe "%~dp0sutp-start-hidden.vbs"

echo Waiting for http://localhost:3000 ...
set /a tries=0
:wait
powershell -NoProfile -Command "try { Invoke-WebRequest -UseBasicParsing -TimeoutSec 5 http://127.0.0.1:3000/login | Out-Null; Invoke-WebRequest -UseBasicParsing -TimeoutSec 5 http://127.0.0.1:8000/docs | Out-Null; exit 0 } catch { exit 1 }" >nul 2>&1
if %errorlevel% equ 0 goto up
set /a tries+=1
if %tries% geq 40 ( echo Not answering yet - check the files in the logs folder. & pause & exit /b 1 )
timeout /t 3 /nobreak >nul
goto wait
:up
start "" http://localhost:3000
echo.
echo  SUTP is running in the background - you can close this window.
echo  Dashboard: http://localhost:3000    Logs: %~dp0logs
echo  Stop: stop-local.bat
timeout /t 8 >nul
