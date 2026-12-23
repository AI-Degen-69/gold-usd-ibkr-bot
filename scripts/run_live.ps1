<#
.SYNOPSIS
  Gated live launcher. Mirrors run_dry_soak.ps1 (venv, single-instance
  lockfile logs\bot.lock with stale-lock detection, Tee to a daemon log),
  EXCEPT it first runs scripts\check_live_ready.py and REFUSES to start
  the bot unless that preflight exits 0 (READY FOR --live: YES).
  Only then launches: python -m src.bot --live --delay-offset-sec 10 --risk-usd 50 --max-shares-per-strat 5
  Output goes to logs\daemon_live.log. The lockfile is written only after
  the gate passes, so a refused launch leaves no stale lock behind.
.EXAMPLE
  pwsh -File scripts\run_live.ps1
#>
$ErrorActionPreference = 'Stop'
$RepoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $RepoRoot

New-Item -ItemType Directory -Force logs | Out-Null
$LockFile = Join-Path $RepoRoot 'logs\bot.lock'
if (Test-Path $LockFile) {
    $OldPid = (Get-Content $LockFile -Raw).Trim()
    if ($OldPid -match '^\d+$' -and (Get-Process -Id ([int]$OldPid) -ErrorAction SilentlyContinue)) {
        Write-Host "Bot already running (PID $OldPid, lockfile $LockFile). Refusing a second instance."
        exit 1
    }
    Write-Host "Removing stale lockfile (PID $OldPid not running)."
    Remove-Item $LockFile -Force
}

$VenvPython = Join-Path $RepoRoot '.venv\Scripts\python.exe'
Write-Host 'Running live-readiness preflight: python scripts/check_live_ready.py'
& $VenvPython scripts/check_live_ready.py
if ($LASTEXITCODE -ne 0) {
    Write-Host 'REFUSED TO START --live: check_live_ready.py did not pass (exit code' $LASTEXITCODE '). Bot NOT started; no lockfile written.'
    exit $LASTEXITCODE
}
Write-Host 'Preflight PASSED (READY FOR --live: YES). Starting live bot.'

$PID | Out-File -Encoding ascii $LockFile
Write-Host "Lockfile written: $LockFile (PID $PID)"
Write-Host 'Emergency stop: create file KILL_SWITCH in repo root (blocks entries), then Ctrl+C here.'

try {
    & (Join-Path $RepoRoot '.venv\Scripts\Activate.ps1')
    Write-Host 'Starting: python -m src.bot --live --delay-offset-sec 10 --risk-usd 50 --max-shares-per-strat 5  (logging to logs\daemon_live.log)'
    & python -m src.bot --live --delay-offset-sec 10 --risk-usd 50 --max-shares-per-strat 5 2>&1 | Tee-Object -FilePath (Join-Path $RepoRoot 'logs\daemon_live.log') -Append
    exit $LASTEXITCODE
}
finally {
    if (Test-Path $LockFile) { Remove-Item $LockFile -Force }
    Write-Host 'Lockfile removed.'
}
