@echo off
:: Remove a tarefa agendada e a pasta C:\MasterSeg\Agente.
net session >nul 2>&1
if %errorlevel% neq 0 (
    powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
    exit /b
)
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "Stop-ScheduledTask -TaskName 'MasterSeg Agente' -ErrorAction SilentlyContinue;" ^
  "Unregister-ScheduledTask -TaskName 'MasterSeg Agente' -Confirm:$false -ErrorAction SilentlyContinue;" ^
  "Get-NetFirewallRule -DisplayName 'MasterSeg Agente - receptor' -ErrorAction SilentlyContinue | Remove-NetFirewallRule;" ^
  "Get-CimInstance Win32_Process | Where-Object { $_.Name -in 'pythonw.exe','python.exe','masterseg-agente.exe' -and ($_.ExecutablePath -like 'C:\MasterSeg\Agente*' -or $_.CommandLine -like '*C:\MasterSeg\Agente*') } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue };" ^
  "Start-Sleep 2; Remove-Item 'C:\MasterSeg\Agente' -Recurse -Force -ErrorAction SilentlyContinue;" ^
  "Write-Host 'Agente removido.' -ForegroundColor Green"
pause
