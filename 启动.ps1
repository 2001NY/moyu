$ErrorActionPreference = 'Stop'

$projectRoot = $PSScriptRoot
$venvPython = Join-Path $projectRoot '.venv\Scripts\python.exe'

if (-not (Test-Path -LiteralPath $venvPython -PathType Leaf)) {
    Write-Host 'Creating project virtual environment .venv ...'

    $pyLauncher = Get-Command 'py' -ErrorAction SilentlyContinue
    if ($pyLauncher) {
        & $pyLauncher.Source -3 -m venv (Join-Path $projectRoot '.venv')
    }
    else {
        $pythonCommand = Get-Command 'python' -ErrorAction SilentlyContinue
        if (-not $pythonCommand) {
            throw 'Python was not found. Install Python 3.11 or newer first.'
        }
        & $pythonCommand.Source -m venv (Join-Path $projectRoot '.venv')
    }

    if ($LASTEXITCODE -ne 0) {
        throw 'Failed to create .venv. Make sure Python 3.11 or newer is installed.'
    }
}

$dependencyCheck = "import importlib.util, sys; modules = ('ttkbootstrap', 'bs4', 'chardet', 'lxml', 'PIL', 'requests'); sys.exit(0 if all(importlib.util.find_spec(name) for name in modules) else 1)"
& $venvPython -c $dependencyCheck
if ($LASTEXITCODE -ne 0) {
    Write-Host 'Installing project dependencies in .venv ...'
    & $venvPython -m pip install .
    if ($LASTEXITCODE -ne 0) {
        throw 'Dependency installation failed. Check the network and pip index settings.'
    }
}

Write-Host 'Starting Moyu Reader ...'
& $venvPython (Join-Path $projectRoot 'main.py')
if ($LASTEXITCODE -ne 0) {
    throw "Moyu Reader exited with code $LASTEXITCODE"
}