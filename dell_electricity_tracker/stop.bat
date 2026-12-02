@echo off
REM Stops the background collector(s) for this project.
cd /d "%~dp0"
powershell -NoProfile -Command "Get-CimInstance Win32_Process -Filter \"Name='pythonw.exe' or Name='python.exe'\" | Where-Object { $_.CommandLine -like '*backend.collector*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force; Write-Host ('Stopped collector PID ' + $_.ProcessId) }"
