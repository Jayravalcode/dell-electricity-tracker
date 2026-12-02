"""Optional smart energy-plug integration (future-ready).

A smart plug measures real AC power at the wall socket, which is the only way
to get a truly *measured* wall-power figure. When enabled and reachable, its
reading replaces the CPU/battery-based estimate and is labelled `measured`.

To add a new plug type, subclass SmartPlug and register it in PLUG_TYPES.
Built-in:  http_json  - any plug/bridge exposing JSON over HTTP, e.g.
           Shelly Plug (http://<ip>/rpc/Switch.GetStatus?id=0, field "apower"),
           Tasmota (http://<ip>/cm?cmnd=Status%2010, field "StatusSNS.ENERGY.Power"),
           or a Home Assistant / Tuya bridge you run locally.
"""
from __future__ import annotations

import json
import logging
import urllib.request

log = logging.getLogger(__name__)


class SmartPlug:
    def read_power_w(self) -> float | None:  # pragma: no cover - interface
        raise NotImplementedError


class HttpJsonPlug(SmartPlug):
    def __init__(self, url: str, field_path: str = "power", timeout: float = 2.0):
        self.url, self.field_path, self.timeout = url, field_path, timeout

    def read_power_w(self) -> float | None:
        if not self.url:
            return None
        try:
            with urllib.request.urlopen(self.url, timeout=self.timeout) as resp:
                data = json.loads(resp.read().decode())
            for part in self.field_path.split("."):
                data = data[part]
            w = float(data)
            return w if 0 <= w < 500 else None
        except Exception as exc:
            log.debug("smart plug read failed: %s", exc)
            return None  # fall back to estimate


PLUG_TYPES = {"http_json": HttpJsonPlug}


def build_plug(settings: dict) -> SmartPlug | None:
    if not settings.get("smart_plug_enabled"):
        return None
    cls = PLUG_TYPES.get(settings.get("smart_plug_type"))
    if not cls:
        return None
    return cls(settings.get("smart_plug_url", ""), settings.get("smart_plug_json_field", "power"))
