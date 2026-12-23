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
    Write-Host "Dashboard is already running (PID $ExistingPid) at $Url"
    Write-Host 'Opening browser...'
    Start-Process $Url
    exit 0
}

if ($Background) {
    $Proc = Start-DashboardProcess
    Write-Host "Dashboard started in background (PID $($Proc.Id)) at $Url"
    Write-Host "Logs: $OutLog"
    exit 0
}

function Get-NewLogLines([string]$Path, [ref]$Offset, [ref]$Partial) {
    $Lines = @()
    if (-not (Test-Path $Path)) { return $Lines }
    $Fs = [System.IO.File]::Open($Path, 'Open', 'Read', 'ReadWrite')
    try {
        if ($Fs.Length -gt $Offset.Value) {
            [void]$Fs.Seek($Offset.Value, 'Begin')
            $Buf = New-Object byte[] ($Fs.Length - $Offset.Value)
            $N = $Fs.Read($Buf, 0, $Buf.Length)
            $Offset.Value += $N
            $Chunk = $Partial.Value + [System.Text.Encoding]::UTF8.GetString($Buf, 0, $N)
            $Parts = $Chunk -split "`r?`n"
            $Partial.Value = $Parts[-1]
            if ($Parts.Length -gt 1) { $Lines = $Parts[0..($Parts.Length - 2)] }
        }
    }
    finally {
        $Fs.Dispose()
    }
    return $Lines
}

Remove-Item $OutLog, $ErrLog -ErrorAction SilentlyContinue
$Proc = Start-DashboardProcess

$OutOffset = 0; $OutPartial = ''
$ErrOffset = 0; $ErrPartial = ''
$BrowserOpened = $false
$Done = $false
while (-not $Done) {
    $NewLines = @(Get-NewLogLines $OutLog ([ref]$OutOffset) ([ref]$OutPartial)) +
                @(Get-NewLogLines $ErrLog ([ref]$ErrOffset) ([ref]$ErrPartial))
    foreach ($Line in $NewLines) {
        if (-not $Line) { continue }
        Write-Host $Line
        if (-not $BrowserOpened -and $Line -match 'Uvicorn running on') {
            $BrowserOpened = $true
            Start-Process $Url
        }
        if ($Line -match '"GET / HTTP/1\.1" 200') {
            $Done = $true
            break
        }
    }
    if (-not $Done) {
        if ($Proc.HasExited) {
            Write-Host "Dashboard exited before becoming ready (code $($Proc.ExitCode)). See $OutLog and $ErrLog" -ForegroundColor Red
            exit 1
        }
        Start-Sleep -Milliseconds 150
    }
}

$ListenerPid = (Get-NetTCPConnection -LocalPort 8765 -State Listen -ErrorAction SilentlyContinue |
    Select-Object -First 1).OwningProcess
Write-Host ''
Write-Host 'Dashboard is running in background.'
Write-Host "  URL:  $Url"
if ($ListenerPid) { Write-Host "  PID:  $ListenerPid" }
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
