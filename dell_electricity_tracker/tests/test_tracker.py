"""End-to-end tests for the electricity tracker.

Run:  .venv\\Scripts\\python.exe -m pytest -v
"""
from __future__ import annotations

import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend import battery_monitor as bm  # noqa: E402
from backend.battery_monitor import BatteryMonitor, BatteryReading, MockBatteryMonitor  # noqa: E402
from backend.charging_tracker import ChargingTracker  # noqa: E402
from backend.cost_calculator import cost_inr, energy_kwh, format_inr, monthly_projection  # noqa: E402
from backend.database import Database  # noqa: E402
from backend.electricity_calculator import (PowerModel, estimate_power, fit_calibration,  # noqa: E402
                                            gap_charge_energy_kwh)
from backend.notifier import LogNotifier  # noqa: E402
from config.settings import DEFAULT_SETTINGS  # noqa: E402

T0 = datetime(2026, 11, 2, 9, 0, 0)  # a Monday
IDLE, EFF = 6.0, 0.87
TARIFF = float(DEFAULT_SETTINGS["tariff_per_kwh"])  # generic or your local override


def R(t, pct, ac, charging=None, rate=20.0, out=10.0, full=41.4, source="mock"):
    charging = ac and pct < 100 if charging is None else charging
    return BatteryReading(timestamp=t, percent=pct, ac_online=ac, charging=charging,
                          charge_rate_w=rate if charging else 0.0,
                          discharge_rate_w=0.0 if ac else out, remaining_wh=full * pct / 100,
                          full_wh=full, voltage_v=12.0, source=source)


@pytest.fixture
def db(tmp_path):
    d = Database(tmp_path / "t.db")
    d.set_settings({"use_calibration": False, "storage_interval_s": 60, "gap_threshold_s": 30})
    return d


def make_tracker(db):
    return ChargingTracker(db, notifier=LogNotifier(), mock=True)


def run(tracker, db, start, seconds, step=5, **kw):
    """Feed readings every `step` s; returns last timestamp."""
    t = start
    end = start + timedelta(seconds=seconds)
    while t <= end:
        payload = tracker.process(R(t, **kw), cpu=0.0, now=t)
        db.set_live(payload)
        t += timedelta(seconds=step)
    return t - timedelta(seconds=step)


def wall_kwh(db):
    return db.query("SELECT COALESCE(SUM(wall_kwh),0) FROM electricity_consumption")[0][0]


# ------------------------------------------------------------------ cost engine
def test_cost_examples():
    assert energy_kwh(45, 1) == pytest.approx(0.045)
    assert round(cost_inr(0.045, 8.0), 2) == 0.36
    assert energy_kwh(45, 8) == pytest.approx(0.36)
    assert round(cost_inr(0.36, 8.0), 2) == 2.88
    assert round(cost_inr(energy_kwh(45, 8 * 30), 8.0), 2) == 86.40
    with pytest.raises(ValueError):
        energy_kwh(-1, 1)


def test_inr_format_and_projection():
    assert format_inr(1234567.8) == "₹12,34,567.80"
    assert format_inr(81.54) == "₹81.54"
    assert format_inr(12345.67) == "₹12,345.67"
    assert monthly_projection(10.0, date(2026, 11, 10)) == pytest.approx(30.0)


def test_default_tariff_applied(db):
    assert db.get_settings()["tariff_per_kwh"] == TARIFF


# ------------------------------------------------------------------ power estimation / labelling
def test_power_estimate_labels():
    m = PowerModel(idle_w=IDLE, max_w=28, adapter_efficiency=EFF)
    t = datetime.now()
    e = estimate_power(R(t, 50, True), 0.0, m)
    assert e.quality == "estimated" and e.wall_w == pytest.approx((IDLE + 20) / EFF, abs=0.01)
    assert e.battery_in_w == 20  # measured value passed through, not inflated
    e = estimate_power(R(t, 50, False), 50.0, m)
    assert e.wall_w == 0 and e.quality == "none" and e.system_quality == "measured"
    e = estimate_power(BatteryReading(timestamp=t, ac_online=True, has_battery=False), None, m)
    assert e.quality == "assumed" and e.wall_w == m.fallback_ac_w
    e = estimate_power(R(t, 50, True), 0.0, m, smart_plug_w=33.3)
    assert e.quality == "measured" and e.wall_w == 33.3


def test_estimate_never_labelled_measured_without_plug():
    m = PowerModel()
    for ac in (True, False):
        for rate in (None, 0.0, 15.0):
            r = R(datetime.now(), 70, ac, rate=rate)
            assert estimate_power(r, 30.0, m).quality != "measured"


def test_calibration_fit():
    samples = [(c, 5 + 0.2 * c) for c in range(0, 100, 2)]
    fit = fit_calibration(samples)
    assert fit["idle_w"] == pytest.approx(5, abs=0.01) and fit["max_w"] == pytest.approx(25, abs=0.01)
    assert fit_calibration(samples[:5]) is None


# ------------------------------------------------------------------ charging detection
def test_charging_detection_and_energy(db):
    tr = make_tracker(db)
    t = run(tr, db, T0, 600, pct=40, ac=False)                    # 10 min on battery
    t = run(tr, db, t + timedelta(seconds=5), 3600, pct=60, ac=True)  # 1 h charging
    run(tr, db, t + timedelta(seconds=5), 300, pct=70, ac=False)  # unplug
    sessions = db.query("SELECT * FROM charging_sessions")
    assert len(sessions) == 1
    s = sessions[0]
    assert s["status"] == "closed" and s["end_reason"] == "charger disconnected"
    assert s["start_ts"] == "2026-11-02 09:10:05" and s["end_ts"] == "2026-11-02 10:10:10"
    expected = (IDLE + 20) / EFF * 3605 / 3600 / 1000  # 3600 s + the 5 s until unplug was seen
    assert s["energy_kwh"] == pytest.approx(expected, rel=1e-6)
    assert s["cost_inr"] == pytest.approx(expected * TARIFF, rel=1e-6)
    # grid energy only while plugged in: battery time adds nothing
    assert wall_kwh(db) == pytest.approx(expected, rel=1e-6)
    out = db.query("SELECT SUM(battery_out_kwh) FROM electricity_consumption")[0][0]
    assert out > 0  # measured operating energy tracked separately
    titles = [n[0] for n in tr.notifier.sent]
    assert "Charger connected" in titles and "Charger disconnected" in titles


def test_battery_full_notified_once(db):
    tr = make_tracker(db)
    run(tr, db, T0, 120, pct=100, ac=True, charging=False)
    full = [n for n in tr.notifier.sent if n[0] == "Battery fully charged"]
    assert len(full) == 1
    s = db.open_session()
    assert s["full_reached_ts"] is not None
    # plugged in at 100 %: laptop still draws wall power (system load only)
    assert wall_kwh(db) == pytest.approx(IDLE / EFF * 120 / 3600 / 1000, rel=1e-3)


# ------------------------------------------------------------------ persistence / restart / duplicates
def test_restart_preserves_history_and_session(db):
    tr = make_tracker(db)
    t = run(tr, db, T0, 300, pct=50, ac=True)
    tr.shutdown()
    before = wall_kwh(db)
    assert before > 0
    tr2 = make_tracker(db)                                   # quick restart (10 s later)
    run(tr2, db, t + timedelta(seconds=10), 300, pct=55, ac=True)
    tr2.shutdown()
    assert db.query("SELECT COUNT(*) FROM charging_sessions")[0][0] == 1
    assert wall_kwh(db) == pytest.approx((IDLE + 20) / EFF * 610 / 3600 / 1000, rel=1e-3)
    # reopen DB file from scratch -> data still there
    again = Database(db.path)
    assert again.query("SELECT COUNT(*) FROM electricity_consumption")[0][0] > 0


def test_restart_after_shutdown_on_battery_closes_session(db):
    tr = make_tracker(db)
    t = run(tr, db, T0, 120, pct=50, ac=True)
    tr.shutdown()
    tr2 = make_tracker(db)
    run(tr2, db, t + timedelta(hours=3), 10, pct=30, ac=False)
    s = db.query("SELECT * FROM charging_sessions")[0]
    assert s["status"] == "closed" and s["end_ts"] == "2026-11-02 09:02:00"


def test_no_duplicate_intervals(db):
    tr = make_tracker(db)
    run(tr, db, T0, 120, pct=50, ac=True)
    n, total = db.query("SELECT COUNT(*), SUM(wall_kwh) FROM electricity_consumption")[0]
    # re-insert an overlapping interval: must be ignored / clipped
    assert db.insert_consumption(T0, T0 + timedelta(seconds=60), ac_s=60, charging_s=60, wall_kwh=1.0,
                                 battery_in_kwh=0, battery_out_kwh=0, system_kwh=0, tariff=TARIFF,
                                 quality="estimated", session_id=None) is None
    assert db.query("SELECT COUNT(*), SUM(wall_kwh) FROM electricity_consumption")[0][1] == pytest.approx(total)
    # same timestamp processed twice adds nothing
    t = T0 + timedelta(seconds=120)
    tr.process(R(t, 50, True), 0.0, now=t)
    tr.process(R(t, 50, True), 0.0, now=t)
    # only one open session allowed
    sid = db.open_session()["id"]
    assert db.start_session(T0 + timedelta(hours=1), 50, TARIFF) == sid
    assert db.query("SELECT COUNT(*) FROM charging_sessions")[0][0] == 1
    # ledger intervals never overlap
    rows = db.query("SELECT start_ts, end_ts FROM electricity_consumption ORDER BY start_ts")
    for a, b in zip(rows, rows[1:]):
        assert a["end_ts"] <= b["start_ts"]


# ------------------------------------------------------------------ sleep / resume
def test_sleep_while_charging_adds_gap_estimate(db):
    tr = make_tracker(db)
    t = run(tr, db, T0, 60, pct=50, ac=True)
    run(tr, db, t + timedelta(hours=2), 30, pct=90, ac=True)       # resume, still plugged in
    gap = db.query("SELECT * FROM electricity_consumption WHERE data_quality='gap_estimate'")
    assert len(gap) == 1
    assert gap[0]["wall_kwh"] == pytest.approx(gap_charge_energy_kwh(50, 90, 41.4, EFF))
    assert db.query("SELECT COUNT(*) FROM charging_sessions")[0][0] == 1
    assert db.open_session() is not None


def test_unplugged_during_sleep_closes_at_last_seen(db):
    tr = make_tracker(db)
    t = run(tr, db, T0, 60, pct=60, ac=True)
    run(tr, db, t + timedelta(hours=1), 10, pct=55, ac=False)
    s = db.query("SELECT * FROM charging_sessions")[0]
    assert s["status"] == "closed" and s["end_ts"] == "2026-11-02 09:01:00"
    assert "unplugged during" in s["end_reason"]
    assert db.query("SELECT COUNT(*) FROM electricity_consumption WHERE data_quality='gap_estimate'")[0][0] == 0


def test_plugged_in_during_sleep_starts_session_at_gap(db):
    tr = make_tracker(db)
    t = run(tr, db, T0, 60, pct=30, ac=False)
    run(tr, db, t + timedelta(hours=1), 10, pct=80, ac=True)
    s = db.query("SELECT * FROM charging_sessions")[0]
    assert s["start_ts"] == "2026-11-02 09:01:00" and s["start_percent"] == 30
    assert s["energy_kwh"] > gap_charge_energy_kwh(30, 80, 41.4, EFF) * 0.99


# ------------------------------------------------------------------ summaries
def test_midnight_split_and_summaries(db):
    tr = make_tracker(db)
    run(tr, db, datetime(2026, 11, 2, 23, 58, 0), 240, pct=50, ac=True)  # 4 min across midnight
    tr.shutdown()
    d = {r["date"]: r["wall_kwh"] for r in db.query("SELECT * FROM daily_expenses")}
    per_s = (IDLE + 20) / EFF / 3600 / 1000
    assert d["2026-11-02"] == pytest.approx(per_s * 120, rel=0.02)
    assert d["2026-11-03"] == pytest.approx(per_s * 120, rel=0.02)
    week = db.totals_between(date(2026, 11, 2), date(2026, 11, 9))
    month = db.totals_between(date(2026, 11, 1), date(2026, 12, 1))
    assert week["kwh"] == pytest.approx(per_s * 240, rel=1e-3)
    assert month["cost"] == pytest.approx(per_s * 240 * TARIFF, rel=1e-3)


def test_tariff_change_keeps_history_until_recalculated(db):
    tr = make_tracker(db)
    t = run(tr, db, T0, 120, pct=50, ac=True)
    tr.shutdown()
    old = db.totals_between(date(2026, 11, 1), date(2026, 12, 1))
    db.set_setting("tariff_per_kwh", 10.0)
    tr2 = make_tracker(db)
    run(tr2, db, t + timedelta(seconds=5), 120, pct=50, ac=True)
    tr2.shutdown()
    rows = db.query("SELECT DISTINCT tariff_used FROM electricity_consumption WHERE wall_kwh > 0")
    assert {r[0] for r in rows} == {TARIFF, 10.0}
    first_day_old = db.query("SELECT SUM(cost_inr) FROM electricity_consumption WHERE tariff_used=?", (TARIFF,))[0][0]
    assert first_day_old == pytest.approx(old["cost"])
    db.recalculate_costs(10.0)
    new = db.totals_between(date(2026, 11, 1), date(2026, 12, 1))
    assert new["cost"] == pytest.approx(new["kwh"] * 10.0)
    assert db.query("SELECT cost_inr FROM daily_expenses")[0][0] == pytest.approx(new["cost"])


def test_budget_notification_once(db):
    db.set_settings({"daily_budget_inr": 0.0001, "monthly_budget_inr": 0.0002})
    tr = make_tracker(db)
    run(tr, db, T0, 300, pct=50, ac=True)
    titles = [n[0] for n in tr.notifier.sent]
    assert titles.count("Daily electricity budget exceeded") == 1
    assert titles.count("Monthly electricity budget exceeded") == 1


def test_notifications_can_be_disabled(db):
    db.set_settings({"notifications_enabled": False})
    tr = make_tracker(db)
    run(tr, db, T0, 60, pct=50, ac=True)
    assert tr.notifier.sent == []


# ------------------------------------------------------------------ telemetry
def test_missing_telemetry(monkeypatch, db):
    monkeypatch.setattr(bm, "_wmi_query", lambda *a, **k: None)
    monkeypatch.setattr(bm, "_win32_power_status", lambda: None)
    import psutil
    monkeypatch.setattr(psutil, "sensors_battery", lambda: None)
    r = BatteryMonitor().read()
    assert r.has_battery is False and r.source == "none" and r.errors
    # tracker still works: desktop-like reading on "AC" uses assumed wattage
    r.ac_online = True
    tr = make_tracker(db)
    for i in range(13):
        t = T0 + timedelta(seconds=5 * i)
        r.timestamp = t
        p = tr.process(r, None, now=t)
    assert p["estimate"]["quality"] == "assumed"


def test_partial_telemetry_no_rates(db):
    tr = make_tracker(db)
    r = BatteryReading(timestamp=T0, percent=50, ac_online=True, charging=True, source="win32")
    p = tr.process(r, 10.0, now=T0)
    assert p["estimate"]["quality"] == "assumed"  # charge rate unknown -> labelled assumed


def test_mock_monitor_cycles():
    m = MockBatteryMonitor(speed=3600)
    seen = {m.read().ac_online for _ in range(3)}
    assert seen <= {True, False}
    r = m.read()
    assert r.source == "mock" and 0 <= r.percent <= 100


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_real_battery_reading():
    r = BatteryMonitor().read()
    if not r.has_battery:
        pytest.skip("no battery on this machine")
    assert 0 <= r.percent <= 100
    assert r.ac_online in (True, False)
    assert r.source in ("wmi", "win32", "psutil")
