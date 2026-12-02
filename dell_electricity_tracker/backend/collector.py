"""Background collector: reads hardware every few seconds and maintains the ledger.

Runs independently of the dashboard so tracking continues even when the
browser tab is closed. Only one collector can run per database (lock file).

    python -m backend.collector            # real hardware
    python -m backend.collector --mock     # simulated laptop (separate mock DB)
    python -m backend.collector --mock --speed 60
"""
from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
import time
from datetime import datetime, timedelta
from logging.handlers import RotatingFileHandler
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from config import settings as cfg  # noqa: E402

log = logging.getLogger("collector")


def setup_logging(name: str = "collector"):
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    fh = RotatingFileHandler(cfg.LOG_DIR / f"{name}.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8")
    fh.setFormatter(fmt)
    root.addHandler(fh)
    if sys.stdout and sys.stdout.isatty():
        sh = logging.StreamHandler()
        sh.setFormatter(fmt)
        root.addHandler(sh)


class SingleInstance:
    """Exclusive lock on a file; released automatically if the process dies."""

    def __init__(self, path: Path):
        self.path = path
        self.fh = None

    def acquire(self) -> bool:
        import msvcrt
        self.fh = open(self.path, "a+")
        self.fh.seek(0)  # always lock byte 0 (append mode would start at EOF)
        try:
            msvcrt.locking(self.fh.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            self.fh.close()
            self.fh = None
            return False
        try:
            self.path.with_suffix(".pid").write_text(str(os.getpid()))
        except OSError:
            pass
        return True


def update_calibration(db, tracker):
    from backend.electricity_calculator import fit_calibration
    fit = fit_calibration(db.calibration_samples())
    if not fit:
        return
    s = tracker.settings
    idle = fit["idle_w"]
    mx = fit["max_w"] if fit["max_w"] else idle + (s["system_max_w"] - s["system_idle_w"])
    db.set_settings({"calib_idle_w": idle, "calib_max_w": round(mx, 2),
                     "calib_samples": fit["n"], "calib_r2": fit["r2"],
                     "calib_updated": datetime.now().strftime(cfg.TIMESTAMP_FMT)})
    log.info("Calibration updated: idle=%.2f W max=%.2f W n=%s r2=%s", idle, mx, fit["n"], fit["r2"])


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--mock", action="store_true", help="simulate a laptop (uses mock DB)")
    ap.add_argument("--speed", type=float, default=30.0, help="mock time multiplier")
    ap.add_argument("--once", action="store_true", help="take one reading and exit")
    args = ap.parse_args(argv)

    if args.mock:
        os.environ["ELT_MOCK"] = "1"
        import importlib
        importlib.reload(cfg)

    setup_logging("collector_mock" if args.mock else "collector")
    lock = SingleInstance(cfg.LOCK_PATH)
    if not lock.acquire():
        log.warning("Another collector is already running for %s - exiting.", cfg.DB_PATH)
        return 0

    from backend.battery_monitor import get_monitor
    from backend.charging_tracker import ChargingTracker
    from backend.database import Database
    from backend.notifier import LogNotifier, WindowsNotifier
    from backend.smart_plug import build_plug
    from backend.system_monitor import SystemMonitor

    db = Database(cfg.DB_PATH)
    monitor = get_monitor(args.mock, speed=args.speed) if args.mock else get_monitor(False)
    sysmon = SystemMonitor()
    notifier = LogNotifier() if args.mock else WindowsNotifier()
    tracker = ChargingTracker(db, notifier=notifier, smart_plug=build_plug(db.get_settings()), mock=args.mock)
    log.info("Collector started (pid %s, mock=%s, db=%s)", os.getpid(), args.mock, cfg.DB_PATH)

    running = {"on": True}

    def stop(*_):
        running["on"] = False

    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, stop)

    last_calib = datetime.min
    last_prune = datetime.min
    try:
        while running["on"]:
            t0 = time.time()
            try:
                r = monitor.read()
                sysr = sysmon.read()
                payload = tracker.process(r, sysr.cpu_percent)
                payload["system"] = sysr.to_dict()
                payload["collector_pid"] = os.getpid()
                payload["poll_interval_s"] = tracker.settings["poll_interval_s"]
                db.set_live(payload)
                now = datetime.now()
                if now - last_calib > timedelta(minutes=10):
                    update_calibration(db, tracker)
                    last_calib = now
                if now - last_prune > timedelta(hours=12):
                    n = db.prune(int(tracker.settings["retention_days_readings"]))
                    if n:
                        log.info("Pruned %s old battery readings", n)
                    last_prune = now
            except Exception:
                log.exception("Poll failed")
            if args.once:
                break
            interval = max(2, int(tracker.settings.get("poll_interval_s", 5)))
            time.sleep(max(0.2, interval - (time.time() - t0)))
    finally:
        tracker.shutdown()
        log.info("Collector stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
