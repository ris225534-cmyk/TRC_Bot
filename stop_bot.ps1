$ErrorActionPreference = "Stop"

$projectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$lockPath = Join-Path $projectRoot ".runtime\trc_bot.lock"

if (-not (Test-Path $lockPath)) {
    Write-Host "TRC Bot is not running or the lock file is missing."
    exit 0
}

$pidText = (Get-Content $lockPath -Raw).Trim()
if (-not $pidText) {
    Write-Host "Lock file is empty."
    exit 0
}

$botPid = [int]$pidText
$process = Get-Process -Id $botPid -ErrorAction SilentlyContinue

if ($null -eq $process) {
    Remove-Item $lockPath -Force -ErrorAction SilentlyContinue
    Write-Host "Bot process was not found. Stale lock file removed."
    exit 0
}

Stop-Process -Id $botPid -Force
Start-Sleep -Seconds 1
Remove-Item $lockPath -Force -ErrorAction SilentlyContinue

Write-Host "TRC Bot stopped."
