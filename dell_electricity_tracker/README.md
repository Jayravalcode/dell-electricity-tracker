# ⚡ Dell Laptop Electricity Tracker

Tracks how much electricity your Dell laptop uses, how many units (kWh) it takes from the
wall, and what that costs in ₹ per day, week and month at your electricity tariff.
Everything runs locally. Data is stored in SQLite.

---

## 1. Quick start

1. Install **Python 3.10+** from python.org and tick "Add python.exe to PATH".
2. Double-click **`run.bat`**.
   * The first run creates `.venv` and installs the dependencies (about 2 minutes).
   * It starts the **background collector** and opens the dashboard at <http://localhost:8501>.
3. Optional: double-click **`install_startup.bat`** so the collector starts at every Windows
   login. Tracking then continues even when the dashboard is closed.

| Script | What it does |
|---|---|
| `run.bat` | Starts the collector (if not already running) and the dashboard |
| `run.bat mock` | Simulated laptop with a separate mock database, for testing |
| `stop.bat` | Stops the background collector |
| `install_startup.bat` / `install_startup.bat remove` | Adds or removes auto-start at login |

Closing the dashboard window does **not** stop tracking. Only `stop.bat` does.

---

## 2. What a Dell laptop reports on Windows

Tested on a Dell Inspiron running Windows 11. Check your own laptop with
`.venv\Scripts\python.exe -m backend.battery_monitor`.

| Telemetry | Source | Available | Label in app |
|---|---|---|---|
| Battery % | `Win32_Battery`, `GetSystemPowerStatus` | ✅ | MEASURED |
| Charger connected / charging | `root\wmi BatteryStatus` | ✅ | MEASURED |
| Battery voltage | `BatteryStatus.Voltage` (mV) | ✅ | MEASURED |
| Charge rate (power **into battery**) | `BatteryStatus.ChargeRate` (mW) | ✅ | MEASURED |
| Discharge rate (laptop draw on battery) | `BatteryStatus.DischargeRate` (mW) | ✅ | MEASURED |
| Remaining / full-charge capacity | `BatteryStatus`, `BatteryFullChargedCapacity` (mWh) | ✅ | MEASURED |
| Design capacity | `powercfg /batteryreport` | ✅ (enter it in Settings) | — |
| `BatteryStaticData` | WMI | ❌ generic failure | — |
| **Power drawn from the wall socket** | — | ❌ **not exposed by Windows/Dell** | ESTIMATED |

> ℹ️ **Battery health:** the Live monitor compares the full-charge capacity with the design
> capacity. On a heavily worn battery very little energy goes into the battery, and nearly all
> wall power runs the laptop directly. The estimate handles this automatically.

---

## 3. How electricity is calculated

```
Energy (kWh)      = Power (W) × Time (h) / 1000
Electricity cost  = Energy (kWh) × tariff (₹ / kWh, set in Settings)
```

### Wall power (what the meter bills)

Windows does not report wall power, so it is built from the parts that *are* measured:

```
wall_W = ( system_W + battery_in_W ) / adapter_efficiency
```

| Part | How it is obtained | Label |
|---|---|---|
| `battery_in_W` | Battery gauge charge rate | **measured** |
| `system_W` | `idle_W + (max_W − idle_W) × CPU%`, auto-calibrated from discharge rates measured on battery | **modelled** (calibrated or default) |
| `adapter_efficiency` | 0.87 (editable) | **assumed** |

* **Battery charge rate is never treated as wall power.** It is only the part that goes into the battery.
* **On battery, the wall draw is 0 W.** That energy was bought when the battery charged, so it is
  shown as *Battery operating energy (DC, measured)* and is **never costed again**. This is how
  double counting is avoided.
* **Calibration:** while you run on battery, the discharge rate *is* the laptop's real DC draw.
  Every 10 minutes the collector fits `idle_W` and `max_W` against CPU load from those readings
  (it needs at least 30 samples). That makes the plugged-in estimate track your actual laptop.
* **Sleep / shutdown:** nothing is measured while the laptop is off or asleep. If the battery %
  rose during that time, the energy needed for that charge is added as a **gap estimate**.
* **Smart plug (optional):** a Wi-Fi energy plug (Shelly, Tasmota, or any HTTP JSON endpoint) gives
  a true **measured** wall reading that replaces the estimate. See Settings → Smart plug, and
  `backend/smart_plug.py` for adding other plug types.

Data-quality badges shown in the UI: `MEASURED`, `ESTIMATED`, `GAP ESTIMATE`, `ASSUMED`, `NO GRID DRAW`.

### Tariff

The default is a generic ₹8.00/kWh. Set your own in **Settings**. A good value is your
average cost per unit: total bill amount ÷ total units over a few recent bills. That is an
average household cost, not the marginal slab rate.

To keep your bills and tariff private, copy `config/local_settings.example.py` to
`config/local_settings.py` and fill it in. That file is git-ignored. The Settings page then
shows your bill table. Each ledger row stores the tariff it was priced at, so a
change only affects new data, unless you click **Recalculate history**.

### Worked examples (₹8.00 / kWh)

| Load | Energy | Cost |
|---|---|---|
| 45 W × 1 h | 0.045 kWh | ₹0.36 |
| 45 W × 8 h | 0.36 kWh | ₹2.88 |
| 45 W × 8 h × 30 days | 10.8 kWh | ₹86.40 |

---

## 4. Charging sessions

A session runs **from charger connected to charger disconnected**. It includes time at 100%,
because the laptop still draws wall power then. Each session records the start and end time,
start and end %, duration, time actually charging, when it reached full, estimated kWh, ₹, the
tariff used, data quality and why it ended.

| Situation | Behaviour |
|---|---|
| Charger plugged in or out | Session starts or ends at the first poll that sees it (≤5 s) |
| Battery full while plugged in | Session continues (system load only); a "fully charged" notification is sent once |
| Sleep/shutdown, still plugged in on resume | Session continues; battery % gained is added as a gap estimate |
| Sleep/shutdown, unplugged on resume | Session closed at the last time it was seen |
| Plugged in during sleep | New session starts at the gap start if the battery charged |
| Collector restarted within 30 s | Seamless: the few missed seconds are bridged and there is no new session |
| App crash | At most one write interval (60 s) of energy is lost; the open session is resolved at restart |
| Duplicates | Ledger intervals have a unique start time and overlapping inserts are clipped; at most one open session (DB index); one collector per DB (file lock) |

---

## 5. Architecture

```
dell_electricity_tracker/
├── app.py                      Streamlit entry point (sidebar navigation)
├── backend/
│   ├── battery_monitor.py      WMI / Win32 / psutil telemetry + MockBatteryMonitor
│   ├── system_monitor.py       CPU load, uptime
│   ├── electricity_calculator.py  wall-power model, calibration, gap estimate
│   ├── cost_calculator.py      kWh/₹ formulas, Indian ₹ formatting
│   ├── charging_tracker.py     session state machine + energy ledger
│   ├── database.py             SQLite schema & queries
│   ├── collector.py            background process (polls every 5 s, writes every 60 s)
│   ├── notifier.py             Windows toast notifications
│   └── smart_plug.py           optional smart-plug integration
├── dashboard/                  overview, live_monitor, charging_history (+daily), analytics, settings, common
├── config/settings.py          defaults (tariff, model assumptions, intervals)
├── config/local_settings.example.py  template for your private values (copy to local_settings.py)
├── data/electricity_tracker.db created automatically
├── logs/collector.log
├── tests/                      pytest suite (tracker + dashboard render)
├── tools/seed_mock_history.py  fills the mock DB with 45 days of simulated data
├── run.bat · stop.bat · install_startup.bat · requirements.txt
```

**Why a separate collector?** Streamlit only runs while a browser tab is open. The collector runs
in the background (no window), reads the hardware every 5 s, keeps energy in memory, and writes one
row to the ledger each minute, so the database does not grow with per-second readings.

### Database tables

| Table | Contents |
|---|---|
| `electricity_consumption` | **The ledger**: non-overlapping intervals with wall kWh, battery in/out kWh, tariff used, ₹, data quality |
| `charging_sessions` | One row per charger-connected period (totals read from the ledger) |
| `daily_expenses` | Per-day totals, rebuilt from the ledger |
| `battery_readings` | One snapshot per write interval (pruned after N days, default 90) |
| `application_settings` | Key/value settings |
| `live_status` | Latest reading for the dashboard (collector heartbeat) |
| `notification_log` | Makes budget and "full" notifications fire once |

---

## 6. Dashboard

* **Overview:** today's kWh and ₹, battery %, charging status, current power, charging time today,
  week and month ₹, monthly budget bar and projection, last-14-days chart.
* **Live monitor:** battery bar, power breakdown with a badge on every value, uptime, last
  successful reading, battery health, 6-hour wall-power chart. Refreshes every 5 s.
* **Daily tracker:** one row per date with sessions, charging duration, units and ₹.
* **Analytics:** daily kWh, daily ₹, weekly ₹, monthly ₹, charging-duration trend, cumulative
  usage, and the share of energy per data-quality label.
* **Charging history:** filterable session table with CSV export.
* **Settings:** tariff, budgets, intervals, retention, model assumptions, calibration status,
  notifications, smart plug, history recalculation, your bill table (from local settings).

---

## 7. Testing

```bat
.venv\Scripts\python.exe -m pytest -v
```

The tracker tests (`tests/test_tracker.py`) use synthetic timestamps and a temporary database. They cover:
cost examples · INR formatting · power-estimate labelling (nothing is ever marked
measured without a smart plug) · calibration · charging detection and session energy · battery
full · restart persistence · shutdown on battery · duplicate/overlap prevention · sleep while
charging · unplugged during sleep · plugged in during sleep · midnight split · daily, weekly and
monthly totals · tariff change versus recalculation · budget notifications · notifications
disabled · missing telemetry · partial telemetry · mock monitor · a real battery read.

`tests/test_dashboard.py` renders every dashboard page headlessly.

### Mock mode

```bat
.venv\Scripts\python.exe tools\seed_mock_history.py 45   :: 45 days of simulated history
run.bat mock                                             :: live simulated laptop + mock dashboard
```

Mock data goes to `data/mock_electricity_tracker.db`, and the dashboard shows a MOCK MODE banner.

### Manual hardware checks

```bat
.venv\Scripts\python.exe -m backend.battery_monitor      :: prints one live reading
.venv\Scripts\python.exe -m backend.collector --once     :: one collector cycle
```

Then plug in or unplug the charger and watch **Live monitor**. A session should open or close
within about 5 s. Put the laptop to sleep for a few minutes and resume, then check
**Live monitor → Recent collector events** for the `gap` entry.

---

## 8. Limitations

* **Wall power is estimated, not measured.** Expect roughly ±20–30% error on the plugged-in
  estimate, and less once calibration has data. A smart plug removes this uncertainty.
* Screen brightness, GPU load and USB devices are only partly reflected by CPU load. Calibration
  absorbs your *typical* usage.
* Power used while the laptop is asleep or off and plugged in is only counted for the battery %
  gained. Standby draw (about 0.5–1 W) is not counted.
* Some Dell firmware reports a stale charge rate. The app records what the battery gauge reports.
