# Fault injection for the keepalive task (kuroko-dbr-serve-keepalive, decision D-22).
# It really stops / kills the local dbr daemon, so other sessions' `ask` calls fail for a few minutes.
#
#   pwsh -NoProfile -ExecutionPolicy Bypass -File scripts\tests\fault-inject-keepalive.ps1 -Mode up
#   pwsh -NoProfile -ExecutionPolicy Bypass -File scripts\tests\fault-inject-keepalive.ps1 -Mode stop
#   pwsh -NoProfile -ExecutionPolicy Bypass -File scripts\tests\fault-inject-keepalive.ps1 -Mode kill
#
#   up   : daemon is up            -> task must leave it alone (same pid), result 0          (R5)
#   stop : `dbr serve --stop`      -> task must bring a NEW daemon up within the limit, 0    (R3)
#   kill : Stop-Process -Force     -> same as stop                                           (R4)
#
# "Up" is defined by /health answering with a pid (a signal the daemon itself produces), not by a
# process existing. Exit code: 0 = every check passed, 1 = at least one failed. ASCII only.
param(
  [Parameter(Mandatory = $true)][ValidateSet('up', 'stop', 'kill')][string]$Mode,
  [int]$Port = 47821,
  [int]$LimitSeconds = 300   # same as the client's START_TIMEOUT
)

$ErrorActionPreference = 'Stop'
$taskName = 'kuroko-dbr-serve-keepalive'
$repo     = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$python   = Join-Path $repo '.venv\Scripts\python.exe'
$taskLog  = Join-Path $env:USERPROFILE ".claude\logs\hidden\$taskName.log"   # written by run-hidden.vbs
$failures = @()

# Ask the daemon who it is. Returns the pid, or 0 when nothing answers within 3 seconds.
function Get-DaemonPid {
  try {
    $h = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/health" -TimeoutSec 3
    if ($h.status -eq 'ok') { return [int]$h.pid }
  } catch { }
  return 0
}

function Wait-TaskNotRunning([int]$seconds) {
  $deadline = (Get-Date).AddSeconds($seconds)
  while ((Get-Date) -lt $deadline) {
    if ("$((Get-ScheduledTask -TaskName $taskName).State)" -ne 'Running') { return $true }
    Start-Sleep -Milliseconds 500
  }
  return $false
}

function Stamp { return (Get-Date -Format 'HH:mm:ss') }

if (-not (Wait-TaskNotRunning 660)) { Write-Host 'FAIL: the task was still running after 11 minutes'; exit 1 }
# Remember the last run so that the verdict below is tied to a run that happens AFTER the injection
# (a LastTaskResult of 0 left over from an earlier run must not count as a pass).
$runBefore = (Get-ScheduledTaskInfo -TaskName $taskName).LastRunTime
$before = Get-DaemonPid
Write-Host "[$(Stamp)] mode=$Mode before pid=$before"
if ($before -eq 0) { Write-Host 'FAIL: precondition - the daemon must be up before injecting'; exit 1 }

if ($Mode -eq 'stop') {
  & $python -m dbr.cli serve --stop --port $Port | Out-Host
} elseif ($Mode -eq 'kill') {
  Stop-Process -Id $before -Force
}
if ($Mode -ne 'up') {
  $gone = $false
  foreach ($n in 1..40) { if ((Get-DaemonPid) -eq 0) { $gone = $true; break }; Start-Sleep -Milliseconds 500 }
  if (-not $gone) { Write-Host 'FAIL: the daemon still answers after the injection'; exit 1 }
  Write-Host "[$(Stamp)] daemon is down"
}

# The 10-minute trigger may have fired by itself in the meantime; then just observe that run.
$t0 = Get-Date
if ("$((Get-ScheduledTask -TaskName $taskName).State)" -ne 'Running') { Start-ScheduledTask -TaskName $taskName }
Write-Host "[$(Stamp)] task started"

$after = 0
$healthyAfter = -1.0   # raw seconds as a double; never round before comparing with the limit
$ran = $false
$deadline = $t0.AddSeconds($LimitSeconds + 60)
while ((Get-Date) -lt $deadline) {
  Start-Sleep -Seconds 1
  $after = Get-DaemonPid
  if ($after -ne 0 -and $healthyAfter -lt 0) { $healthyAfter = ((Get-Date) - $t0).TotalSeconds }
  if (-not $ran) { $ran = (Get-ScheduledTaskInfo -TaskName $taskName).LastRunTime -gt $runBefore }
  $running = "$((Get-ScheduledTask -TaskName $taskName).State)" -eq 'Running'
  if ($ran -and $after -ne 0 -and -not $running) { break }
}
$finished = Wait-TaskNotRunning 60
$info = Get-ScheduledTaskInfo -TaskName $taskName
$taskSeconds = [math]::Round(((Get-Date) - $t0).TotalSeconds, 1)
Write-Host "[$(Stamp)] after pid=$after healthy_after=$($healthyAfter.ToString('F1'))s task_done_after=${taskSeconds}s LastTaskResult=$($info.LastTaskResult) LastRunTime=$($info.LastRunTime.ToString('HH:mm:ss'))"

if (-not $ran) { $failures += "the task did not run after the injection (LastRunTime is still $runBefore)" }
# LastRunTime alone is weak evidence: it did not match the run that did the work in two observed runs
# (69 s and 9 s later than the run-hidden line; cause not investigated). Read the task's own log:
# run-hidden.vbs writes one line per real run, and `ensure` writes its "started the daemon" line only
# when the child it spawned is still alive after /health answered.
$startedWord = -join [char[]](0x8d77, 0x3053, 0x3057, 0x307e, 0x3057, 0x305f)   # the tail of ensure's "started the daemon" line, built from code points (this file is ASCII only)
$logLines = @(Get-Content -LiteralPath $taskLog -Encoding UTF8 -Tail 40 -ErrorAction SilentlyContinue)
$runIndex = -1
for ($i = 0; $i -lt $logLines.Count; $i++) {
  if ($logLines[$i] -match '^\[(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})\] run-hidden:' -and [datetime]$Matches[1] -ge $t0.AddSeconds(-1)) { $runIndex = $i }
}
if ($runIndex -lt 0) { $failures += "the task log has no run-hidden line at or after $($t0.ToString('HH:mm:ss')): $taskLog" }
else {
  $output = @($logLines | Select-Object -Skip ($runIndex + 1) | Where-Object { $_ -and $_ -notmatch '^\[\d{4}-' })
  $saidStarted = @($output | Where-Object { $_.Contains($startedWord) }).Count -gt 0
  Write-Host "[$(Stamp)] task log: run at $($logLines[$runIndex].Substring(1, 19)) / ensure said started=$saidStarted"
  if ($Mode -eq 'up' -and $output.Count -gt 0) { $failures += "ensure wrote output although the daemon was up: $($output -join ' | ')" }
  if ($Mode -ne 'up' -and -not $saidStarted) { $failures += 'ensure did not report that it started the daemon (another caller may have started it before the task looked)' }
}
if (-not $finished) { $failures += 'the task is still Running: LastTaskResult does not belong to a finished run' }
if ($info.LastTaskResult -ne 0) { $failures += "LastTaskResult is $($info.LastTaskResult), expected 0" }
if ($after -eq 0) { $failures += 'the daemon does not answer /health' }
if ($Mode -eq 'up') {
  if ($after -ne $before) { $failures += "pid changed ($before -> $after): the task restarted a healthy daemon" }
} else {
  if ($after -eq $before) { $failures += 'pid did not change: this is not a new daemon' }
  if ($healthyAfter -lt 0 -or $healthyAfter -gt $LimitSeconds) { $failures += "healthy after $($healthyAfter.ToString('F2'))s, limit is ${LimitSeconds}s" }
}
if ($after -ne 0) {
  # The daemon must outlive the task that started it, and must not inherit a below-normal priority.
  # "Outlive" is asked of /health again (a process can exist and no longer serve).
  Start-Sleep -Seconds 5
  $still = Get-DaemonPid
  $p = Get-Process -Id $after -ErrorAction SilentlyContinue
  if ($still -ne $after) { $failures += "5 s after the task finished /health answers pid=$still, expected $after" }
  if (-not $p) { $failures += 'the daemon process is gone after the task finished' }
  else {
    # A daemon that another caller started before the task ran would be older than this run.
    if ($Mode -ne 'up' -and $p.StartTime -lt $t0.AddSeconds(-1)) { $failures += "the daemon started at $($p.StartTime.ToString('HH:mm:ss')), before the task was started at $($t0.ToString('HH:mm:ss'))" }
    Write-Host "[$(Stamp)] daemon pid=$after priority=$($p.PriorityClass)"
    if ($Mode -ne 'up' -and "$($p.PriorityClass)" -ne 'Normal') { $failures += "daemon priority is $($p.PriorityClass), expected Normal" }
  }
}

if ($failures.Count -gt 0) {
  Write-Host "FAIL ($Mode)"
  $failures | ForEach-Object { Write-Host "  - $_" }
  exit 1
}
Write-Host "PASS ($Mode)"
exit 0
