$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$mysqlExe = Join-Path $projectRoot '.tools\mysql-8.4.13-winx64\bin\mysqld.exe'
$configPath = (Join-Path $projectRoot '.tools\mysql\my.ini').Replace('\','/')
if (Get-NetTCPConnection -LocalPort 3307 -State Listen -ErrorAction SilentlyContinue) {
    Write-Host 'Port 3307 is already in use. Run scripts/check_environment.py to verify the database.'
    return
}
Start-Process -FilePath $mysqlExe -ArgumentList "--defaults-file=$configPath" -WindowStyle Hidden
Write-Host 'MySQL start requested on 127.0.0.1:3307. Run scripts/check_environment.py after startup.'
