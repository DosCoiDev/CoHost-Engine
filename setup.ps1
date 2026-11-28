param([string]$Python = 'python')
$ErrorActionPreference = 'Stop'
Push-Location $PSScriptRoot
try {
    & $Python -c "import sys; assert (3,14) <= sys.version_info < (3,15), 'Use Python 3.14 x64 for this locked preview'"
    if ($LASTEXITCODE -ne 0) { throw 'Python version check failed' }
    if (-not (Test-Path -LiteralPath '.venv/Scripts/python.exe')) {
        & $Python -m venv .venv
        if ($LASTEXITCODE -ne 0) { throw 'Virtual environment creation failed' }
    }
    & ./.venv/Scripts/python.exe -m pip install -r requirements.lock.txt
    if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed' }
    if (-not (Test-Path -LiteralPath 'config.json')) { Copy-Item -LiteralPath config.example.json -Destination config.json }
    Write-Host 'Setup complete. Try: ./.venv/Scripts/python.exe main.py --demo --text-only --turns 6'
} finally { Pop-Location }
