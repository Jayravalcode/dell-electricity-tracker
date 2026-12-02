@echo off
REM Registers the background collector to start automatically when you log in to Windows,
REM so electricity is tracked even if you never open the dashboard.
REM   install_startup.bat           install
REM   install_startup.bat remove    uninstall
cd /d "%~dp0"
set "LNK=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\DellElectricityCollector.lnk"
if /i "%1"=="remove" (
    del "%LNK%" 2>nul && echo Removed startup entry. || echo No startup entry found.
    exit /b 0
)
if not exist ".venv\Scripts\pythonw.exe" (echo Run run.bat once first to set up the environment. & pause & exit /b 1)
powershell -NoProfile -Command "$s=(New-Object -ComObject WScript.Shell).CreateShortcut('%LNK%'); $s.TargetPath='%~dp0.venv\Scripts\pythonw.exe'; $s.Arguments='-m backend.collector'; $s.WorkingDirectory='%~dp0'; $s.Description='Dell Laptop Electricity Tracker collector'; $s.Save()"
echo Installed: the collector will start at every Windows login.
echo Shortcut: %LNK%
