Param(
  [string]$PythonPath = "",
  [string]$AppName = "alpharive-trade-service"
)

$ErrorActionPreference = "Stop"
$serviceRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$ecosystemFile = Join-Path $serviceRoot "ecosystem.config.cjs"

if (-not (Test-Path $ecosystemFile)) {
  throw "Missing PM2 ecosystem file at $ecosystemFile"
}

if ($PythonPath) {
  $env:TRADE_SERVICE_PYTHON = $PythonPath
}

pm2 start $ecosystemFile --only $AppName --update-env
pm2 save
pm2 status $AppName
