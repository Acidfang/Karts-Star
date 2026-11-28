param([string]$TaskName = 'Indoor Raceway FareHarbor Bookings')

$ErrorActionPreference = 'Stop'
$worker = Join-Path $PSScriptRoot 'sync-fareharbor-browser.ps1'
$log = Join-Path $PSScriptRoot 'fareharbor-sync.log'
$python = (Get-Command python.exe -CommandType Application | Select-Object -First 1).Source
$shell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
$user = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$action = New-ScheduledTaskAction -Execute $shell -WorkingDirectory $PSScriptRoot -Argument (
    '-NoProfile -STA -WindowStyle Hidden -ExecutionPolicy Bypass -File "{0}" -Rolling -Python "{1}" -LogFile "{2}"' -f $worker, $python, $log)
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 30)
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 3) `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Force
