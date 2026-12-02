"""Static configuration and default (user-editable) settings.

Values in DEFAULT_SETTINGS are seeded into the `application_settings` table the
first time the database is created. After that, the database is the source of
truth and the user edits them from the dashboard's Settings page.
"""
from __future__ import annotations

import os
from pathlib import Path

APP_NAME = "Dell Laptop Electricity Tracker"

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
LOG_DIR = BASE_DIR / "logs"
DATA_DIR.mkdir(exist_ok=True)
LOG_DIR.mkdir(exist_ok=True)

# Mock mode uses a separate database so simulated data never mixes with real data.
MOCK_MODE = os.environ.get("ELT_MOCK", "0") == "1"
DB_PATH = Path(
    os.environ.get(
        "ELT_DB",
        DATA_DIR / ("mock_electricity_tracker.db" if MOCK_MODE else "electricity_tracker.db"),
    )
)
LOCK_PATH = DB_PATH.with_suffix(".collector.lock")

TIMESTAMP_FMT = "%Y-%m-%d %H:%M:%S"
CURRENCY = "₹"

# ---------------------------------------------------------------------------
# Personal values (your bills, tariff, location) do NOT belong in this file.
# Put them in config/local_settings.py (git-ignored) - see local_settings.example.py.
# ---------------------------------------------------------------------------
LOCATION_LABEL = "Dell laptop · INR"   # sidebar caption
HISTORICAL_BILLS: list[dict] = []     # [{"month": "January", "units": 300, "bill": 2400.0}, ...]

DEFAULT_SETTINGS: dict[str, object] = {
    # --- cost ---
    "tariff_per_kwh": 8.00,            # generic default - set your own in Settings
    "monthly_budget_inr": 150.0,
    "daily_budget_inr": 5.0,
    # --- collection ---
    "poll_interval_s": 5,          # how often hardware is read (3-5 s recommended)
    "storage_interval_s": 60,      # how often an energy interval row is written
    "dashboard_refresh_s": 5,
    "gap_threshold_s": 30,         # longer gap between polls = sleep / shutdown / crash
    "retention_days_readings": 90, # raw battery_readings older than this are pruned
    # --- power-estimation model (typical 15.6" laptop with an 8th-gen U-series CPU) ---
    "system_idle_w": 6.0,          # DC system draw at ~0% CPU, screen on
    "system_max_w": 28.0,          # DC system draw at 100% CPU
    "adapter_efficiency": 0.87,    # AC->DC efficiency of the Dell power adapter
    "fallback_ac_w": 18.0,         # used only when NO telemetry is available on AC
    "battery_design_wh": 42.0,     # check yours with `powercfg /batteryreport`
    "use_calibration": True,       # learn idle/max from measured battery discharge
    "estimate_gap_charging": True, # estimate energy charged while asleep/off
    # --- smart plug (future integration) ---
    "smart_plug_enabled": False,
    "smart_plug_type": "none",     # none | http_json
    "smart_plug_url": "",
    "smart_plug_json_field": "power",
    # --- notifications ---
    "notifications_enabled": True,
    "notify_charging_started": True,
    "notify_charging_stopped": True,
    "notify_battery_full": True,
    "notify_daily_budget": True,
    "notify_monthly_budget": True,
}


# Optional private overrides (git-ignored). May define LOCATION_LABEL,
# HISTORICAL_BILLS and LOCAL_DEFAULTS (a dict merged into DEFAULT_SETTINGS).
try:
    from config import local_settings as _local
    LOCATION_LABEL = getattr(_local, "LOCATION_LABEL", LOCATION_LABEL)
    HISTORICAL_BILLS = getattr(_local, "HISTORICAL_BILLS", HISTORICAL_BILLS)
    DEFAULT_SETTINGS.update(getattr(_local, "LOCAL_DEFAULTS", {}))
except ImportError:
    pass


def coerce(key: str, raw: str | None):
    """Convert a stored string back to the type of its default value."""
    default = DEFAULT_SETTINGS.get(key)
    if raw is None:
        return default
    if isinstance(default, bool):
        return str(raw).lower() in ("1", "true", "yes", "on")
    if isinstance(default, int):
        try:
            return int(float(raw))
        except ValueError:
            return default
    if isinstance(default, float):
        try:
            return float(raw)
        except ValueError:
            return default
    return raw
