<#
.SYNOPSIS
  Launch the Phase 3B dry-run soak: python -m src.bot --dry-run with
  console output mirrored to logs\daemon.log. Prevents double instances
  via a lockfile (logs\bot.lock containing the PID).
.EXAMPLE
  pwsh -File scripts\run_dry_soak.ps1
#>
$ErrorActionPreference = 'Stop'
$RepoRoot = Split-Path -Parent $PSScriptRoot
Set-Location $RepoRoot

New-Item -ItemType Directory -Force logs | Out-Null
$LockFile = Join-Path $RepoRoot 'logs\bot.lock'
if (Test-Path $LockFile) {
    $OldPid = (Get-Content $LockFile -Raw).Trim()
    if ($OldPid -match '^\d+$' -and (Get-Process -Id ([int]$OldPid) -ErrorAction SilentlyContinue)) {
        Write-Host "Dry-run bot already running (PID $OldPid, lockfile $LockFile). Refusing a second instance."
        exit 1
    }
    Write-Host "Removing stale lockfile (PID $OldPid not running)."
    Remove-Item $LockFile -Force
}
$PID | Out-File -Encoding ascii $LockFile
Write-Host "Lockfile written: $LockFile (PID $PID)"
Write-Host "To stop: create file KILL_SWITCH in repo root (blocks entries), then Ctrl+C here."

try {
    & (Join-Path $RepoRoot '.venv\Scripts\Activate.ps1')
    Write-Host "Starting: python -m src.bot --dry-run  (logging to logs\daemon.log)"
    & python -m src.bot --dry-run 2>&1 | Tee-Object -FilePath (Join-Path $RepoRoot 'logs\daemon.log') -Append
    exit $LASTEXITCODE
}
finally {
    if (Test-Path $LockFile) { Remove-Item $LockFile -Force }
    Write-Host 'Lockfile removed.'
}
