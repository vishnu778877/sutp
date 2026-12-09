@echo off
REM Start SUTP automatically (in the background) every time you sign in to Windows.
REM Adds a shortcut to your personal Startup folder; no admin rights needed. Undo with autostart-off.bat.
powershell -NoProfile -Command "$l = Join-Path ([Environment]::GetFolderPath('Startup')) 'SUTP.lnk'; $s = (New-Object -ComObject WScript.Shell).CreateShortcut($l); $s.TargetPath = \"$env:WINDIR\System32\wscript.exe\"; $s.Arguments = '\"%~dp0sutp-start-hidden.vbs\"'; $s.WorkingDirectory = '%~dp0'; $s.Description = 'Start SUTP in the background'; $s.Save(); Write-Host ('Autostart ON: ' + $l)"
pause
