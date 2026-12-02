"""SQLite persistence.

Tables
  battery_readings         periodic snapshots of telemetry + power estimate
  charging_sessions        one row per charger-connected period
  electricity_consumption  non-overlapping time intervals; THE energy ledger
  daily_expenses           per-day aggregate (rebuilt from the ledger)
  application_settings     key/value user settings
  live_status              single row: latest reading for the dashboard
  notification_log         de-duplicates budget notifications

Double-counting protection
  * electricity_consumption.start_ts is UNIQUE and insert_consumption() clips
    any interval that would overlap an existing one.
  * Charging-session energy is read from the ledger (never added separately).
  * Only one session may be 'open' at a time (partial unique index).
"""
from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path

from config.settings import DB_PATH, DEFAULT_SETTINGS, TIMESTAMP_FMT, coerce

SCHEMA = """
CREATE TABLE IF NOT EXISTS battery_readings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL UNIQUE,
    battery_percent REAL, ac_online INTEGER, charging INTEGER,
    voltage_v REAL, charge_rate_w REAL, discharge_rate_w REAL,
    remaining_wh REAL, full_wh REAL, cpu_percent REAL,
    est_wall_w REAL, est_system_w REAL, power_quality TEXT, telemetry_source TEXT
);
CREATE INDEX IF NOT EXISTS ix_readings_ts ON battery_readings(ts);

CREATE TABLE IF NOT EXISTS charging_sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    start_ts TEXT NOT NULL UNIQUE,
    end_ts TEXT,
    start_percent REAL, end_percent REAL,
    duration_s REAL DEFAULT 0, charging_s REAL DEFAULT 0,
    full_reached_ts TEXT,
    energy_kwh REAL DEFAULT 0, cost_inr REAL DEFAULT 0, avg_wall_w REAL,
    tariff_used REAL, data_quality TEXT, end_reason TEXT,
    status TEXT NOT NULL DEFAULT 'open',
    last_seen_ts TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_one_open_session
    ON charging_sessions(status) WHERE status = 'open';

CREATE TABLE IF NOT EXISTS electricity_consumption (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    start_ts TEXT NOT NULL UNIQUE,
    end_ts TEXT NOT NULL,
    duration_s REAL NOT NULL,
    ac_s REAL DEFAULT 0, charging_s REAL DEFAULT 0,
    wall_kwh REAL NOT NULL DEFAULT 0,
    battery_in_kwh REAL DEFAULT 0, battery_out_kwh REAL DEFAULT 0, system_kwh REAL DEFAULT 0,
    avg_wall_w REAL, tariff_used REAL NOT NULL, cost_inr REAL NOT NULL DEFAULT 0,
    data_quality TEXT, session_id INTEGER REFERENCES charging_sessions(id), note TEXT
);
CREATE INDEX IF NOT EXISTS ix_consumption_start ON electricity_consumption(start_ts);

CREATE TABLE IF NOT EXISTS daily_expenses (
    date TEXT PRIMARY KEY,
    wall_kwh REAL, cost_inr REAL, battery_out_kwh REAL,
    ac_s REAL, charging_s REAL, sessions INTEGER, monitored_s REAL,
    updated_at TEXT
);

CREATE TABLE IF NOT EXISTS application_settings (
    key TEXT PRIMARY KEY, value TEXT, updated_at TEXT
);

CREATE TABLE IF NOT EXISTS live_status (
    id INTEGER PRIMARY KEY CHECK (id = 1), ts TEXT, payload TEXT
);

CREATE TABLE IF NOT EXISTS notification_log (
    key TEXT PRIMARY KEY, sent_at TEXT
);
"""

QUALITY_RANK = {"none": 0, "measured": 1, "estimated": 2, "gap_estimate": 3, "assumed": 4}


def ts(dt: datetime) -> str:
    return dt.strftime(TIMESTAMP_FMT)


def parse_ts(s: str | None) -> datetime | None:
    return datetime.strptime(s, TIMESTAMP_FMT) if s else None


def worst_quality(*qs: str | None) -> str:
    qs = [q for q in qs if q]
    return max(qs, key=lambda q: QUALITY_RANK.get(q, 0)) if qs else "none"


class Database:
    def __init__(self, path: Path | str = DB_PATH):
        self.path = str(path)
        self._local = threading.local()
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.init()

    # ------------------------------------------------------------ plumbing
    @contextmanager
    def conn(self):
        # One persistent connection per thread: opening/closing a WAL connection for
        # every statement forces a checkpoint each time (tens of ms on HDDs).
        c = getattr(self._local, "c", None)
        if c is None:
            c = sqlite3.connect(self.path, timeout=15)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA synchronous=NORMAL")  # safe with WAL
            self._local.c = c
        try:
            yield c
            c.commit()
        except Exception:
            c.rollback()
            raise

    def close(self):
        c = getattr(self._local, "c", None)
        if c is not None:
            c.close()
            self._local.c = None

    def init(self):
        with self.conn() as c:
            c.execute("PRAGMA journal_mode=WAL")
            c.executescript(SCHEMA)
            now = ts(datetime.now())
            for k, v in DEFAULT_SETTINGS.items():
                c.execute("INSERT OR IGNORE INTO application_settings VALUES (?,?,?)",
                          (k, str(v), now))

    def query(self, sql: str, params=()) -> list[sqlite3.Row]:
        with self.conn() as c:
            return c.execute(sql, params).fetchall()

    def df(self, sql: str, params=()):
        import pandas as pd
        with self.conn() as c:
            return pd.read_sql_query(sql, c, params=params)

    # ------------------------------------------------------------ settings
    def get_settings(self) -> dict:
        rows = self.query("SELECT key, value FROM application_settings")
        out = {k: v for k, v in DEFAULT_SETTINGS.items()}
        for r in rows:
            out[r["key"]] = coerce(r["key"], r["value"]) if r["key"] in DEFAULT_SETTINGS else r["value"]
        for k in ("calib_idle_w", "calib_max_w", "calib_r2"):
            if out.get(k) not in (None, "", "None"):
                try:
                    out[k] = float(out[k])
                except (TypeError, ValueError):
                    out[k] = None
            else:
                out[k] = None
        return out

    def set_setting(self, key: str, value) -> None:
        with self.conn() as c:
            c.execute("INSERT INTO application_settings VALUES (?,?,?) "
                      "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                      (key, str(value), ts(datetime.now())))

    def set_settings(self, values: dict) -> None:
        for k, v in values.items():
            self.set_setting(k, v)

    # ------------------------------------------------------------ readings
    def insert_reading(self, row: dict) -> None:
        cols = ",".join(row)
        with self.conn() as c:
            c.execute(f"INSERT OR IGNORE INTO battery_readings ({cols}) VALUES "
                      f"({','.join('?' * len(row))})", tuple(row.values()))

    def last_reading(self) -> sqlite3.Row | None:
        r = self.query("SELECT * FROM battery_readings ORDER BY ts DESC LIMIT 1")
        return r[0] if r else None

    def calibration_samples(self, days: int = 30) -> list[tuple[float, float]]:
        since = ts(datetime.now() - timedelta(days=days))
        rows = self.query("SELECT cpu_percent, discharge_rate_w FROM battery_readings "
                          "WHERE ac_online = 0 AND discharge_rate_w > 0 AND cpu_percent IS NOT NULL "
                          "AND ts >= ?", (since,))
        return [(r[0], r[1]) for r in rows]

    # ------------------------------------------------------------ ledger
    def last_consumption_end(self) -> datetime | None:
        r = self.query("SELECT MAX(end_ts) FROM electricity_consumption")
        return parse_ts(r[0][0]) if r and r[0][0] else None

    def insert_consumption(self, start: datetime, end: datetime, *, ac_s: float, charging_s: float,
                           wall_kwh: float, battery_in_kwh: float, battery_out_kwh: float,
                           system_kwh: float, tariff: float, quality: str,
                           session_id: int | None, note: str | None = None) -> int | None:
        """Insert one ledger interval. Overlapping portions are clipped (energy scaled
        proportionally) so the same time span can never be counted twice."""
        last_end = self.last_consumption_end()
        total = (end - start).total_seconds()
        if total <= 0:
            return None
        if last_end and start < last_end:
            if end <= last_end:
                return None  # entirely duplicate
            keep = (end - last_end).total_seconds() / total
            wall_kwh, battery_in_kwh, battery_out_kwh, system_kwh = (
                v * keep for v in (wall_kwh, battery_in_kwh, battery_out_kwh, system_kwh))
            ac_s, charging_s = ac_s * keep, charging_s * keep
            start = last_end
        dur = (end - start).total_seconds()
        cost = wall_kwh * tariff
        avg_w = wall_kwh * 1000 / (dur / 3600) if dur > 0 else 0
        with self.conn() as c:
            cur = c.execute(
                "INSERT OR IGNORE INTO electricity_consumption (start_ts,end_ts,duration_s,ac_s,"
                "charging_s,wall_kwh,battery_in_kwh,battery_out_kwh,system_kwh,avg_wall_w,"
                "tariff_used,cost_inr,data_quality,session_id,note) VALUES "
                "(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (ts(start), ts(end), dur, ac_s, charging_s, wall_kwh, battery_in_kwh,
                 battery_out_kwh, system_kwh, avg_w, tariff, cost, quality, session_id, note))
            rid = cur.lastrowid if cur.rowcount else None
        self.refresh_daily(start.date())
        if end.date() != start.date():
            self.refresh_daily(end.date())
        if session_id:
            self.refresh_session_totals(session_id)
        return rid

    # ------------------------------------------------------------ sessions
    def open_session(self) -> sqlite3.Row | None:
        r = self.query("SELECT * FROM charging_sessions WHERE status='open' LIMIT 1")
        return r[0] if r else None

    def start_session(self, start: datetime, percent: float | None, tariff: float) -> int:
        existing = self.open_session()
        if existing:
            return existing["id"]
        with self.conn() as c:
            c.execute("INSERT OR IGNORE INTO charging_sessions (start_ts,start_percent,end_percent,"
                      "tariff_used,status,last_seen_ts) VALUES (?,?,?,?, 'open', ?)",
                      (ts(start), percent, percent, tariff, ts(start)))
            row = c.execute("SELECT id FROM charging_sessions WHERE start_ts=?", (ts(start),)).fetchone()
            return row[0]

    def touch_session(self, sid: int, seen: datetime, percent: float | None,
                      full_reached: datetime | None = None) -> None:
        with self.conn() as c:
            c.execute("UPDATE charging_sessions SET last_seen_ts=?, end_percent=COALESCE(?, end_percent),"
                      " full_reached_ts=COALESCE(full_reached_ts, ?) WHERE id=?",
                      (ts(seen), percent, ts(full_reached) if full_reached else None, sid))

    def close_session(self, sid: int, end: datetime, percent: float | None, reason: str) -> None:
        with self.conn() as c:
            c.execute("UPDATE charging_sessions SET end_ts=?, end_percent=COALESCE(?, end_percent), "
                      "end_reason=?, status='closed', last_seen_ts=? WHERE id=? AND status='open'",
                      (ts(end), percent, reason, ts(end), sid))
        self.refresh_session_totals(sid)

    def refresh_session_totals(self, sid: int) -> None:
        with self.conn() as c:
            s = c.execute("SELECT * FROM charging_sessions WHERE id=?", (sid,)).fetchone()
            if not s:
                return
            agg = c.execute("SELECT COALESCE(SUM(wall_kwh),0), COALESCE(SUM(cost_inr),0), "
                            "COALESCE(SUM(charging_s),0), COALESCE(SUM(duration_s),0), "
                            "GROUP_CONCAT(DISTINCT data_quality) FROM electricity_consumption "
                            "WHERE session_id=?", (sid,)).fetchone()
            end = parse_ts(s["end_ts"] or s["last_seen_ts"]) or parse_ts(s["start_ts"])
            dur = (end - parse_ts(s["start_ts"])).total_seconds()
            quals = (agg[4] or "").split(",")
            avg_w = agg[0] * 1000 / (agg[3] / 3600) if agg[3] else None
            c.execute("UPDATE charging_sessions SET energy_kwh=?, cost_inr=?, charging_s=?, "
                      "duration_s=?, avg_wall_w=?, data_quality=? WHERE id=?",
                      (agg[0], agg[1], agg[2], dur, avg_w, worst_quality(*quals), sid))

    # ------------------------------------------------------------ aggregates
    def refresh_daily(self, day: date) -> None:
        d = day.isoformat()
        with self.conn() as c:
            a = c.execute("SELECT COALESCE(SUM(wall_kwh),0), COALESCE(SUM(cost_inr),0), "
                          "COALESCE(SUM(battery_out_kwh),0), COALESCE(SUM(ac_s),0), "
                          "COALESCE(SUM(charging_s),0), COALESCE(SUM(duration_s),0) "
                          "FROM electricity_consumption WHERE substr(start_ts,1,10)=?", (d,)).fetchone()
            n = c.execute("SELECT COUNT(*) FROM charging_sessions WHERE substr(start_ts,1,10)=?",
                          (d,)).fetchone()[0]
            c.execute("INSERT INTO daily_expenses VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(date) DO UPDATE SET "
                      "wall_kwh=excluded.wall_kwh, cost_inr=excluded.cost_inr, "
                      "battery_out_kwh=excluded.battery_out_kwh, ac_s=excluded.ac_s, "
                      "charging_s=excluded.charging_s, sessions=excluded.sessions, "
                      "monitored_s=excluded.monitored_s, updated_at=excluded.updated_at",
                      (d, *a[:5], n, a[5], ts(datetime.now())))

    def totals_between(self, start: date, end_exclusive: date) -> dict:
        r = self.query("SELECT COALESCE(SUM(wall_kwh),0) kwh, COALESCE(SUM(cost_inr),0) cost, "
                       "COALESCE(SUM(charging_s),0) charging_s, COALESCE(SUM(ac_s),0) ac_s, "
                       "COALESCE(SUM(battery_out_kwh),0) batt_out FROM electricity_consumption "
                       "WHERE start_ts >= ? AND start_ts < ?",
                       (start.isoformat(), end_exclusive.isoformat()))[0]
        return dict(r)

    def recalculate_costs(self, tariff: float, since: date | None = None) -> int:
        """Explicit user action: re-price historical ledger rows at a new tariff."""
        where, params = ("WHERE substr(start_ts,1,10) >= ?", (since.isoformat(),)) if since else ("", ())
        with self.conn() as c:
            n = c.execute(f"UPDATE electricity_consumption SET tariff_used=?, cost_inr=wall_kwh*? {where}",
                          (tariff, tariff, *params)).rowcount
            days = [r[0] for r in c.execute(
                f"SELECT DISTINCT substr(start_ts,1,10) FROM electricity_consumption {where}", params)]
            sids = [r[0] for r in c.execute(
                f"SELECT DISTINCT session_id FROM electricity_consumption {where} "
                f"{'AND' if where else 'WHERE'} session_id IS NOT NULL", params)]
        for d in days:
            self.refresh_daily(date.fromisoformat(d))
        for sid in sids:
            self.refresh_session_totals(sid)
            with self.conn() as c:
                c.execute("UPDATE charging_sessions SET tariff_used=? WHERE id=?", (tariff, sid))
        return n

    # ------------------------------------------------------------ live status
    def set_live(self, payload: dict) -> None:
        with self.conn() as c:
            c.execute("INSERT INTO live_status VALUES (1,?,?) ON CONFLICT(id) DO UPDATE SET "
                      "ts=excluded.ts, payload=excluded.payload",
                      (payload.get("now") or ts(datetime.now()), json.dumps(payload, default=str)))

    def get_live(self) -> tuple[datetime | None, dict]:
        r = self.query("SELECT ts, payload FROM live_status WHERE id=1")
        if not r:
            return None, {}
        return parse_ts(r[0]["ts"]), json.loads(r[0]["payload"])

    # ------------------------------------------------------------ misc
    def notification_once(self, key: str) -> bool:
        """True the first time a key is seen (used to send a notification once)."""
        with self.conn() as c:
            cur = c.execute("INSERT OR IGNORE INTO notification_log VALUES (?,?)",
                            (key, ts(datetime.now())))
            return cur.rowcount == 1

    def prune(self, retention_days: int) -> int:
        if retention_days <= 0:
            return 0
        cutoff = ts(datetime.now() - timedelta(days=retention_days))
        with self.conn() as c:
            return c.execute("DELETE FROM battery_readings WHERE ts < ?", (cutoff,)).rowcount
