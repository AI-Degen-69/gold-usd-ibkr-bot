<#
.SYNOPSIS
  Local dashboard launcher for GOLD-USD IBKR Bot.
  Starts uvicorn detached in the background by default, prints a short summary,
  and returns to the prompt. Use -Foreground to keep uvicorn attached.
.EXAMPLE
  pwsh -File scripts\run_dashboard.ps1
  pwsh -File scripts\run_dashboard.ps1 -Foreground
#>
param(
    [switch]$Background,
    [switch]$Foreground
)

$ErrorActionPreference = 'Stop'
$Url = 'http://127.0.0.1:8765'
$LogDir = Join-Path $PSScriptRoot '..\logs'
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
$OutLog = (Resolve-Path $LogDir).Path + '\dashboard.log'
$ErrLog = (Resolve-Path $LogDir).Path + '\dashboard.err.log'

function Start-DashboardProcess {
    $Pwsh = (Get-Process -Id $PID).Path
    return Start-Process -FilePath $Pwsh `
        -ArgumentList '-NoProfile', '-File', "`"$PSCommandPath`"", '-Foreground' `
        -WorkingDirectory (Split-Path -Parent $PSScriptRoot) `
        -WindowStyle Hidden `
        -RedirectStandardOutput $OutLog -RedirectStandardError $ErrLog `
        -PassThru
}

if (-not $Foreground) {
    $ExistingPid = (Get-NetTCPConnection -LocalPort 8765 -State Listen -ErrorAction SilentlyContinue |
        Select-Object -First 1).OwningProcess
    if ($ExistingPid) {
        Write-Host "Dashboard is already running in background (PID $ExistingPid) at $Url"
        Write-Host "  Logs: $OutLog"
        Write-Host "  Stop: Stop-Process -Id $ExistingPid -Force"
        Start-Process $Url
        exit 0
    }

    Remove-Item $OutLog, $ErrLog -ErrorAction SilentlyContinue
    $Proc = Start-DashboardProcess
    $Ready = $false
    $Deadline = (Get-Date).AddSeconds(120)
    while ((Get-Date) -lt $Deadline) {
        if ($Proc.HasExited) { break }
        try {
            $Resp = Invoke-WebRequest -Uri "$Url/api/status" -UseBasicParsing -TimeoutSec 2
            if ($Resp.StatusCode -eq 200) { $Ready = $true; break }
        } catch { }
        Start-Sleep -Milliseconds 250
    }
    if (-not $Ready) {
        if (-not $Proc.HasExited) {
            Stop-Process -Id $Proc.Id -Force -ErrorAction SilentlyContinue
        }
        Write-Host "Dashboard failed to start. See $OutLog and $ErrLog" -ForegroundColor Red
        exit 1
    }

    $ListenerPid = (Get-NetTCPConnection -LocalPort 8765 -State Listen -ErrorAction SilentlyContinue |
        Select-Object -First 1).OwningProcess
    if (-not $ListenerPid) { $ListenerPid = $Proc.Id }
    Start-Process $Url
    Write-Host 'Dashboard is running in background.'
    Write-Host "  URL:  $Url"
    Write-Host "  PID:  $ListenerPid"
    Write-Host "  Logs: $OutLog"
    Write-Host "  Stop: Stop-Process -Id $ListenerPid -Force"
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
