# Register the Windows task that keeps the dbr daemon (`dbr serve`) alive (decision D-22).
#
#   Register / update : pwsh -NoProfile -ExecutionPolicy Bypass -File scripts\register-serve-task.ps1
#   Verify only       : pwsh -NoProfile -ExecutionPolicy Bypass -File scripts\register-serve-task.ps1 -VerifyOnly
#   Remove            : Unregister-ScheduledTask -TaskName 'kuroko-dbr-serve-keepalive' -Confirm:$false
#
# What the task does: at logon and every 10 minutes it runs `python -m dbr.cli ensure --quiet`.
# `ensure` exits 0 at once when the daemon answers /health; otherwise it starts the daemon
# detached (output goes to ~/.dbr/serve.log) and waits until it answers.
#
# Why these choices (see .steering/20261210-serve-keepalive/brief.md):
# - Not `dbr serve` directly: it exits 1 when a daemon is already up, and a daemon started by the
#   task would write to the task log instead of serve.log.
# - Logon + every 10 minutes: the daemon has vanished without a stop line before (cause unknown),
#   so a logon-only trigger would not bring it back.
# - The venv python directly, not `uv run`: same resolution the daemon itself uses
#   (sys.executable), independent of PATH and of dependency syncing.
# - wscript + run-hidden.vbs: python.exe started directly by Task Scheduler opens a console
#   window on every run (K instruction 2026-10-12).
# - This file is ASCII only on purpose: powershell.exe 5.1 misreads UTF-8 without BOM.
# - Do not "dry-run" this script by stubbing Register-ScheduledTask: the module is CDXML and the
#   real cmdlet runs anyway (incident 2026-12-08). Use -VerifyOnly to look without changing.
param([switch]$VerifyOnly)

$ErrorActionPreference = 'Stop'
$taskName = 'kuroko-dbr-serve-keepalive'
$repo     = Split-Path -Parent $PSScriptRoot
$python   = Join-Path $repo '.venv\Scripts\python.exe'
$vbs      = Join-Path $env:USERPROFILE '.claude\scripts\run-hidden.vbs'
$wscript  = Join-Path $env:SystemRoot 'System32\wscript.exe'
$interval = 10   # minutes. Longest time the daemon stays down after it vanishes.
$limit    = 10   # minutes. Must be longer than the client's START_TIMEOUT (300 s).

# Read the registered task back and list everything that differs from what this script sets.
# Purpose: Register-ScheduledTask succeeding is not proof (a task once stayed unregistered for a
# month behind a "done" message). An empty list is the only thing that counts as success.
function Get-KeepaliveTaskProblems {
  $problems = @()
  # A failed query is not "not registered": a sandboxed or restricted caller gets access denied
  # for a task that exists (seen in the 2026-12-10 acceptance run). Report which one it was.
  try { $t = Get-ScheduledTask -TaskName $taskName -ErrorAction Stop }
  catch {
    if ("$($_.CategoryInfo.Category)" -eq 'ObjectNotFound') { return @("task '$taskName' is not registered") }
    return @("could not read task '$taskName': $($_.Exception.Message)")
  }
  $actions = @($t.Actions)
  if ($actions.Count -ne 1) { $problems += "expected 1 action, found $($actions.Count)" }
  else {
    $a = $actions[0]
    if ((Split-Path -Leaf $a.Execute) -ne 'wscript.exe') { $problems += "Execute is '$($a.Execute)', not wscript.exe (a console window would open)" }
    # The whole command tail, in order: without "-m" python would try to open a file named dbr.cli.
    $tail = "`"$python`" `"-m`" `"dbr.cli`" `"ensure`" `"--quiet`""
    if (-not $a.Arguments.Contains('run-hidden.vbs')) { $problems += 'Arguments lack run-hidden.vbs' }
    if (-not $a.Arguments.EndsWith($tail)) { $problems += "Arguments do not end with: $tail" }
    if ($a.WorkingDirectory -ne $repo) { $problems += "WorkingDirectory is '$($a.WorkingDirectory)', expected '$repo'" }
  }
  $triggers = @($t.Triggers)
  if ($triggers.Count -ne 2) { $problems += "expected 2 triggers, found $($triggers.Count)" }
  # A disabled trigger still reads back with its interval, so count enabled ones only.
  $live   = @($triggers | Where-Object { $_.Enabled })
  $logon  = @($live | Where-Object { $_.CimClass.CimClassName -eq 'MSFT_TaskLogonTrigger' })
  # The repeating trigger must be a separate one: a logon trigger that also repeats would satisfy both
  # counts with a single enabled trigger (R6 asks for two independent ones).
  $repeat = @($live | Where-Object { $_.CimClass.CimClassName -ne 'MSFT_TaskLogonTrigger' -and $_.Repetition -and $_.Repetition.Interval -eq "PT${interval}M" })
  if ($logon.Count -ne 1)  { $problems += "expected 1 enabled logon trigger, found $($logon.Count)" }
  if ($repeat.Count -ne 1) { $problems += "expected 1 enabled trigger repeating every $interval minutes, found $($repeat.Count)" }
  if ("$($t.Settings.MultipleInstances)" -ne 'IgnoreNew') { $problems += "MultipleInstances is '$($t.Settings.MultipleInstances)', expected IgnoreNew" }
  if ($t.Settings.Priority -lt 4 -or $t.Settings.Priority -gt 6) { $problems += "Priority is $($t.Settings.Priority), expected 4-6 (Normal); 7+ starves the daemon under load" }
  if ($t.Settings.DisallowStartIfOnBatteries) { $problems += 'DisallowStartIfOnBatteries is true (the task would never run on battery)' }
  # Unplugging the laptop must not kill a start that is in progress (it takes 2-4 minutes).
  if ($t.Settings.StopIfGoingOnBatteries) { $problems += 'StopIfGoingOnBatteries is true (unplugging would kill a start in progress)' }
  # The limit must outlast the client wait (300 s); a shorter one kills `ensure` mid-start.
  if ("$($t.Settings.ExecutionTimeLimit)" -ne "PT${limit}M") { $problems += "ExecutionTimeLimit is '$($t.Settings.ExecutionTimeLimit)', expected PT${limit}M" }
  if ("$($t.State)" -eq 'Disabled') { $problems += 'task is Disabled' }
  return $problems
}

if (-not $VerifyOnly) {
  if (-not (Test-Path $python)) { throw "venv python not found: $python (run 'uv sync' in $repo first)" }
  if (-not (Test-Path $vbs))    { throw "run-hidden.vbs not found: $vbs" }

  $action = New-ScheduledTaskAction -Execute $wscript `
    -Argument "//B //Nologo `"$vbs`" $taskName `"$python`" `"-m`" `"dbr.cli`" `"ensure`" `"--quiet`"" `
    -WorkingDirectory $repo

  # One trigger per line, no trailing commas (a comma turns -At into an array and registration fails).
  $triggers = @(
    New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
    New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(2) `
      -RepetitionInterval (New-TimeSpan -Minutes $interval) `
      -RepetitionDuration (New-TimeSpan -Days 3650)
  )

  # AllowStartIfOnBatteries: the default keeps a task Queued forever on battery (laptop).
  # Priority 4 (= Normal): the Task Scheduler default is 7 (Below Normal), and the daemon that
  # `ensure` starts INHERITS the task's priority class. Measured 2026-12-10 with CPU at 100%
  # (16 Claude sessions): at priority 7 the chain wscript -> cmd -> python took 4 minutes just
  # to create its processes, while the same `ensure` run by hand finished in 6 seconds.
  $settings = New-ScheduledTaskSettingsSet `
    -Priority 4 `
    -MultipleInstances IgnoreNew `
    -StartWhenAvailable `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Minutes $limit)

  # Interactive + Limited: the daemon must live in the user's session (HF cache, ~/.dbr, docker CLI).
  $principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited

  Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $triggers `
    -Settings $settings -Principal $principal -Force -ErrorAction Stop | Out-Null
}

$problems = @(Get-KeepaliveTaskProblems)
if ($problems.Count -gt 0) {
  Write-Host "NG: $taskName"
  $problems | ForEach-Object { Write-Host "  - $_" }
  exit 1
}
$t = Get-ScheduledTask -TaskName $taskName
Write-Host "OK: $taskName / State=$($t.State) / triggers=$(@($t.Triggers).Count) / every $interval min + at logon"
Write-Host "Try it : Start-ScheduledTask -TaskName '$taskName'  -> then: Get-ScheduledTaskInfo -TaskName '$taskName'"
Write-Host "Log    : $env:USERPROFILE\.claude\logs\hidden\$taskName.log  (daemon log: $env:USERPROFILE\.dbr\serve.log)"
exit 0
