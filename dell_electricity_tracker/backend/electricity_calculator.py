"""Wall-power estimation.

Data-quality labels used throughout the app
-------------------------------------------
measured   : value read directly from hardware (battery fuel gauge or smart plug)
estimated  : wall power derived from measured battery values + a modelled system load
assumed    : no usable telemetry; a fixed user-configured wattage was used
none       : laptop not drawing grid power (running on battery)

Energy accounting model (no double counting)
--------------------------------------------
Grid electricity is consumed ONLY while the charger is connected:

    wall_W = (system_W + battery_in_W) / adapter_efficiency

* battery_in_W  - MEASURED charge rate from the battery gauge (WMI ChargeRate).
* system_W      - power used by the running laptop. Windows does not expose this
                  while on AC, so it is MODELLED from CPU load:
                      system_W = idle_W + (max_W - idle_W) * cpu% / 100
                  idle_W / max_W can be CALIBRATED automatically from MEASURED
                  battery discharge rates recorded while unplugged (on battery
                  the discharge rate *is* the system's DC draw).
* adapter_efficiency - assumption (default 0.87) for AC->DC conversion loss.

While on battery the wall draw is 0. That energy was already paid for when the
battery was charged, so it is reported separately as "battery operating energy"
(measured, DC side) and never costed a second time.

When a smart plug is configured, its reading replaces the whole estimate and is
labelled `measured` (at the wall).
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field

from backend.battery_monitor import BatteryReading


@dataclass
class PowerModel:
    idle_w: float = 6.0
    max_w: float = 28.0
    adapter_efficiency: float = 0.87
    fallback_ac_w: float = 18.0
    calibrated: bool = False

    @classmethod
    def from_settings(cls, s: dict) -> "PowerModel":
        idle, mx, cal = float(s["system_idle_w"]), float(s["system_max_w"]), False
        if s.get("use_calibration") and s.get("calib_idle_w") and s.get("calib_max_w"):
            idle, mx, cal = float(s["calib_idle_w"]), float(s["calib_max_w"]), True
        eff = min(1.0, max(0.5, float(s["adapter_efficiency"])))
        return cls(idle, mx, eff, float(s["fallback_ac_w"]), cal)

    def system_power(self, cpu_percent: float | None) -> float | None:
        if cpu_percent is None:
            return None
        cpu = min(100.0, max(0.0, cpu_percent))
        return self.idle_w + (self.max_w - self.idle_w) * cpu / 100.0


@dataclass
class PowerEstimate:
    wall_w: float                   # grid power (0 when on battery)
    quality: str                    # measured | estimated | assumed | none
    system_w: float | None = None
    system_quality: str = "none"    # measured | calibrated-model | default-model | none
    battery_in_w: float | None = None
    battery_out_w: float | None = None
    on_ac: bool = False
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


def estimate_power(reading: BatteryReading, cpu_percent: float | None, model: PowerModel,
                   smart_plug_w: float | None = None) -> PowerEstimate:
    on_ac = bool(reading.ac_online) or not reading.has_battery

    if smart_plug_w is not None:
        return PowerEstimate(wall_w=smart_plug_w, quality="measured", on_ac=on_ac,
                             battery_in_w=reading.charge_rate_w,
                             battery_out_w=reading.discharge_rate_w,
                             notes=["Wall power measured by smart plug."])

    if not on_ac:
        out = reading.discharge_rate_w
        notes = []
        if out is None or out == 0:
            out = model.system_power(cpu_percent)
            notes.append("Discharge rate unavailable; operating power modelled from CPU load.")
            sq = "calibrated-model" if model.calibrated else "default-model"
        else:
            sq = "measured"
            notes.append("Running on battery: operating power measured by battery gauge (DC).")
        notes.append("No grid electricity is drawn while unplugged.")
        return PowerEstimate(wall_w=0.0, quality="none", system_w=out, system_quality=sq,
                             battery_in_w=0.0, battery_out_w=out, on_ac=False, notes=notes)

    # ---- on AC ----
    sys_w = model.system_power(cpu_percent)
    batt_in = reading.charge_rate_w if reading.charging else 0.0
    rate_measured = reading.charging and reading.charge_rate_w is not None

    if sys_w is None and not rate_measured:
        return PowerEstimate(wall_w=model.fallback_ac_w, quality="assumed", on_ac=True,
                             notes=["No usable telemetry: using the fixed fallback wattage "
                                    f"({model.fallback_ac_w:.0f} W) from Settings."])

    notes = []
    if sys_w is None:  # charge rate known but CPU load unknown
        notes.append("CPU load unavailable; system load assumed at idle.")
        sys_w = model.idle_w
        cpu_missing = True
    else:
        cpu_missing = False
    if batt_in is None:
        # Charging but the gauge does not report a rate: we cannot know it, so we
        # fall back to an assumption for the battery part.
        batt_in = max(0.0, model.fallback_ac_w - (sys_w or 0))
        notes.append("Battery charge rate unavailable; battery share assumed.")
        quality = "assumed"
    else:
        quality = "assumed" if cpu_missing else "estimated"
        if reading.charging:
            notes.append(f"Battery charge rate {batt_in:.1f} W measured by battery gauge.")
    sq = "calibrated-model" if model.calibrated else "default-model"
    if not cpu_missing:
        notes.append(f"System load {sys_w:.1f} W modelled from CPU ({sq.replace('-', ' ')}).")
    notes.append(f"Adapter efficiency {model.adapter_efficiency:.0%} assumed.")
    wall = (sys_w + batt_in) / model.adapter_efficiency
    return PowerEstimate(wall_w=wall, quality=quality, system_w=sys_w,
                         system_quality=sq, battery_in_w=batt_in, battery_out_w=0.0,
                         on_ac=True, notes=notes)


def fit_calibration(samples: list[tuple[float, float]], min_samples: int = 30) -> dict | None:
    """Least-squares fit of measured on-battery discharge W vs CPU %.

    Returns {"idle_w", "max_w", "n", "r2"} or None if data is insufficient.
    """
    pts = [(c, w) for c, w in samples if c is not None and w and 1.0 < w < 120.0]
    if len(pts) < min_samples:
        return None
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    n = len(pts)
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx < 1e-6 or (max(xs) - min(xs)) < 10:
        # not enough CPU-load variation for a slope; only trust the mean as "idle"
        return {"idle_w": round(my, 2), "max_w": None, "n": n, "r2": None}
    slope = sum((x - mx) * (y - my) for x, y in pts) / sxx
    intercept = my - slope * mx
    ss_tot = sum((y - my) ** 2 for y in ys)
    ss_res = sum((y - (intercept + slope * x)) ** 2 for x, y in pts)
    r2 = 1 - ss_res / ss_tot if ss_tot else None
    idle = max(2.0, intercept)
    mxw = max(idle + 2.0, intercept + slope * 100)
    return {"idle_w": round(idle, 2), "max_w": round(mxw, 2), "n": n,
            "r2": round(r2, 3) if r2 is not None else None}


def gap_charge_energy_kwh(start_percent: float | None, end_percent: float | None,
                          full_wh: float | None, adapter_efficiency: float) -> float:
    """Energy drawn from the wall to raise the battery from start% to end% while
    the app was not running (sleep / shutdown). Battery-derived ESTIMATE."""
    if start_percent is None or end_percent is None or not full_wh:
        return 0.0
    delta = end_percent - start_percent
    if delta <= 0:
        return 0.0
    return (delta / 100.0) * full_wh / adapter_efficiency / 1000.0
