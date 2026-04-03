$ErrorActionPreference = "Stop"

$taskName = "TRC Bot Forever"
$projectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$runnerPath = Join-Path $projectRoot "start_bot_hidden.vbs"

if (-not (Test-Path $runnerPath)) {
    throw "start_bot_hidden.vbs not found: $runnerPath"
}

$taskCommand = "wscript.exe `"$runnerPath`""

schtasks /Create /F /TN $taskName /SC ONLOGON /TR $taskCommand | Out-Null

if ($LASTEXITCODE -ne 0) {
    throw "Failed to create scheduled task."
}

Write-Host "Scheduled task '$taskName' created."
Write-Host "TRC Bot will start automatically when you log into Windows."
