@echo off
cd /d "%~dp0"
echo Stopping SUTP (service, API, worker, dashboard)...
powershell -NoProfile -Command "$all = Get-CimInstance Win32_Process; $svc = $all | Where-Object { $_.Name -eq 'powershell.exe' -and $_.CommandLine -match 'sutp-service\.ps1' }; $svc | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }; $p = $all | Where-Object { ($_.Name -eq 'python.exe' -and $_.CommandLine -match 'app\.worker|uvicorn app\.main') -or ($_.Name -eq 'node.exe' -and $_.CommandLine -match 'server\.js') }; $w = $p | ForEach-Object { $pp = $_.ParentProcessId; $all | Where-Object { $_.ProcessId -eq $pp -and $_.Name -eq 'cmd.exe' } }; @($p) + @($w) | Where-Object { $_ } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
echo Stopping database...
"%~dp0.runtime\pgsql\bin\pg_ctl.exe" -D "%~dp0.runtime\pgdata" stop -m fast
echo Done.
timeout /t 5 >nul
