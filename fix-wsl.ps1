# Repairs a half-finished WSL install without rebooting (requires admin).
# Used by start-sutp.bat when VirtualMachinePlatform is already enabled but WSL is not registered.
$ErrorActionPreference = 'Stop'
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

Write-Host "Stopping stuck Windows Installer processes..."
Get-Process msiexec -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
try { Stop-Service msiserver -Force -ErrorAction Stop } catch { }

Write-Host "Restarting the app-install services (clears a stuck package queue without a reboot)..."
foreach ($s in 'AppXSvc', 'ClipSVC') {
    try { Stop-Service $s -Force -ErrorAction Stop } catch { Write-Host "  could not stop $s : $($_.Exception.Message)" }
}
& sc.exe stop AppXSvc | Out-Null
Start-Sleep 3
foreach ($s in 'ClipSVC', 'AppXSvc') {
    try { Start-Service $s -ErrorAction Stop } catch { Write-Host "  could not start $s : $($_.Exception.Message)" }
}

Write-Host "Finding latest WSL release..."
$rel = Invoke-RestMethod -UseBasicParsing -Headers @{ 'User-Agent' = 'wsl-repair' } https://api.github.com/repos/microsoft/WSL/releases/latest
$asset = $rel.assets | Where-Object { $_.name -match '^wsl\..*\.x64\.msi$' } | Select-Object -First 1
if (-not $asset) { throw "Could not find the x64 WSL installer in release $($rel.tag_name)" }

$dir = Join-Path $env:TEMP 'wsl-install'
New-Item -ItemType Directory -Force $dir | Out-Null
$msi = Join-Path $dir $asset.name
if ((Test-Path $msi) -and (Get-Item $msi).Length -eq $asset.size) {
    Write-Host "Using already-downloaded $($asset.name)"
} else {
    Write-Host "Downloading $($asset.name)..."
    Invoke-WebRequest -UseBasicParsing -Uri $asset.browser_download_url -OutFile $msi
}

Write-Host "Installing WSL $($rel.tag_name) (no restart, max 10 minutes)..."
$log = Join-Path $dir 'wsl-install.log'
$p = Start-Process msiexec.exe -ArgumentList '/i', "`"$msi`"", '/qn', '/norestart', '/l*v', "`"$log`"" -PassThru
if (-not $p.WaitForExit(600000)) {
    Get-Process msiexec -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
    throw "WSL installer hung again (Windows app-install service is stuck). See $log"
}
Write-Host "Installer exit code: $($p.ExitCode)  (0 = ok, 3010 = ok but wants a reboot)"
if ($p.ExitCode -ne 0 -and $p.ExitCode -ne 3010) { throw "WSL install failed - see $log" }

Write-Host "Starting WSL service..."
Start-Service WSLService
& wsl.exe --update --web-download 2>$null | Out-Null
& wsl.exe --set-default-version 2 2>$null | Out-Null
& wsl.exe --status
if ($LASTEXITCODE -ne 0) { throw "WSL still not working after repair." }
Write-Host "WSL repaired."
