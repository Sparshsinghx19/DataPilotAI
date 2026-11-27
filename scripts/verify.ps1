# Run every Milestone 0 quality gate. Usage (from the repository root):
#   powershell -ExecutionPolicy Bypass -File scripts/verify.ps1
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot

function Invoke-Step([string]$Name, [string]$Dir, [scriptblock]$Command) {
    Write-Host "==> $Name" -ForegroundColor Cyan
    Push-Location (Join-Path $root $Dir)
    try {
        & $Command
        if ($LASTEXITCODE -ne 0) { throw "$Name failed (exit $LASTEXITCODE)" }
    } finally {
        Pop-Location
    }
}

Invoke-Step "API: ruff lint"       "apps/api" { uv run ruff check . }
Invoke-Step "API: ruff format"     "apps/api" { uv run ruff format --check . }
Invoke-Step "API: mypy"            "apps/api" { uv run mypy }
Invoke-Step "API: pytest"          "apps/api" { uv run pytest }
Invoke-Step "Web: typecheck"       "apps/web" { npm run typecheck }
Invoke-Step "Web: lint"            "apps/web" { npm run lint }
Invoke-Step "Web: build"           "apps/web" { npm run build }
Invoke-Step "Compose: config"      "."        { docker compose --env-file .env.example config --quiet }

Write-Host "All checks passed." -ForegroundColor Green
