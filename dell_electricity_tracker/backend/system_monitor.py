"""System information: CPU load, uptime, boot time."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

try:
    import psutil
except ImportError:  # pragma: no cover
    psutil = None


@dataclass
class SystemReading:
    timestamp: datetime
    cpu_percent: float | None
    boot_time: datetime | None
    uptime_s: float | None

    def to_dict(self) -> dict:
        return {
            "timestamp": self.timestamp.isoformat(timespec="seconds"),
            "cpu_percent": self.cpu_percent,
            "boot_time": self.boot_time.isoformat(timespec="seconds") if self.boot_time else None,
            "uptime_s": self.uptime_s,
        }


class SystemMonitor:
    def __init__(self):
        if psutil:
            psutil.cpu_percent(interval=None)  # prime the counter

    def read(self) -> SystemReading:
        now = datetime.now()
        if not psutil:
            return SystemReading(now, None, None, None)
        cpu = psutil.cpu_percent(interval=None)  # average since previous call
        boot = datetime.fromtimestamp(psutil.boot_time())
        return SystemReading(now, cpu, boot, (now - boot).total_seconds())


def format_duration(seconds: float | None) -> str:
    if seconds is None:
        return "—"
    seconds = int(max(0, seconds))
    d, rem = divmod(seconds, 86400)
    h, rem = divmod(rem, 3600)
    m, s = divmod(rem, 60)
    if d:
        return f"{d}d {h}h {m}m"
    if h:
        return f"{h}h {m}m"
    if m:
        return f"{m}m {s}s"
    return f"{s}s"
