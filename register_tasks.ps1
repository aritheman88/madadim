# Registers the madadim.net scheduled refreshes in Windows Task Scheduler
# (folder \madadim\) for the current user. Safe to re-run: existing tasks
# with the same names are replaced.
#
#   powershell -ExecutionPolicy Bypass -File register_tasks.ps1 -PythonExe C:\path\to\python.exe
#
# Tasks:
#   \madadim\madadim data refresh   monthly, 5th at 06:00  run_refresh_all.ps1   (all fetchers + lobbyists export)
#   \madadim\madadim trade refresh  weekly, Sunday 07:00   run_trade_refresh.ps1 (needs the Lobby99-trade checkout)
#   \madadim\madadim maya refresh   weekly, Sunday 09:00   pipelines\maya\run_weekly.ps1
#
# Settings: runs on battery, doesn't stop when unplugged, catches up a missed
# run, 2-hour limit, runs only while the user is logged on.
# Only ONE machine should run these: each run commits and pushes to main.

param(
    [Parameter(Mandatory = $true)][string]$PythonExe
)

$ErrorActionPreference = 'Stop'
if (-not (Test-Path $PythonExe)) { throw "Python not found: $PythonExe" }
$repo = $PSScriptRoot
$user = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name

function Esc($s) { [System.Security.SecurityElement]::Escape($s) }

function Register-MadadimTask($name, $script, $triggerXml) {
    $cmdArgs = "-NoProfile -ExecutionPolicy Bypass -File `"$(Join-Path $repo $script)`" -PythonExe `"$PythonExe`""
    $xml = @"
<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>madadim.net: $(Esc $script)</Description></RegistrationInfo>
  <Triggers>$triggerXml</Triggers>
  <Principals><Principal id="Author"><UserId>$(Esc $user)</UserId><LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal></Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <ExecutionTimeLimit>PT2H</ExecutionTimeLimit>
    <Enabled>true</Enabled>
  </Settings>
  <Actions Context="Author">
    <Exec><Command>powershell.exe</Command><Arguments>$(Esc $cmdArgs)</Arguments><WorkingDirectory>$(Esc $repo)</WorkingDirectory></Exec>
  </Actions>
</Task>
"@
    Register-ScheduledTask -TaskPath '\madadim\' -TaskName $name -Xml $xml -Force | Out-Null
    Write-Host "registered \madadim\$name -> $script"
}

$start = (Get-Date).Date.ToString('yyyy-MM-dd')

Register-MadadimTask 'madadim data refresh' 'run_refresh_all.ps1' @"
<CalendarTrigger><StartBoundary>${start}T06:00:00</StartBoundary><Enabled>true</Enabled>
  <ScheduleByMonth><DaysOfMonth><Day>5</Day></DaysOfMonth>
    <Months><January/><February/><March/><April/><May/><June/><July/><August/><September/><October/><November/><December/></Months>
  </ScheduleByMonth></CalendarTrigger>
"@

Register-MadadimTask 'madadim trade refresh' 'run_trade_refresh.ps1' @"
<CalendarTrigger><StartBoundary>${start}T07:00:00</StartBoundary><Enabled>true</Enabled>
  <ScheduleByWeek><DaysOfWeek><Sunday/></DaysOfWeek><WeeksInterval>1</WeeksInterval></ScheduleByWeek></CalendarTrigger>
"@

Register-MadadimTask 'madadim maya refresh' 'pipelines\maya\run_weekly.ps1' @"
<CalendarTrigger><StartBoundary>${start}T09:00:00</StartBoundary><Enabled>true</Enabled>
  <ScheduleByWeek><DaysOfWeek><Sunday/></DaysOfWeek><WeeksInterval>1</WeeksInterval></ScheduleByWeek></CalendarTrigger>
"@

Get-ScheduledTask -TaskPath '\madadim\' | Where-Object TaskName -in 'madadim data refresh', 'madadim trade refresh', 'madadim maya refresh' |
    ForEach-Object { "{0,-24} next run: {1}" -f $_.TaskName, (Get-ScheduledTaskInfo $_).NextRunTime }
