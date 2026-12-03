# Start the local DataPilot AI stack (Windows PowerShell 5.1+).
#
#   powershell -ExecutionPolicy Bypass -File scripts/start-dev.ps1          # print the commands
#   powershell -ExecutionPolicy Bypass -File scripts/start-dev.ps1 -Start   # open one window per process
#
# Processes: PostgreSQL + Redis (Docker Compose), API, execution worker (needs Docker for the
# sandbox runner), scheduler (M7: schedules, alerts and retention; needs PostgreSQL and Redis only,
# never the Docker socket) and the web app. The script does not stop, reset or replace anything:
# it never removes volumes, and it skips a process whose port is already in use.
param(
    [switch]$Start,
    [switch]$SkipMigrate
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$api = Join-Path $root "apps/api"
$web = Join-Path $root "apps/web"

function Test-Port([int]$Port) {
    $null -ne (Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue)
}

$steps = @(
    @{ Name = "Data stores"; Dir = $root; Cmd = "docker compose up -d postgres redis"; Port = 0 },
    @{ Name = "Migrations"; Dir = $api; Cmd = "uv run alembic upgrade head"; Port = 0 },
    @{ Name = "API"; Dir = $api; Cmd = "uv run uvicorn app.main:create_app --factory --reload"; Port = 8000 },
    @{ Name = "Execution worker"; Dir = $api; Cmd = "uv run python -m app.execution.worker"; Port = 0 },
    @{ Name = "Scheduler"; Dir = $api; Cmd = "uv run python -m app.operations.scheduler"; Port = 0 },
    @{ Name = "Web"; Dir = $web; Cmd = "npm run dev"; Port = 3000 }
)

if (-not $Start) {
    Write-Host "Run each long-running command in its own terminal:" -ForegroundColor Cyan
    foreach ($s in $steps) {
        Write-Host ("  [{0}]  cd `"{1}`"; {2}" -f $s.Name, $s.Dir, $s.Cmd)
    }
    Write-Host "The sandbox image is built once with:" -ForegroundColor Cyan
    Write-Host "  docker build -t datapilot-runner:1 -f infra/runner/Dockerfile apps/api/app/execution"
    Write-Host "Re-run with -Start to open these in separate windows."
    return
}

Push-Location $root
try {
    Write-Host "==> Data stores" -ForegroundColor Cyan
    docker compose up -d postgres redis
    if ($LASTEXITCODE -ne 0) { throw "docker compose failed (is Docker Desktop running?)" }
    if (-not $SkipMigrate) {
        Write-Host "==> Migrations" -ForegroundColor Cyan
        Push-Location $api
        try {
            uv run alembic upgrade head
            if ($LASTEXITCODE -ne 0) { throw "alembic upgrade failed" }
        } finally { Pop-Location }
    }
} finally { Pop-Location }

foreach ($s in $steps | Select-Object -Skip 2) {
    if ($s.Port -gt 0 -and (Test-Port $s.Port)) {
        Write-Host ("==> {0}: port {1} is already in use; leaving the running instance alone." -f $s.Name, $s.Port) -ForegroundColor Yellow
        continue
    }
    Write-Host ("==> {0}" -f $s.Name) -ForegroundColor Cyan
    $command = "Set-Location -LiteralPath '{0}'; `$host.UI.RawUI.WindowTitle = 'DataPilot {1}'; {2}" -f $s.Dir, $s.Name, $s.Cmd
    Start-Process powershell -ArgumentList @("-NoExit", "-Command", $command) | Out-Null
}
Write-Host "Started. API http://localhost:8000 - Web http://localhost:3000/operations" -ForegroundColor Green
Write-Host "Note: a second worker or scheduler is safe (claims are locked), but one of each is enough."
