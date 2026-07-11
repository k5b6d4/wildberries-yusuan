param(
    [int]$RestartDelaySeconds = 10,
    [int]$MaxRestartDelaySeconds = 300,
    [int]$HeartbeatTimeoutSeconds = 120,
    [int]$Port = 8879,
    [string]$StateDb = "",
    [double]$MinIntervalSeconds = 3,
    [double]$FullstatsMinIntervalSeconds = 60,
    [double]$Fullstats429CooldownSeconds = 60
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$Logs = Join-Path $Root "logs"
$SupervisorLog = Join-Path $Logs "wb_api_dispatcher_supervisor.log"
$Heartbeat = Join-Path $Logs "wb_api_dispatcher.heartbeat"

if (!(Test-Path -LiteralPath $Logs)) {
    New-Item -ItemType Directory -Path $Logs | Out-Null
}
if ([string]::IsNullOrWhiteSpace($StateDb)) {
    $StateDb = Join-Path $Logs "wb_api_dispatcher.db"
}

function Write-DispatcherSupervisorLog {
    param([string]$Message)
    $stamp = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
    "$stamp $Message" | Tee-Object -FilePath $SupervisorLog -Append
}

$delay = $RestartDelaySeconds
Write-DispatcherSupervisorLog "Dispatcher supervisor started. root=$Root port=$Port state_db=$StateDb min_interval_seconds=$MinIntervalSeconds fullstats_min_interval_seconds=$FullstatsMinIntervalSeconds fullstats_429_cooldown_seconds=$Fullstats429CooldownSeconds"

while ($true) {
    $startedAt = Get-Date
    Write-DispatcherSupervisorLog "Starting dispatcher process."
    $process = $null
    try {
        $process = Start-Process -FilePath "python" -ArgumentList @("-m", "wb.jobs.wb_api_dispatcher_job", "--state-db", $StateDb, "--port", [string]$Port, "--min-interval-seconds", [string]$MinIntervalSeconds, "--fullstats-min-interval-seconds", [string]$FullstatsMinIntervalSeconds, "--fullstats-429-cooldown-seconds", [string]$Fullstats429CooldownSeconds) -WorkingDirectory $Root -PassThru -WindowStyle Hidden
        while (-not $process.HasExited) {
            Start-Sleep -Seconds 10
            $process.Refresh()
            if (Test-Path -LiteralPath $Heartbeat) {
                $heartbeatAge = [int]((Get-Date) - (Get-Item -LiteralPath $Heartbeat).LastWriteTime).TotalSeconds
                if ($heartbeatAge -gt $HeartbeatTimeoutSeconds) {
                    Write-DispatcherSupervisorLog "Heartbeat stale. killing process id=$($process.Id) heartbeat_age_seconds=$heartbeatAge"
                    Stop-Process -Id $process.Id -Force
                    break
                }
            }
        }
        $process.WaitForExit()
        $exitCode = $process.ExitCode
    }
    catch {
        $exitCode = 1
        Write-DispatcherSupervisorLog "Dispatcher process failed to launch: $($_.Exception.Message)"
    }

    $runtime = [int]((Get-Date) - $startedAt).TotalSeconds
    Write-DispatcherSupervisorLog "Dispatcher process exited. exit_code=$exitCode runtime_seconds=$runtime"
    if ($runtime -ge 300) {
        $delay = $RestartDelaySeconds
    }
    else {
        $delay = [Math]::Min($delay * 2, $MaxRestartDelaySeconds)
    }
    Write-DispatcherSupervisorLog "Restarting dispatcher in ${delay}s."
    Start-Sleep -Seconds $delay
}
