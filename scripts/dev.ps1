$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$pythonExe = Join-Path $projectRoot 'backend\.venv\Scripts\python.exe'
$nodeDirectory = Join-Path $projectRoot '.tools\node-v24.22.2-win-x64'
if (-not (Test-Path -LiteralPath $pythonExe)) { throw 'Project Python environment is missing. See docs/local-development.md.' }
$env:PATH = "$(Split-Path -Parent $pythonExe);$nodeDirectory;$env:PATH"
$env:VIRTUAL_ENV = Join-Path $projectRoot 'backend\.venv'
Write-Host 'MBOSS development environment enabled for this PowerShell session.'
python --version
node --version
