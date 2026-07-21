param(
    [int]$RestartDelaySeconds = 10,
    [int]$MaxRestartDelaySeconds = 300,
    [int]$HeartbeatTimeoutSeconds = 1200,
    [switch]$UseDispatcher,
    [string]$DispatcherAddress = "127.0.0.1:8879"
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$Script = Join-Path $Root "wb_ad_budget_monitor.py"
$Logs = Join-Path $Root "logs"
$SupervisorLog = Join-Path $Logs "monitor_supervisor.log"
$Heartbeat = Join-Path $Logs "monitor.heartbeat"

if ($UseDispatcher) {
    $env:WB_API_DISPATCHER_READS = "1"
    $env:WB_API_DISPATCHER_WRITES = "1"
    $env:WB_API_DISPATCHER_ADDRESS = $DispatcherAddress
}
else {
    Remove-Item Env:WB_API_DISPATCHER_READS -ErrorAction SilentlyContinue
    Remove-Item Env:WB_API_DISPATCHER_WRITES -ErrorAction SilentlyContinue
    Remove-Item Env:WB_API_DISPATCHER_ADDRESS -ErrorAction SilentlyContinue
}

if (!(Test-Path -LiteralPath $Logs)) {
    New-Item -ItemType Directory -Path $Logs | Out-Null
}

function Write-SupervisorLog {
    param([string]$Message)
    $stamp = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
    "$stamp $Message" | Tee-Object -FilePath $SupervisorLog -Append
}

if (!(Test-Path -LiteralPath $Script)) {
    Write-SupervisorLog "ERROR monitor script not found: $Script"
    exit 1
}

$delay = $RestartDelaySeconds
Write-SupervisorLog "Supervisor started. root=$Root restart_delay=${RestartDelaySeconds}s heartbeat_timeout=${HeartbeatTimeoutSeconds}s dispatcher=$UseDispatcher"

while ($true) {
    $startedAt = Get-Date
    Write-SupervisorLog "Starting monitor process."

    $process = $null
    try {
        $process = Start-Process -FilePath "python" -ArgumentList @($Script) -WorkingDirectory $Root -PassThru -WindowStyle Hidden
        while (-not $process.HasExited) {
            Start-Sleep -Seconds 10
            $process.Refresh()
            $runtimeNow = [int]((Get-Date) - $startedAt).TotalSeconds

            if (Test-Path -LiteralPath $Heartbeat) {
                $heartbeatAge = [int]((Get-Date) - (Get-Item -LiteralPath $Heartbeat).LastWriteTime).TotalSeconds
                if ($heartbeatAge -gt $HeartbeatTimeoutSeconds) {
                    Write-SupervisorLog "Heartbeat stale. killing process id=$($process.Id) heartbeat_age_seconds=$heartbeatAge"
                    Stop-Process -Id $process.Id -Force
                    break
                }
            }
            elseif ($runtimeNow -gt $HeartbeatTimeoutSeconds) {
                Write-SupervisorLog "Heartbeat missing. killing process id=$($process.Id) runtime_seconds=$runtimeNow"
                Stop-Process -Id $process.Id -Force
                break
            }
        }

        $process.WaitForExit()
        $exitCode = $process.ExitCode
    }
    catch {
        $exitCode = 1
        Write-SupervisorLog "Monitor process failed to launch: $($_.Exception.Message)"
    }

    $runtime = [int]((Get-Date) - $startedAt).TotalSeconds
    Write-SupervisorLog "Monitor process exited. exit_code=$exitCode runtime_seconds=$runtime"

    if ($runtime -ge 300) {
        $delay = $RestartDelaySeconds
    }
    else {
        $delay = [Math]::Min($delay * 2, $MaxRestartDelaySeconds)
    }

    Write-SupervisorLog "Restarting monitor in ${delay}s."
    Start-Sleep -Seconds $delay
}
