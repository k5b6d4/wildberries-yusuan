param(
    [int]$RestartDelaySeconds = 10,
    [int]$MaxRestartDelaySeconds = 300,
    [int]$HeartbeatTimeoutSeconds = 2700,
    [string[]]$CampaignId = @(),
    [switch]$Apply,
    [switch]$SearchOnly,
    [switch]$RecommendationOnly,
    [switch]$ApplyBothBidScopes,
    [int]$IntervalSeconds = 0
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$Script = Join-Path $Root "wb_bid_monitor.py"
$Logs = Join-Path $Root "logs"
$SupervisorLog = Join-Path $Logs "bid_monitor_supervisor.log"
$Heartbeat = Join-Path $Logs "bid_monitor.heartbeat"

if ($SearchOnly -and $RecommendationOnly) {
    throw "Use only one of -SearchOnly or -RecommendationOnly."
}

if ($ApplyBothBidScopes -and ($SearchOnly -or $RecommendationOnly)) {
    throw "Use -ApplyBothBidScopes only when neither -SearchOnly nor -RecommendationOnly is set."
}

if ($Apply -and -not ($SearchOnly -or $RecommendationOnly -or $ApplyBothBidScopes)) {
    throw "-Apply requires -SearchOnly, -RecommendationOnly, or -ApplyBothBidScopes."
}

if ($Apply -and $CampaignId.Count -eq 0) {
    throw "-Apply requires at least one -CampaignId. Apply-all is intentionally blocked by the supervisor."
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
    Write-SupervisorLog "ERROR bid monitor script not found: $Script"
    exit 1
}

$baseArguments = @($Script)
if ($Apply) {
    $baseArguments += "--apply"
}
foreach ($id in $CampaignId) {
    if (![string]::IsNullOrWhiteSpace($id)) {
        $baseArguments += @("--campaign-id", $id)
    }
}
if ($SearchOnly) {
    $baseArguments += "--search-only"
}
if ($RecommendationOnly) {
    $baseArguments += "--recommendation-only"
}
if ($ApplyBothBidScopes) {
    $baseArguments += "--apply-both-bid-scopes"
}
if ($IntervalSeconds -gt 0) {
    $baseArguments += @("--interval-seconds", [string]$IntervalSeconds)
}

$delay = $RestartDelaySeconds
Write-SupervisorLog "Bid supervisor started. root=$Root restart_delay=${RestartDelaySeconds}s heartbeat_timeout=${HeartbeatTimeoutSeconds}s args=$($baseArguments -join ' ')"

while ($true) {
    $startedAt = Get-Date
    Write-SupervisorLog "Starting bid monitor process."

    $process = $null
    try {
        $process = Start-Process -FilePath "python" -ArgumentList $baseArguments -WorkingDirectory $Root -PassThru -WindowStyle Hidden
        while (-not $process.HasExited) {
            Start-Sleep -Seconds 10
            $process.Refresh()
            $runtimeNow = [int]((Get-Date) - $startedAt).TotalSeconds

            if (Test-Path -LiteralPath $Heartbeat) {
                $heartbeatAge = [int]((Get-Date) - (Get-Item -LiteralPath $Heartbeat).LastWriteTime).TotalSeconds
                if ($heartbeatAge -gt $HeartbeatTimeoutSeconds) {
                    Write-SupervisorLog "Bid heartbeat stale. killing process id=$($process.Id) heartbeat_age_seconds=$heartbeatAge"
                    Stop-Process -Id $process.Id -Force
                    break
                }
            }
            elseif ($runtimeNow -gt $HeartbeatTimeoutSeconds) {
                Write-SupervisorLog "Bid heartbeat missing. killing process id=$($process.Id) runtime_seconds=$runtimeNow"
                Stop-Process -Id $process.Id -Force
                break
            }
        }

        $process.WaitForExit()
        $exitCode = $process.ExitCode
    }
    catch {
        $exitCode = 1
        Write-SupervisorLog "Bid monitor process failed to launch: $($_.Exception.Message)"
    }

    $runtime = [int]((Get-Date) - $startedAt).TotalSeconds
    Write-SupervisorLog "Bid monitor process exited. exit_code=$exitCode runtime_seconds=$runtime"

    if ($runtime -ge 300) {
        $delay = $RestartDelaySeconds
    }
    else {
        $delay = [Math]::Min($delay * 2, $MaxRestartDelaySeconds)
    }

    Write-SupervisorLog "Restarting bid monitor in ${delay}s."
    Start-Sleep -Seconds $delay
}
