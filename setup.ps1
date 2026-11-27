# Sets the photo sorter up, or checks an existing setup. Safe to run again.
#
#     powershell -ExecutionPolicy Bypass -File setup.ps1
#
# The only steps that use the internet are pip and get_model.py, and each fetches
# only what is missing.

$ErrorActionPreference = 'Stop'

function Invoke-Step {
    param([string]$Title, [string]$Program, [string[]]$Arguments, [string]$Advice)
    Write-Host ''
    Write-Host "== $Title"
    # A program's warnings on stderr are not failures; only its exit code decides.
    $ErrorActionPreference = 'Continue'
    $global:LASTEXITCODE = -1
    & $Program @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "$Title failed (exit code $LASTEXITCODE). $Advice"
    }
}

$root = $PSScriptRoot
$venv = Join-Path $root '.venv'
$python = Join-Path $venv 'Scripts\python.exe'
$names = 'PYTHONDONTWRITEBYTECODE', 'ORT_DISABLE_TELEMETRY', 'HF_HUB_OFFLINE'
$before = @{}
foreach ($name in $names) { $before[$name] = [Environment]::GetEnvironmentVariable($name) }
$status = 0

Push-Location -LiteralPath $root
try {
    $env:PYTHONDONTWRITEBYTECODE = '1'
    $env:ORT_DISABLE_TELEMETRY = '1'
    $env:HF_HUB_OFFLINE = '1'

    if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
        if (-not (Get-Command py -ErrorAction SilentlyContinue)) {
            throw 'Python was not found. Install Python 3.14 (64-bit) from python.org, then run this again.'
        }
        Invoke-Step 'Creating the Python environment' 'py' @('-3.14', '-m', 'venv', $venv) 'Is Python 3.14 installed?'
    }

    Invoke-Step 'Installing the required packages' $python @('-B', '-m', 'pip', 'install',
        '--disable-pip-version-check', '-r', (Join-Path $root 'requirements.txt')) 'Check the internet connection and run this again.'

    Invoke-Step 'Checking the model runtime' $python @('-B', (Join-Path $root 'scripts\runtime.py'), '--check') `
        'The installed model runtime is not the checked copy, so it will not be used. Stop here and ask for help.'

    Invoke-Step 'Getting the labelling model' $python @('-B', (Join-Path $root 'scripts\get_model.py')) `
        'Check the internet connection and run this again.'

    Invoke-Step 'Preparing the folder list' $python @('-B', (Join-Path $root 'scripts\label_local.py'), '--embed') `
        'Ask for help.'

    Write-Host ''
    Write-Host 'Setup is finished. Double-click start.bat to open the photo sorter.'
}
catch {
    Write-Host ''
    Write-Host "Setup stopped: $($_.Exception.Message)" -ForegroundColor Red
    $status = 1
}
finally {
    foreach ($name in $names) { [Environment]::SetEnvironmentVariable($name, $before[$name]) }
    Pop-Location
}
exit $status
