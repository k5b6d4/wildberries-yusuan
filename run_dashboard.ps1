$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$Script = Join-Path $Root "web_dashboard.py"
$Logs = Join-Path $Root "logs"
$Log = Join-Path $Logs "dashboard_launcher.log"

if (!(Test-Path -LiteralPath $Logs)) {
    New-Item -ItemType Directory -Path $Logs | Out-Null
}

function Write-LauncherLog {
    param([string]$Message)
    $stamp = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
    "$stamp $Message" | Tee-Object -FilePath $Log -Append
}

Write-LauncherLog "Starting dashboard at http://127.0.0.1:8787"
Push-Location $Root
try {
    & python $Script
}
finally {
    Pop-Location
}
