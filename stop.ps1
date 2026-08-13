$projectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$statePath = Join-Path $projectRoot "data\running.json"
if (-not (Test-Path -LiteralPath $statePath)) {
    Write-Host "Scholar Harbor is not running."
    exit 0
}
try {
    $state = Get-Content -Raw -LiteralPath $statePath | ConvertFrom-Json
} catch {
    Remove-Item -LiteralPath $statePath -Force
    Write-Warning "Removed an invalid Scholar Harbor state file; no process was stopped."
    exit 0
}

function Stop-ProcessTree([int]$TargetId) {
    $children = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
        Where-Object { $_.ParentProcessId -eq $TargetId }
    foreach ($child in $children) {
        Stop-ProcessTree -TargetId $child.ProcessId
    }
    Stop-Process -Id $TargetId -ErrorAction SilentlyContinue
}

function Stop-RecordedProcess($Record, [string]$Label) {
    if (-not $Record) { return }
    # Backward compatibility for state files created by Scholar Harbor 0.1.
    $targetId = if ($Record -is [int] -or $Record -is [long]) { [int]$Record } else { [int]$Record.id }
    if (-not $targetId) { return }
    $process = Get-Process -Id $targetId -ErrorAction SilentlyContinue
    if (-not $process) { return }
    if ($Record.started) {
        $recordedStart = [datetime]::Parse([string]$Record.started).ToUniversalTime()
        $actualStart = $process.StartTime.ToUniversalTime()
        if ([math]::Abs(($actualStart - $recordedStart).TotalSeconds) -gt 2) {
            Write-Warning "Skipped PID $targetId because it no longer belongs to the recorded $Label process."
            return
        }
    }
    Stop-ProcessTree -TargetId $targetId
}

Stop-RecordedProcess -Record $state.api -Label "API"
Stop-RecordedProcess -Record $state.web -Label "web"
Remove-Item -LiteralPath $statePath -Force
Write-Host "Scholar Harbor stopped."
