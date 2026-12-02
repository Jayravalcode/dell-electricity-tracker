"""Pure cost formulas and INR formatting.

    Energy (kWh)      = Power (W) x Time (h) / 1000
    Electricity cost  = Energy (kWh) x tariff (INR/kWh)
"""
from __future__ import annotations

import calendar
from datetime import date

DEFAULT_TARIFF = 8.00


def energy_kwh(power_w: float, hours: float) -> float:
    if power_w < 0 or hours < 0:
        raise ValueError("power and time must be non-negative")
    return power_w * hours / 1000.0


def cost_inr(kwh: float, tariff: float = DEFAULT_TARIFF) -> float:
    if kwh < 0 or tariff < 0:
        raise ValueError("energy and tariff must be non-negative")
    return kwh * tariff


def monthly_projection(spent_so_far: float, today: date) -> float:
    """Linear projection of this month's spend from the month-to-date average."""
    days = calendar.monthrange(today.year, today.month)[1]
    return spent_so_far / today.day * days if today.day else 0.0


def format_inr(amount: float | None, decimals: int = 2) -> str:
    """Indian digit grouping: 1234567.8 -> ₹12,34,567.80"""
    if amount is None:
        return "—"
    neg = amount < 0
    s = f"{abs(amount):.{decimals}f}"
    whole, _, frac = s.partition(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        whole = ",".join(groups + [tail])
    out = f"₹{whole}" + (f".{frac}" if frac else "")
    return f"-{out}" if neg else out


def format_kwh(kwh: float | None) -> str:
    if kwh is None:
        return "—"
    if kwh < 1:
        return f"{kwh * 1000:.1f} Wh"
    return f"{kwh:.3f} kWh"
