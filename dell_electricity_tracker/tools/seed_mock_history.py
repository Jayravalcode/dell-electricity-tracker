"""Fill the MOCK database with simulated history so the analytics pages can be explored.

    .venv\\Scripts\\python.exe tools\\seed_mock_history.py [days]

Writes only to data/mock_electricity_tracker.db - never to the real database.
Uses the real ChargingTracker with synthetic timestamps (30 s steps), so it also
exercises sessions, sleep gaps, midnight splits and daily aggregation.
"""
from __future__ import annotations

import os
import random
import sys
from datetime import datetime, timedelta
from pathlib import Path

os.environ["ELT_MOCK"] = "1"
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.battery_monitor import BatteryReading  # noqa: E402
from backend.charging_tracker import ChargingTracker  # noqa: E402
from backend.database import Database  # noqa: E402
from backend.notifier import LogNotifier  # noqa: E402
from config import settings as cfg  # noqa: E402


def main(days: int = 45):
    if cfg.DB_PATH.exists():
        cfg.DB_PATH.unlink()
    for ext in ("-wal", "-shm"):
        p = Path(str(cfg.DB_PATH) + ext)
        if p.exists():
            p.unlink()
    db = Database(cfg.DB_PATH)
    db.set_settings({"storage_interval_s": 600, "gap_threshold_s": 300})
    tr = ChargingTracker(db, notifier=LogNotifier(), mock=True)
    rnd = random.Random(42)
    full = 41.4
    pct = 70.0
    start = (datetime.now() - timedelta(days=days)).replace(hour=0, minute=0, second=0, microsecond=0)
    step = 120
    for d in range(days):
        day = start + timedelta(days=d)
        on_h = rnd.uniform(7.5, 9.5)
        work_start = day + timedelta(hours=9, minutes=rnd.randint(0, 60))
        plug_windows = [(1.0, rnd.uniform(3.5, 5.5)), (on_h - rnd.uniform(1.5, 3), on_h)]
        t = work_start
        end = work_start + timedelta(hours=on_h)
        while t < end:
            h = (t - work_start).total_seconds() / 3600
            ac = any(a <= h < b for a, b in plug_windows)
            cpu = max(0, min(100, rnd.gauss(25, 15)))
            sys_w = 6 + 22 * cpu / 100
            if ac:
                charge = 0.0 if pct >= 100 else (25.0 if pct < 80 else 25 * (100 - pct) / 20 + 1)
                pct = min(100.0, pct + charge * step / 3600 / full * 100)
                r = BatteryReading(t, percent=round(pct, 1), ac_online=True, charging=charge > 0,
                                   charge_rate_w=charge, discharge_rate_w=0.0, remaining_wh=full * pct / 100,
                                   full_wh=full, voltage_v=12.4, source="mock")
            else:
                pct = max(5.0, pct - sys_w * step / 3600 / full * 100)
                r = BatteryReading(t, percent=round(pct, 1), ac_online=False, charging=False,
                                   charge_rate_w=0.0, discharge_rate_w=sys_w, remaining_wh=full * pct / 100,
                                   full_wh=full, voltage_v=11.8, source="mock")
            payload = tr.process(r, cpu, now=t)
            t += timedelta(seconds=step)
        tr.shutdown(t)
        # overnight: laptop off (gap); sometimes left charging while off
        if rnd.random() < 0.3:
            pct = min(100.0, pct + rnd.uniform(10, 40))
    db.set_live(payload)
    db.set_settings({"storage_interval_s": 60, "gap_threshold_s": 30})
    print(f"Seeded {days} days into {cfg.DB_PATH}")
    print(db.query("SELECT COUNT(*) n, ROUND(SUM(wall_kwh),3) kwh, ROUND(SUM(cost_inr),2) inr "
                   "FROM electricity_consumption")[0][:])


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 45)
