@echo off
REM Stop SUTP from starting automatically at Windows sign-in (does not stop it if it is running now: use stop-local.bat).
powershell -NoProfile -Command "$l = Join-Path ([Environment]::GetFolderPath('Startup')) 'SUTP.lnk'; if (Test-Path $l) { Remove-Item $l; Write-Host 'Autostart OFF' } else { Write-Host 'Autostart was not on' }"
pause
