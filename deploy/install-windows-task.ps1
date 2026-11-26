# Регистрация задачи планировщика Windows для автозапуска Death-1C при старте системы
$Action = New-ScheduledTaskAction -Execute "python.exe" -Argument "C:\opt\death-1c\main.py --config C:\opt\death-1c\config.json" -WorkingDirectory "C:\opt\death-1c"
$Trigger = New-ScheduledTaskTrigger -AtStartup
$Principal = New-ScheduledTaskPrincipal -UserId "SYSTEM" -LogonType ServiceAccount -RunLevel Highest
$Settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Days 0) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)

Register-ScheduledTask -TaskName "Death-1C-SessionGuard" -Action $Action -Trigger $Trigger -Principal $Principal -Settings $Settings -Force
Start-ScheduledTask -TaskName "Death-1C-SessionGuard"
