<#
.SYNOPSIS
  Local dashboard launcher for GOLD-USD IBKR Bot.
  Activates .venv, builds dashboard/dist if missing, and starts uvicorn
  bound to loopback only (127.0.0.1:8765).
.EXAMPLE
  pwsh -File scripts\run_dashboard.ps1
  pwsh -File scripts\run_dashboard.ps1 -Background
#>
param(
    [switch]$Background
)

$ErrorActionPreference = 'Stop'

if ($Background) {
    $LogDir = Join-Path $PSScriptRoot '..\logs'
    New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
    $OutLog = Join-Path $LogDir 'dashboard.log'
    $ErrLog = Join-Path $LogDir 'dashboard.err.log'
    $Pwsh = (Get-Process -Id $PID).Path
    $Proc = Start-Process -FilePath $Pwsh `
        -ArgumentList '-NoProfile', '-File', "`"$PSCommandPath`"" `
        -WorkingDirectory (Split-Path -Parent $PSScriptRoot) `
        -WindowStyle Hidden `
        -RedirectStandardOutput $OutLog -RedirectStandardError $ErrLog `
        -PassThru
    Write-Host "Dashboard started in background (PID $($Proc.Id)) at http://127.0.0.1:8765"
    Write-Host "Logs: $OutLog"
    exit 0
}

$RepoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $RepoRoot

$VenvActivate = Join-Path $RepoRoot '.venv\Scripts\Activate.ps1'
if (-not (Test-Path $VenvActivate)) {
    Write-Error "Virtual environment not found at $VenvActivate. Create .venv first."
    exit 1
}
& $VenvActivate

$DistIndex = Join-Path $RepoRoot 'dashboard\dist\index.html'
if (-not (Test-Path $DistIndex)) {
    Write-Host 'dashboard/dist missing; building frontend...'
    Push-Location (Join-Path $RepoRoot 'dashboard')
    try {
        if (Get-Command bun -ErrorAction SilentlyContinue) {
            if (-not (Test-Path 'node_modules')) {
                & bun install --frozen-lockfile
                if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
            }
            & bun run build
        } else {
            if (-not (Test-Path 'node_modules')) {
                & npm install
                if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
            }
            & npm run build
        }
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    }
    finally {
        Pop-Location
    }
}

Write-Host 'Starting GOLD-USD IBKR Bot dashboard at http://127.0.0.1:8765'
& uvicorn src.dashboard_api:app --host 127.0.0.1 --port 8765
exit $LASTEXITCODE
