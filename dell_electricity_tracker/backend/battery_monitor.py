"""Battery telemetry for Windows laptops.

Sources, in order of richness:
  1. WMI root\\wmi  BatteryStatus / BatteryFullChargedCapacity (via PowerShell CIM)
     -> voltage (mV), charge rate (mW), discharge rate (mW), remaining capacity (mWh).
     These are MEASURED by the battery's fuel gauge (battery side, DC).
  2. Win32 GetSystemPowerStatus (ctypes) -> AC online, percentage. Always fast.
  3. psutil.sensors_battery() -> percentage, plugged.

IMPORTANT: battery charge rate is power flowing INTO the battery. It is not the
power drawn from the wall socket (which also feeds the running system and loses
energy in the adapter). See electricity_calculator.py for the wall estimate.

Verified on a Dell Inspiron (Windows 11):
  BatteryStatus: Voltage, ChargeRate, DischargeRate, RemainingCapacity, PowerOnline
  BatteryFullChargedCapacity: available. BatteryStaticData: NOT available.
"""
from __future__ import annotations

import ctypes
import json
import logging
import math
import random
import subprocess
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime

log = logging.getLogger(__name__)

_PS_SCRIPT = r"""
$ErrorActionPreference='SilentlyContinue'
$s = Get-CimInstance -Namespace root\wmi -ClassName BatteryStatus | Select-Object -First 1
$f = Get-CimInstance -Namespace root\wmi -ClassName BatteryFullChargedCapacity | Select-Object -First 1
$w = Get-CimInstance Win32_Battery | Select-Object -First 1
[pscustomobject]@{
  ok = [bool]$s
  voltage_mv = $s.Voltage; charge_rate_mw = $s.ChargeRate; discharge_rate_mw = $s.DischargeRate
  remaining_mwh = $s.RemainingCapacity; power_online = $s.PowerOnline
  charging = $s.Charging; discharging = $s.Discharging
  full_mwh = $f.FullChargedCapacity
  percent = $w.EstimatedChargeRemaining; battery_status = $w.BatteryStatus; name = $w.Name
} | ConvertTo-Json -Compress
"""


@dataclass
class BatteryReading:
    timestamp: datetime
    has_battery: bool = True
    percent: float | None = None
    ac_online: bool | None = None
    charging: bool | None = None
    voltage_v: float | None = None
    charge_rate_w: float | None = None      # measured, battery side
    discharge_rate_w: float | None = None   # measured, battery side
    remaining_wh: float | None = None
    full_wh: float | None = None
    battery_name: str | None = None
    source: str = "none"                    # wmi | win32 | psutil | mock | none
    errors: list[str] = field(default_factory=list)

    @property
    def is_full(self) -> bool:
        return bool(self.ac_online) and not self.charging and (self.percent or 0) >= 95

    def to_dict(self) -> dict:
        d = asdict(self)
        d["timestamp"] = self.timestamp.isoformat(timespec="seconds")
        return d


# ---------------------------------------------------------------- helpers
class _SYSTEM_POWER_STATUS(ctypes.Structure):
    _fields_ = [
        ("ACLineStatus", ctypes.c_ubyte),
        ("BatteryFlag", ctypes.c_ubyte),
        ("BatteryLifePercent", ctypes.c_ubyte),
        ("SystemStatusFlag", ctypes.c_ubyte),
        ("BatteryLifeTime", ctypes.c_ulong),
        ("BatteryFullLifeTime", ctypes.c_ulong),
    ]


def _win32_power_status() -> dict | None:
    try:
        st = _SYSTEM_POWER_STATUS()
        if not ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(st)):
            return None
        return {
            "ac_online": {0: False, 1: True}.get(st.ACLineStatus),
            "percent": None if st.BatteryLifePercent == 255 else float(st.BatteryLifePercent),
            "no_battery": bool(st.BatteryFlag & 128),
            "charging": bool(st.BatteryFlag & 8),
        }
    except Exception as exc:  # non-Windows or API failure
        log.debug("GetSystemPowerStatus failed: %s", exc)
        return None


def _wmi_query(timeout: float = 8.0) -> dict | None:
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", _PS_SCRIPT],
            capture_output=True, text=True, timeout=timeout,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        txt = out.stdout.strip()
        if not txt:
            return None
        data = json.loads(txt)
        return data if data.get("ok") else None
    except Exception as exc:
        log.debug("WMI query failed: %s", exc)
        return None


def _num(v, scale: float = 1.0) -> float | None:
    try:
        if v is None:
            return None
        f = float(v)
        # 0xFFFFFFFF / negative values mean "unknown" in WMI battery classes
        if f < 0 or f >= 0x7FFFFFFF:
            return None
        return f * scale
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------- monitors
class BatteryMonitor:
    """Real hardware monitor."""

    name = "hardware"

    def __init__(self, use_wmi: bool = True):
        self.use_wmi = use_wmi
        self._wmi_failures = 0

    def read(self) -> BatteryReading:
        r = BatteryReading(timestamp=datetime.now())
        w32 = _win32_power_status()
        if w32:
            r.source = "win32"
            r.ac_online = w32["ac_online"]
            r.percent = w32["percent"]
            r.charging = w32["charging"]
            r.has_battery = not w32["no_battery"]

        # Back off from WMI after repeated failures (retry every ~20 polls).
        if self.use_wmi and (self._wmi_failures < 3 or self._wmi_failures % 20 == 0):
            data = _wmi_query()
            if data:
                self._wmi_failures = 0
                r.source = "wmi"
                r.voltage_v = _num(data.get("voltage_mv"), 1 / 1000)
                r.charge_rate_w = _num(data.get("charge_rate_mw"), 1 / 1000)
                r.discharge_rate_w = _num(data.get("discharge_rate_mw"), 1 / 1000)
                r.remaining_wh = _num(data.get("remaining_mwh"), 1 / 1000)
                r.full_wh = _num(data.get("full_mwh"), 1 / 1000)
                r.battery_name = data.get("name")
                if data.get("power_online") is not None:
                    r.ac_online = bool(data["power_online"])
                if data.get("charging") is not None:
                    r.charging = bool(data["charging"])
                if data.get("percent") is not None:
                    r.percent = float(data["percent"])
                elif r.remaining_wh and r.full_wh:
                    r.percent = round(100 * r.remaining_wh / r.full_wh, 1)
            else:
                self._wmi_failures += 1
                r.errors.append("WMI battery telemetry unavailable")
        elif self.use_wmi:
            self._wmi_failures += 1
            r.errors.append("WMI temporarily skipped after failures")

        if r.source == "none":
            try:
                import psutil
                b = psutil.sensors_battery()
                if b:
                    r.source = "psutil"
                    r.percent = float(b.percent)
                    r.ac_online = bool(b.power_plugged)
                    r.charging = bool(b.power_plugged) and b.percent < 100
                else:
                    r.has_battery = False
            except Exception as exc:
                r.errors.append(f"psutil battery failed: {exc}")

        if r.source == "none":
            r.has_battery = False
            r.errors.append("No battery telemetry source available")
        return r


class MockBatteryMonitor:
    """Simulated laptop for testing without real hardware readings.

    Cycles through: discharging -> plugged-in charging -> full on AC -> unplug.
    `speed` multiplies simulated time (e.g. 60 = one simulated minute per second).
    Can also be driven step-by-step from tests with `script`.
    """

    name = "mock"

    def __init__(self, speed: float = 1.0, full_wh: float = 41.4, start_percent: float = 60.0,
                 script: list[dict] | None = None, with_rates: bool = True):
        self.speed = speed
        self.full_wh = full_wh
        self.percent = start_percent
        self.ac = False
        self.t0 = time.time()
        self.last = self.t0
        self.script = list(script) if script else None
        self.with_rates = with_rates

    def read(self) -> BatteryReading:
        now = datetime.now()
        if self.script is not None:
            step = self.script.pop(0) if self.script else {}
            return BatteryReading(timestamp=step.get("timestamp", now), source="mock", **{
                k: v for k, v in step.items() if k != "timestamp"})

        t = time.time()
        dt_h = (t - self.last) * self.speed / 3600
        self.last = t
        phase = ((t - self.t0) * self.speed / 60) % 240  # 4-hour simulated cycle
        self.ac = phase >= 90  # 90 min on battery, then 150 min plugged in
        load_w = 10 + 4 * math.sin(t / 30) + random.uniform(-1, 1)
        charge_w = 0.0
        if self.ac:
            if self.percent < 100:
                charge_w = 30.0 if self.percent < 80 else 30.0 * (100 - self.percent) / 20 + 1
                self.percent = min(100.0, self.percent + charge_w * dt_h / self.full_wh * 100)
        else:
            self.percent = max(5.0, self.percent - load_w * dt_h / self.full_wh * 100)
        charging = self.ac and self.percent < 99.9
        return BatteryReading(
            timestamp=now, source="mock", percent=round(self.percent, 1), ac_online=self.ac,
            charging=charging,
            voltage_v=round(11.4 + self.percent / 100 * 1.5, 3) if self.with_rates else None,
            charge_rate_w=round(charge_w, 2) if (self.with_rates and charging) else (0.0 if self.with_rates else None),
            discharge_rate_w=round(load_w, 2) if (self.with_rates and not self.ac) else (0.0 if self.with_rates else None),
            remaining_wh=round(self.full_wh * self.percent / 100, 2) if self.with_rates else None,
            full_wh=self.full_wh if self.with_rates else None, battery_name="MOCK BATTERY",
        )


def get_monitor(mock: bool = False, **kwargs):
    return MockBatteryMonitor(**kwargs) if mock else BatteryMonitor()


if __name__ == "__main__":  # quick manual check:  python -m backend.battery_monitor
    print(json.dumps(BatteryMonitor().read().to_dict(), indent=2))
