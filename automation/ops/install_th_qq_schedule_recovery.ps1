[CmdletBinding()]
param([Parameter(Mandatory=$true)][ValidatePattern('^[0-9a-f]{40}$')][string]$Revision)
$ErrorActionPreference = 'Stop'
if ($env:COMPUTERNAME -ne 'NGKR-SAL-TH') { throw 'Unexpected device' }

$taskName = 'TH QQ Schedule Recovery'
$description = 'TH QQ schedule monitor for insk1285/Feishu'
$root = Join-Path $env:LOCALAPPDATA 'FeishuQQRecovery'
$release = Join-Path (Join-Path $root 'releases') $Revision
$state = Join-Path $root 'state'
$python = (Get-Command python.exe -CommandType Application | Select-Object -First 1).Source
$ghDir = Split-Path (Get-Command gh.exe -CommandType Application | Select-Object -First 1).Source
$user = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$existing = Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
if ($existing -and ($existing.Description -ne $description -or $existing.TaskPath -ne '\')) {
    throw 'Task name already in use'
}
New-Item -ItemType Directory -Force -Path $release,$state | Out-Null
foreach ($file in @('th_qq_schedule_recovery.py','css_writer_schedule_watchdog.py')) {
    $from = Join-Path $PSScriptRoot $file
    $to = Join-Path $release $file
    if (Test-Path -LiteralPath $to) {
        if ((Get-FileHash $from).Hash -ne (Get-FileHash $to).Hash) { throw 'Release file differs' }
    } else {
        Copy-Item -LiteralPath $from -Destination $to
    }
}
$script = Join-Path $release 'th_qq_schedule_recovery.py'
& $python $script --state-dir $state --gh-directory $ghDir
if ($LASTEXITCODE -ne 0) { throw 'TH live report-only check failed' }

$actionArgs = '"{0}" --apply --state-dir "{1}" --gh-directory "{2}"' -f $script,$state,$ghDir
$action = New-ScheduledTaskAction -Execute $python -Argument $actionArgs -WorkingDirectory $release
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(30) -RepetitionInterval (New-TimeSpan -Minutes 30)
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 20)
Register-ScheduledTask -TaskName $taskName -Description $description -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Force | Out-Null
$confirmed = Get-ScheduledTask -TaskName $taskName
if ($confirmed.Actions.Execute -ne $python -or $confirmed.Actions.Arguments -ne $actionArgs -or $confirmed.Triggers.Repetition.Interval -ne 'PT30M' -or $confirmed.Settings.MultipleInstances -ne 'IgnoreNew') {
    throw 'Scheduled task readback differs'
}
Start-ScheduledTask -TaskName $taskName
Write-Output ('REGISTERED ' + $taskName + ' revision=' + $Revision + ' interval=PT30M')
