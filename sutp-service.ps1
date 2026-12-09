# SUTP background service (no Docker): starts the database, API, worker and dashboard with no windows, restarts any part
# that stops, and writes logs to .\logs. Started hidden by sutp-start-hidden.vbs (at Windows sign-in and by run-local.bat).
# Stop everything with stop-local.bat.
$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$RT = Join-Path $Root '.runtime'
$Py = Join-Path $Root 'backend\.venv\Scripts\python.exe'
$Logs = Join-Path $Root 'logs'
New-Item -ItemType Directory -Force $Logs | Out-Null

function Write-Log($msg) { Add-Content -Path (Join-Path $Logs 'service.log') -Value ("{0:yyyy-MM-dd HH:mm:ss}  {1}" -f (Get-Date), $msg) }

# only one copy of the service
$mutex = New-Object System.Threading.Mutex($false, 'Local\SUTP-Service')
if (-not $mutex.WaitOne(0)) { exit 0 }

# keep logs from growing forever
Get-ChildItem $Logs -Filter *.log | Where-Object { $_.Length -gt 20MB } | ForEach-Object { Move-Item $_.FullName ($_.FullName + '.old') -Force }

$env:DATABASE_URL = 'postgresql+psycopg://automate:automate@localhost:55433/automate'   # overrides the Docker value in .env
$env:STORAGE_LOCAL_DIR = Join-Path $Root 'backend\data\attachments'
$env:PYTHONPATH = '.'
$env:PYTHONUNBUFFERED = '1'

function Start-Db {
    & "$RT\pgsql\bin\pg_ctl.exe" -D "$RT\pgdata" status *> $null
    if ($LASTEXITCODE -ne 0) {
        Write-Log 'starting PostgreSQL'
        # Not "& pg_ctl ... *> $null": the server inherits pg_ctl's output handles, so PowerShell would wait forever for
        # them to close. Start pg_ctl without redirection and wait for pg_ctl itself only (it logs to postgres.log).
        $psi = New-Object System.Diagnostics.ProcessStartInfo
        $psi.FileName = "$RT\pgsql\bin\pg_ctl.exe"
        $psi.Arguments = "-D `"$RT\pgdata`" -l `"$Logs\postgres.log`" -o `"-p 55433`" -w -t 120 start"
        $psi.UseShellExecute = $false
        $psi.CreateNoWindow = $true
        $p = [System.Diagnostics.Process]::Start($psi)
        if (-not $p.WaitForExit(150000) -or $p.ExitCode -ne 0) { Write-Log 'PostgreSQL failed to start (see logs\postgres.log)'; return $false }
        Write-Log 'PostgreSQL started'
    }
    return $true
}

$Services = @(
    @{ Name = 'api';      Dir = "$Root\backend"; Cmd = "`"$Py`" -m uvicorn app.main:app --host 127.0.0.1 --port 8000"; Env = @{} },
    @{ Name = 'worker';   Dir = "$Root\backend"; Cmd = "`"$Py`" -m app.worker"; Env = @{} },
    @{ Name = 'frontend'; Dir = "$Root\frontend\.next\standalone"; Cmd = 'node server.js';
       Env = @{ PORT = '3000'; HOSTNAME = '127.0.0.1'; NODE_ENV = 'production' } }
)

function Start-Part($s) {
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = "$env:WINDIR\System32\cmd.exe"
    $log = Join-Path $Logs "$($s.Name).log"
    $psi.Arguments = "/d /c `"$($s.Cmd) >> `"$log`" 2>&1`""
    $psi.WorkingDirectory = $s.Dir
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $true
    foreach ($k in $s.Env.Keys) { $psi.EnvironmentVariables[$k] = $s.Env[$k] }
    $p = [System.Diagnostics.Process]::Start($psi)
    Write-Log "started $($s.Name) (pid $($p.Id))"
    return $p
}

Write-Log '=== service starting ==='
while (-not (Start-Db)) { Start-Sleep 30 }

Push-Location "$Root\backend"
& $Py -m alembic upgrade head *>> "$Logs\migrations.log"
if ($LASTEXITCODE -ne 0) { Write-Log 'migrations failed (see logs\migrations.log)' }
Pop-Location

$procs = @{}
$restarts = @{}
foreach ($s in $Services) { $procs[$s.Name] = Start-Part $s; $restarts[$s.Name] = @() }

while ($true) {
    Start-Sleep 15
    if (-not (Start-Db)) { continue }
    foreach ($s in $Services) {
        $p = $procs[$s.Name]
        if ($p.HasExited) {
            # back off if a part keeps crashing (more than 5 restarts in 10 minutes)
            $recent = @($restarts[$s.Name] | Where-Object { $_ -gt (Get-Date).AddMinutes(-10) })
            if ($recent.Count -ge 5) { continue }
            Write-Log "$($s.Name) stopped (exit $($p.ExitCode)); restarting - see logs\$($s.Name).log"
            $restarts[$s.Name] = $recent + (Get-Date)
            $procs[$s.Name] = Start-Part $s
        }
    }
}
