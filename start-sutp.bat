@echo off
setlocal EnableExtensions
title SUTP - Docker setup and start

REM ---- 1. Re-launch as Administrator if needed ----
net session >nul 2>&1
if %errorlevel% neq 0 (
    echo Requesting administrator rights...
    powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
    exit /b
)

cd /d "%~dp0"
echo.
echo ===== SUTP setup  (folder: %CD%) =====

REM ---- 2. WSL2 ----
echo.
echo [1/5] Checking WSL2...
wsl --status >nul 2>&1
if %errorlevel% neq 0 (
    echo WSL not working - trying an in-place repair without reboot...
    powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0fix-wsl.ps1"
)
wsl --status >nul 2>&1
if %errorlevel% neq 0 (
    echo WSL is still not working. Installing it the standard way...
    wsl --install --no-distribution
    echo.
    echo ************************************************************
    echo  WSL installed. RESTART YOUR PC, then run start-sutp.bat again.
    echo ************************************************************
    pause
    exit /b
)
echo WSL OK.

REM ---- 3. Docker Desktop ----
echo.
echo [2/5] Checking Docker Desktop...
set "DOCKER_EXE=C:\Program Files\Docker\Docker\resources\bin\docker.exe"
set "DOCKER_APP=C:\Program Files\Docker\Docker\Docker Desktop.exe"
if not exist "%DOCKER_APP%" (
    echo Docker Desktop not found. Downloading the official installer from docker.com ^(about 600 MB^)...
    powershell -NoProfile -Command "$ProgressPreference='SilentlyContinue'; [Net.ServicePointManager]::SecurityProtocol='Tls12'; Invoke-WebRequest -UseBasicParsing 'https://desktop.docker.com/win/main/amd64/Docker%%20Desktop%%20Installer.exe' -OutFile \"$env:TEMP\DockerDesktopInstaller.exe\""
    if not exist "%TEMP%\DockerDesktopInstaller.exe" (
        echo Download failed. Check the internet connection and re-run.
        pause
        exit /b 1
    )
    echo Installing Docker Desktop ^(WSL2 backend^) - this takes several minutes, please wait...
    "%TEMP%\DockerDesktopInstaller.exe" install --quiet --accept-license --backend=wsl-2
    echo Installer finished with code %errorlevel%.
    if not exist "%DOCKER_APP%" (
        echo Docker Desktop install failed. Install it manually from https://www.docker.com/products/docker-desktop/ and re-run.
        pause
        exit /b 1
    )
)
set "PATH=C:\Program Files\Docker\Docker\resources\bin;%PATH%"
echo Docker Desktop OK.

REM ---- 4. Start Docker engine ----
echo.
echo [3/5] Starting Docker engine (first start can take a few minutes; accept the Docker terms if a window asks)...
docker info >nul 2>&1
if %errorlevel% neq 0 start "" "%DOCKER_APP%"
set /a tries=0
:waitdocker
docker info >nul 2>&1
if %errorlevel% equ 0 goto dockerup
set /a tries+=1
if %tries% geq 90 (
    echo Docker engine did not start within ~7 minutes. Open Docker Desktop, check for errors, then re-run.
    pause
    exit /b 1
)
timeout /t 5 /nobreak >nul
goto waitdocker
:dockerup
echo Docker engine is running.

REM ---- 5. .env ----
echo.
echo [4/5] Checking .env...
if not exist ".env" (
    copy ".env.example" ".env" >nul
    echo Created .env from .env.example - set MASTER_KEY / JWT_SECRET in it.
) else (
    echo .env OK.
)

REM ---- 6. Stop the no-Docker background service: it uses the same ports (3000, 8000, 55433) ----
echo.
echo Stopping the local (no-Docker) SUTP service and turning off its autostart...
powershell -NoProfile -Command "$all = Get-CimInstance Win32_Process; $all | Where-Object { $_.Name -eq 'powershell.exe' -and $_.CommandLine -match 'sutp-service\.ps1' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }; $p = $all | Where-Object { ($_.Name -eq 'python.exe' -and $_.CommandLine -match 'app\.worker|uvicorn app\.main') -or ($_.Name -eq 'node.exe' -and $_.CommandLine -match 'server\.js') }; $w = $p | ForEach-Object { $pp = $_.ParentProcessId; $all | Where-Object { $_.ProcessId -eq $pp -and $_.Name -eq 'cmd.exe' } }; @($p) + @($w) | Where-Object { $_ } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
if exist "%~dp0.runtime\pgsql\bin\pg_ctl.exe" "%~dp0.runtime\pgsql\bin\pg_ctl.exe" -D "%~dp0.runtime\pgdata" stop -m fast >nul 2>&1
powershell -NoProfile -Command "$l = Join-Path ([Environment]::GetFolderPath('Startup')) 'SUTP.lnk'; if (Test-Path $l) { Remove-Item $l }"

REM ---- 7. Build and run ----
echo.
echo [5/5] Building and starting containers (first build takes several minutes)...
docker compose up --build -d
if %errorlevel% neq 0 (
    echo docker compose failed - see the messages above.
    pause
    exit /b 1
)

echo.
echo Waiting for the dashboard on http://localhost:3000 ...
set /a tries=0
:waitweb
powershell -NoProfile -Command "try { $r = Invoke-WebRequest -UseBasicParsing -TimeoutSec 3 http://localhost:3000; exit 0 } catch { exit 1 }" >nul 2>&1
if %errorlevel% equ 0 goto webup
set /a tries+=1
if %tries% geq 60 goto webtimeout
timeout /t 3 /nobreak >nul
goto waitweb
:webtimeout
echo Dashboard did not answer yet. Check logs with:  docker compose logs api frontend
goto done
:webup
start "" http://localhost:3000

:done
echo.
docker compose ps
echo.
echo ================================================================
echo  Dashboard: http://localhost:3000   (create the first account)
echo  API:       http://localhost:8000
echo  Logs:      docker compose logs -f
echo  Stop:      docker compose down
echo ================================================================
pause
