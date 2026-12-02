@echo off
REM Dell Laptop Electricity Tracker - one-click start
REM   run.bat         real hardware
REM   run.bat mock    simulated laptop (separate mock database)
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo [setup] Creating virtual environment...
    python -m venv .venv || (echo Python 3.10+ is required: https://www.python.org/downloads/ & pause & exit /b 1)
    ".venv\Scripts\python.exe" -m pip install --upgrade pip
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt || (echo Dependency install failed & pause & exit /b 1)
)

if /i "%1"=="mock" (
    set ELT_MOCK=1
    start "" /b ".venv\Scripts\pythonw.exe" -m backend.collector --mock --speed 30
) else (
    REM collector exits by itself if one is already running
    start "" /b ".venv\Scripts\pythonw.exe" -m backend.collector
)

echo Dashboard: http://localhost:8501   (close this window to stop the dashboard;
echo the background collector keeps tracking - stop it with stop.bat)
start "" http://localhost:8501
".venv\Scripts\python.exe" -m streamlit run app.py
