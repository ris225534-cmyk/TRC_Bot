$ErrorActionPreference = "Stop"

$projectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$venvPythonPath = Join-Path $projectRoot "venv\Scripts\python.exe"
$venvConfigPath = Join-Path $projectRoot "venv\pyvenv.cfg"
$venvSitePackagesPath = Join-Path $projectRoot "venv\Lib\site-packages"
$mainPath = Join-Path $projectRoot "main.py"
$restartDelaySeconds = 15
$restartableExitCodes = @(10)

if (-not (Test-Path $mainPath)) {
    Write-Host "main.py not found: $mainPath"
    exit 2
}

function Get-PythonCommand {
    function Test-PythonInterpreter([string]$candidatePath) {
        if (-not (Test-Path $candidatePath)) {
            return $false
        }

        try {
            & $candidatePath --version *> $null
            return $LASTEXITCODE -eq 0
        }
        catch {
            return $false
        }
    }

    if (Test-PythonInterpreter $venvPythonPath) {
        return @{
            Path = $venvPythonPath
            UseVenvSitePackages = $false
        }
    }

    if (Test-Path $venvConfigPath) {
        $cfgLines = Get-Content $venvConfigPath
        foreach ($line in $cfgLines) {
            if ($line -like "executable = *") {
                $basePython = $line.Substring("executable = ".Length).Trim()
                if (Test-PythonInterpreter $basePython) {
                    return @{
                        Path = $basePython
                        UseVenvSitePackages = $true
                    }
                }
            }
        }
    }

    $command = Get-Command python -ErrorAction SilentlyContinue
    if ($command -and (Test-PythonInterpreter $command.Source)) {
        return @{
            Path = $command.Source
            UseVenvSitePackages = $true
        }
    }

    return $null
}

$pythonCommand = Get-PythonCommand
if ($null -eq $pythonCommand) {
    Write-Host "No working Python interpreter was found."
    exit 2
}

Set-Location $projectRoot

while ($true) {
    $startedAt = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
    Write-Host "[$startedAt] Starting TRC Bot supervisor run..."

    $env:PYTHONPATH = $null
    if ($pythonCommand.UseVenvSitePackages -and (Test-Path $venvSitePackagesPath)) {
        $env:PYTHONPATH = $venvSitePackagesPath
        Write-Host "Using base Python with venv site-packages: $($pythonCommand.Path)"
    }
    else {
        Write-Host "Using Python interpreter: $($pythonCommand.Path)"
    }

    & $pythonCommand.Path $mainPath
    $exitCode = $LASTEXITCODE

    $finishedAt = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
    Write-Host "[$finishedAt] TRC Bot stopped with exit code $exitCode."

    if ($restartableExitCodes -notcontains $exitCode) {
        Write-Host "Exit code does not require restart. Supervisor is stopping."
        exit $exitCode
    }

    Write-Host "Restarting in $restartDelaySeconds seconds..."
    Start-Sleep -Seconds $restartDelaySeconds
}
