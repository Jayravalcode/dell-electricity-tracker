"""Charging-session detection + energy ledger accumulation.

A *charging session* = the period during which the charger (AC adapter) is
connected. It includes time after the battery is full, because the laptop keeps
drawing wall power then. `charging_s` records how long the battery was
actually charging inside the session; `full_reached_ts` marks 100 %.

The tracker is a pure state machine driven by `process(reading, cpu, now)` so
it can be tested with synthetic timestamps (sleep, restart, unplug, etc.).

Sleep / shutdown / crash handling
---------------------------------
If the time between two polls exceeds `gap_threshold_s`, the laptop was
asleep, off, or the collector was not running. Nothing was measured during the
gap, so:
  * the ledger has no "live" energy for the gap;
  * if the battery % rose across the gap, the energy needed to charge it is
    added as a battery-derived `gap_estimate` row (setting: estimate_gap_charging);
  * AC before & after the gap  -> session continues (charger assumed connected);
  * AC before, battery after   -> session closed at the last time it was seen;
  * battery before, AC after   -> new session starts (at gap start if it charged).
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from backend.battery_monitor import BatteryReading
from backend.database import Database, parse_ts, ts, worst_quality
from backend.electricity_calculator import (PowerEstimate, PowerModel, estimate_power,
                                            gap_charge_energy_kwh)

log = logging.getLogger(__name__)


@dataclass
class _Accumulator:
    start: datetime | None = None
    wall_wh: float = 0.0
    batt_in_wh: float = 0.0
    batt_out_wh: float = 0.0
    system_wh: float = 0.0
    ac_s: float = 0.0
    charging_s: float = 0.0
    qualities: set = field(default_factory=set)

    def reset(self, start: datetime):
        self.__init__(start=start)


class ChargingTracker:
    def __init__(self, db: Database, notifier=None, smart_plug=None, mock: bool = False):
        self.db = db
        self.notifier = notifier
        self.smart_plug = smart_plug
        self.mock = mock
        self.settings = db.get_settings()
        self._settings_loaded = datetime.now()
        self.model = PowerModel.from_settings(self.settings)
        self.acc = _Accumulator()
        self.last_t: datetime | None = None
        self.last_r: BatteryReading | None = None
        self.last_est: PowerEstimate | None = None
        self.session_id: int | None = None
        self.last_ok_ts: datetime | None = None
        self.events: list[str] = []

    # ------------------------------------------------------------ helpers
    def reload_settings(self):
        self.settings = self.db.get_settings()
        self.model = PowerModel.from_settings(self.settings)
        self._settings_loaded = datetime.now()

    @property
    def tariff(self) -> float:
        return float(self.settings["tariff_per_kwh"])

    def _notify(self, kind: str, title: str, msg: str):
        self.events.append(f"{kind}: {msg}")
        log.info("%s - %s", title, msg)
        s = self.settings
        if self.notifier and s.get("notifications_enabled") and s.get(f"notify_{kind}", True):
            try:
                self.notifier.send(title, msg)
            except Exception as exc:  # never let notifications break tracking
                log.warning("notification failed: %s", exc)

    def _flush(self, upto: datetime, note: str | None = None):
        a = self.acc
        if a.start is None:
            a.reset(upto)
            return
        if upto <= a.start:
            return
        quality = worst_quality(*a.qualities) if a.qualities else "none"
        self.db.insert_consumption(
            a.start, upto, ac_s=a.ac_s, charging_s=a.charging_s,
            wall_kwh=a.wall_wh / 1000, battery_in_kwh=a.batt_in_wh / 1000,
            battery_out_kwh=a.batt_out_wh / 1000, system_kwh=a.system_wh / 1000,
            tariff=self.tariff, quality=quality, session_id=self.session_id, note=note)
        if self.last_r is not None:
            self._store_reading(upto, self.last_r, self.last_est, self._last_cpu)
        a.reset(upto)
        self._check_budgets(upto)

    _last_cpu: float | None = None

    def _store_reading(self, when: datetime, r: BatteryReading, est: PowerEstimate | None, cpu):
        self.db.insert_reading({
            "ts": ts(when), "battery_percent": r.percent, "ac_online": int(bool(r.ac_online)),
            "charging": int(bool(r.charging)), "voltage_v": r.voltage_v,
            "charge_rate_w": r.charge_rate_w, "discharge_rate_w": r.discharge_rate_w,
            "remaining_wh": r.remaining_wh, "full_wh": r.full_wh, "cpu_percent": cpu,
            "est_wall_w": est.wall_w if est else None,
            "est_system_w": est.system_w if est else None,
            "power_quality": est.quality if est else None, "telemetry_source": r.source,
        })

    def _check_budgets(self, now: datetime):
        s = self.settings
        today = now.date()
        day_cost = self.db.totals_between(today, today + timedelta(days=1))["cost"]
        if s["daily_budget_inr"] and day_cost > s["daily_budget_inr"] \
                and self.db.notification_once(f"daily:{today}"):
            self._notify("daily_budget", "Daily electricity budget exceeded",
                         f"Today's laptop electricity cost ₹{day_cost:.2f} > budget ₹{s['daily_budget_inr']:.2f}")
        m0 = today.replace(day=1)
        m1 = (m0 + timedelta(days=32)).replace(day=1)
        month_cost = self.db.totals_between(m0, m1)["cost"]
        if s["monthly_budget_inr"] and month_cost > s["monthly_budget_inr"] \
                and self.db.notification_once(f"monthly:{m0:%Y-%m}"):
            self._notify("monthly_budget", "Monthly electricity budget exceeded",
                         f"This month's laptop electricity cost ₹{month_cost:.2f} > budget ₹{s['monthly_budget_inr']:.2f}")

    # ------------------------------------------------------------ session ops
    def _start_session(self, when: datetime, percent):
        self.session_id = self.db.start_session(when, percent, self.tariff)
        self._notify("charging_started", "Charger connected",
                     f"Charging session started at {when:%H:%M} ({percent or 0:.0f}%)")

    def _end_session(self, when: datetime, percent, reason: str):
        if self.session_id is None:
            return
        sid = self.session_id
        self.db.close_session(sid, when, percent, reason)
        self.session_id = None
        row = self.db.query("SELECT energy_kwh, cost_inr, duration_s FROM charging_sessions WHERE id=?", (sid,))[0]
        self._notify("charging_stopped", "Charger disconnected",
                     f"Session ended ({reason}). {row['duration_s']/60:.0f} min, "
                     f"{row['energy_kwh']*1000:.1f} Wh, ₹{row['cost_inr']:.2f}")

    # ------------------------------------------------------------ gap handling
    def _handle_gap(self, prev_t: datetime, prev_r: BatteryReading | dict, now: datetime,
                    r: BatteryReading, reason: str = "sleep/shutdown"):
        p_ac = bool(prev_r.ac_online if isinstance(prev_r, BatteryReading) else prev_r.get("ac_online"))
        p_pct = prev_r.percent if isinstance(prev_r, BatteryReading) else prev_r.get("percent")
        n_ac = bool(r.ac_online)
        log.info("Gap detected %s -> %s (%s). AC before=%s after=%s", prev_t, now, reason, p_ac, n_ac)
        self.events.append(f"gap: {prev_t:%Y-%m-%d %H:%M:%S} → {now:%H:%M:%S} ({reason})")

        if self.session_id is None and not p_ac and n_ac and (r.percent or 0) > (p_pct or 0):
            # charged during the gap: the session began sometime during the gap
            self.session_id = self.db.start_session(prev_t, p_pct, self.tariff)
            self._notify("charging_started", "Charger connected",
                         f"Charging detected after {reason} (from {p_pct or 0:.0f}%)")

        kwh = 0.0
        if self.settings.get("estimate_gap_charging", True):
            full = r.full_wh or (prev_r.full_wh if isinstance(prev_r, BatteryReading) else prev_r.get("full_wh"))
            kwh = gap_charge_energy_kwh(p_pct, r.percent, full, self.model.adapter_efficiency)
        if kwh > 0 or self.session_id is not None:
            self.db.insert_consumption(
                prev_t, now, ac_s=0, charging_s=0, wall_kwh=kwh, battery_in_kwh=kwh * self.model.adapter_efficiency,
                battery_out_kwh=0, system_kwh=0, tariff=self.tariff,
                quality="gap_estimate" if kwh > 0 else "none", session_id=self.session_id,
                note=f"{reason}: not monitored; battery {p_pct}%→{r.percent}%. "
                     "Only battery charging estimated; standby/off draw not counted.")

        if self.session_id is not None and not n_ac:
            self._end_session(prev_t, p_pct if kwh == 0 else r.percent, f"unplugged during {reason}")
        self.acc.reset(now)

    # ------------------------------------------------------------ startup
    def _startup(self, r: BatteryReading, now: datetime):
        live_t, live = self.db.get_live()
        open_s = self.db.open_session()
        gap = float(self.settings["gap_threshold_s"])
        if open_s:
            self.session_id = open_s["id"]
        prev_t = live_t
        if open_s and open_s["last_seen_ts"]:
            seen = parse_ts(open_s["last_seen_ts"])
            prev_t = max(prev_t, seen) if prev_t else seen
        prev_reading = (live or {}).get("reading") or {}
        if prev_t and (now - prev_t).total_seconds() > gap:
            if not prev_reading and open_s:
                prev_reading = {"ac_online": True, "percent": open_s["end_percent"]}
            self._handle_gap(prev_t, prev_reading, now, r, reason="app restart / shutdown")
        else:
            # quick restart (< gap threshold): continue seamlessly from the last ledger end
            # and bridge the few unmonitored seconds if the power state did not change.
            last_end = self.db.last_consumption_end()
            bridge_from = last_end if last_end and (now - last_end).total_seconds() <= gap else None
            self.acc.reset(bridge_from or now)
            if bridge_from and bool(prev_reading.get("ac_online")) == bool(r.ac_online):
                self._bridge_from = bridge_from
        if self.session_id and not r.ac_online:
            self._end_session(prev_t or now, r.percent, "charger disconnected (detected at startup)")
        if self.session_id is None and r.ac_online:
            self._start_session(now, r.percent)

    # ------------------------------------------------------------ main step
    def process(self, r: BatteryReading, cpu: float | None, now: datetime | None = None) -> dict:
        now = now or r.timestamp or datetime.now()
        if (now - self._settings_loaded).total_seconds() > 30 and not self.mock:
            self.reload_settings()
        plug_w = None
        if self.smart_plug is not None and self.settings.get("smart_plug_enabled"):
            plug_w = self.smart_plug.read_power_w()
        est = estimate_power(r, cpu, self.model, plug_w)
        if r.source != "none":
            self.last_ok_ts = now

        if self.last_t is None:
            self._bridge_from = None
            self._startup(r, now)
            if self._bridge_from:
                self.last_t, self.last_r, self.last_est = self._bridge_from, r, est
                self._accumulate((now - self._bridge_from).total_seconds())
        else:
            dt = (now - self.last_t).total_seconds()
            if dt > float(self.settings["gap_threshold_s"]):
                self._flush(self.last_t)
                self._handle_gap(self.last_t, self.last_r, now, r)
            elif dt > 0:
                self._accumulate(dt)
                if self.acc.start and self.acc.start.date() != now.date():
                    midnight = datetime.combine(now.date(), datetime.min.time())
                    self._split_at(midnight, now)

            was_ac, is_ac = bool(self.last_r.ac_online), bool(r.ac_online)
            if was_ac != is_ac:
                self._flush(now)
                if is_ac:
                    self._start_session(now, r.percent)
                else:
                    self._end_session(now, r.percent, "charger disconnected")
            elif self.acc.start and (now - self.acc.start).total_seconds() >= float(self.settings["storage_interval_s"]):
                self._flush(now)

        if self.session_id is None and r.ac_online and self.last_t is not None and not self.db.open_session():
            self._start_session(now, r.percent)  # safety net

        if self.session_id is not None:
            full_now = r.is_full or (r.percent or 0) >= 100
            self.db.touch_session(self.session_id, now, r.percent, now if full_now else None)
            if full_now and self.db.notification_once(f"full:{self.session_id}"):
                self._notify("battery_full", "Battery fully charged",
                             f"Battery at {r.percent or 100:.0f}%. You can unplug the charger.")

        self.last_t, self.last_r, self.last_est, self._last_cpu = now, r, est, cpu
        return self.live_payload(r, est, cpu, now)

    def _accumulate(self, dt: float):
        est, r = self.last_est, self.last_r
        if est is None or r is None:
            return
        h = dt / 3600
        a = self.acc
        if a.start is None:
            a.start = self.last_t
        a.wall_wh += est.wall_w * h
        a.batt_in_wh += (est.battery_in_w or 0) * h
        a.batt_out_wh += (est.battery_out_w or 0) * h
        if est.on_ac:
            a.system_wh += (est.system_w or 0) * h
            a.ac_s += dt
            if r.charging:
                a.charging_s += dt
        a.qualities.add(est.quality)

    def _split_at(self, boundary: datetime, now: datetime):
        """Split the current accumulator at midnight, proportionally."""
        a = self.acc
        total = (now - a.start).total_seconds()
        if total <= 0 or boundary <= a.start:
            return
        f = (boundary - a.start).total_seconds() / total
        rest = _Accumulator(start=boundary, wall_wh=a.wall_wh * (1 - f), batt_in_wh=a.batt_in_wh * (1 - f),
                            batt_out_wh=a.batt_out_wh * (1 - f), system_wh=a.system_wh * (1 - f),
                            ac_s=a.ac_s * (1 - f), charging_s=a.charging_s * (1 - f),
                            qualities=set(a.qualities))
        for k in ("wall_wh", "batt_in_wh", "batt_out_wh", "system_wh", "ac_s", "charging_s"):
            setattr(a, k, getattr(a, k) * f)
        self._flush(boundary)
        self.acc = rest

    def shutdown(self, now: datetime | None = None):
        """Graceful stop: write pending energy; keep session open (it is resolved on restart)."""
        now = now or datetime.now()
        if self.last_t is not None:
            self._flush(self.last_t)

    # ------------------------------------------------------------ dashboard payload
    def live_payload(self, r: BatteryReading, est: PowerEstimate, cpu, now: datetime) -> dict:
        sess = None
        if self.session_id:
            s = self.db.query("SELECT * FROM charging_sessions WHERE id=?", (self.session_id,))
            if s:
                s = dict(s[0])
                sess = {"id": s["id"], "start_ts": s["start_ts"], "start_percent": s["start_percent"],
                        "duration_s": (now - parse_ts(s["start_ts"])).total_seconds(),
                        "full_reached_ts": s["full_reached_ts"]}
        return {
            "now": ts(now), "mock": self.mock, "reading": r.to_dict(), "cpu_percent": cpu,
            "estimate": est.to_dict(), "session": sess,
            "last_ok_ts": ts(self.last_ok_ts) if self.last_ok_ts else None,
            "model": {"idle_w": self.model.idle_w, "max_w": self.model.max_w,
                      "efficiency": self.model.adapter_efficiency, "calibrated": self.model.calibrated},
            "pending_wh": round(self.acc.wall_wh, 4),
            "events": self.events[-20:],
        }
