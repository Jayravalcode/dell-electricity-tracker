# ⚡ Dell Laptop Electricity Tracker

A local Windows app that monitors a Dell laptop's battery and charging and works out how much
electricity it uses. It reports units (kWh) and cost in ₹ per day, week and month.

- Reads battery telemetry from Windows (WMI): charge %, charging state, voltage, and charge and
  discharge rates.
- Estimates wall-socket power and clearly labels every number as **measured**, **estimated**
  or **assumed**.
- Detects charging sessions and handles sleep, shutdown and restart without counting
  anything twice.
- Dark Streamlit dashboard with KPI cards, live monitor, daily tracker, analytics charts,
  charging history and settings.
- SQLite storage, Windows notifications, budget alerts, mock mode and a pytest suite.

## Quick start

```bat
git clone https://github.com/Jayravalcode/dell-electricity-tracker.git
cd dell-electricity-tracker\dell_electricity_tracker
run.bat
```

Requires Windows 10/11 and Python 3.10+. The first run installs the dependencies and opens the
dashboard at http://localhost:8501.

Set your own electricity tariff in **Settings**, or copy
`config/local_settings.example.py` to `config/local_settings.py` and fill it in (that file is
git-ignored).

📖 Full documentation: [dell_electricity_tracker/README.md](dell_electricity_tracker/README.md)
