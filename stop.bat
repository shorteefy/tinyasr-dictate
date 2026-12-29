@echo off
powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { ($_.Name -in 'python.exe','pythonw.exe' -and $_.CommandLine -like '*dictate.py*') -or ($_.Name -eq 'node.exe' -and $_.CommandLine -like '*engine.mjs*') } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue; Write-Host ('Stopped ' + $_.Name + ' PID ' + $_.ProcessId) }"
