# Install the current user's background health/geolocation selector, without elevation.
$ErrorActionPreference = 'Stop'
$selector = Join-Path $PSScriptRoot 'clash_auto_select.py'
$pythonExe = (& python -c 'import sys; print(sys.executable)').Trim()
$pythonwExe = Join-Path (Split-Path -Parent $pythonExe) 'pythonw.exe'
if (-not (Test-Path -LiteralPath $pythonwExe)) { throw 'pythonw.exe unavailable.' }
$action = New-ScheduledTaskAction -Execute $pythonwExe -Argument ('"{0}" --watch' -f $selector)
$trigger = New-ScheduledTaskTrigger -AtLogOn -User ([System.Security.Principal.WindowsIdentity]::GetCurrent().Name)
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) `
    -MultipleInstances IgnoreNew -StartWhenAvailable
$principal = New-ScheduledTaskPrincipal -UserId ([System.Security.Principal.WindowsIdentity]::GetCurrent().Name) `
    -LogonType Interactive -RunLevel Limited
$task = New-ScheduledTask -Action $action -Trigger $trigger -Settings $settings -Principal $principal
Register-ScheduledTask -TaskName 'Dotfiles Clash Auto Select' -InputObject $task -Force | Out-Null
Start-ScheduledTask -TaskName 'Dotfiles Clash Auto Select'
Write-Output 'Installed and started Dotfiles Clash Auto Select (current user, at logon).'
