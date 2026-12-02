"""Shared dashboard helpers: theme, KPI cards, badges, chart layout, data access."""
from __future__ import annotations

import os
import subprocess
import sys
from datetime import date, datetime, timedelta

import pandas as pd
import streamlit as st

from backend.cost_calculator import format_inr, format_kwh
from backend.database import Database
from config import settings as cfg

# Validated dark-mode palette (dataviz reference instance, dark steps)
SURFACE = "#191919"
CARD = "#222222"
BORDER = "#333333"
TEXT = "#efefef"
TEXT2 = "#9c9c9c"
SERIES1 = "#338ced"  # blue
SERIES2 = "#e76624"  # orange
GRID = "#2c2c2c"

QUALITY_BADGE = {
    "measured": ("MEASURED", "#0aac23"),
    "estimated": ("ESTIMATED", "#d28e05"),
    "gap_estimate": ("GAP ESTIMATE", "#e76624"),
    "assumed": ("ASSUMED", "#eb6263"),
    "none": ("NO GRID DRAW", "#9c9c9c"),
    "calibrated-model": ("CALIBRATED MODEL", "#d28e05"),
    "default-model": ("DEFAULT MODEL", "#eb6263"),
}

CSS = f"""
<style>
.block-container {{ padding-top: 1.6rem; max-width: 1400px; }}
.kpi {{ background:{CARD}; border:1px solid {BORDER}; border-radius:12px; padding:14px 16px;
        height:100%; min-height:128px; margin-bottom:10px; }}
.kpi .label {{ color:{TEXT2}; font-size:0.78rem; text-transform:uppercase; letter-spacing:.04em; }}
.kpi .value {{ color:{TEXT}; font-size:1.7rem; font-weight:650; margin-top:4px; line-height:1.15;
               font-variant-numeric: tabular-nums; }}
.kpi .sub {{ color:{TEXT2}; font-size:0.8rem; margin-top:4px; }}
.badge {{ display:inline-block; font-size:0.66rem; font-weight:700; letter-spacing:.05em;
          padding:2px 7px; border-radius:6px; border:1px solid; margin-left:4px; vertical-align:middle; }}
.battery {{ width:100%; height:34px; border:2px solid {TEXT2}; border-radius:8px; position:relative;
            background:{SURFACE}; overflow:hidden; }}
.battery .fill {{ height:100%; border-radius:4px; transition: width .6s; }}
.battery .txt {{ position:absolute; inset:0; display:flex; align-items:center; justify-content:center;
                 color:{TEXT}; font-weight:700; text-shadow:0 0 4px #000; }}
.note {{ background:#1f2530; border-left:3px solid {SERIES1}; padding:10px 14px; border-radius:6px;
         color:{TEXT}; font-size:0.86rem; }}
.warnbox {{ background:#2e2418; border-left:3px solid #d28e05; padding:10px 14px; border-radius:6px;
            color:{TEXT}; font-size:0.86rem; }}
</style>
"""


@st.cache_resource
def get_db() -> Database:
    return Database(cfg.DB_PATH)


def inject_css():
    st.markdown(CSS, unsafe_allow_html=True)


def badge(quality: str | None) -> str:
    label, color = QUALITY_BADGE.get(quality or "none", (str(quality).upper(), TEXT2))
    return f'<span class="badge" style="color:{color};border-color:{color}">{label}</span>'


def kpi(label: str, value: str, sub: str = "", quality: str | None = None):
    b = badge(quality) if quality else ""
    st.markdown(f'<div class="kpi"><div class="label">{label}{b}</div>'
                f'<div class="value">{value}</div><div class="sub">{sub}</div></div>',
                unsafe_allow_html=True)


def battery_bar(percent: float | None, charging: bool):
    p = 0 if percent is None else max(0, min(100, percent))
    color = "#0aac23" if p > 50 else ("#d28e05" if p > 20 else "#dc3c3d")
    icon = " ⚡" if charging else ""
    st.markdown(f'<div class="battery"><div class="fill" style="width:{p}%;background:{color}"></div>'
                f'<div class="txt">{p:.0f}%{icon}</div></div>', unsafe_allow_html=True)


def date_axis(fig, days: int | None = None):
    """Day-level date ticks (avoids sub-second ticks when there is little data)."""
    fig.update_xaxes(type="date", tickformat="%d %b", hoverformat="%a %d %b %Y",
                     dtick=86400000 if days and days <= 16 else None)
    return fig


def style_fig(fig, height: int = 320, y_title: str | None = None, money: bool = False):
    fig.update_layout(
        template="plotly_dark", paper_bgcolor=SURFACE, plot_bgcolor=SURFACE, height=height,
        margin=dict(l=10, r=10, t=40, b=10), font=dict(color=TEXT, size=12),
        title_font=dict(size=14, color=TEXT), hovermode="x unified", bargap=0.25,
        showlegend=len(fig.data) > 1,
        legend=dict(orientation="h", y=1.08, x=0, bgcolor="rgba(0,0,0,0)", font=dict(color=TEXT2)),
        hoverlabel=dict(bgcolor=CARD, bordercolor=BORDER, font_color=TEXT),
    )
    fig.update_xaxes(showgrid=False, linecolor=BORDER, tickfont=dict(color=TEXT2))
    fig.update_yaxes(gridcolor=GRID, zeroline=False, tickfont=dict(color=TEXT2),
                     title=y_title, tickprefix="₹" if money else None)
    fig.update_traces(selector=dict(type="bar"), marker_line_width=0)
    fig.update_traces(selector=dict(type="scatter"), line=dict(width=2))
    return fig


def collector_status(db: Database) -> tuple[bool, datetime | None, dict]:
    live_t, live = db.get_live()
    fresh = bool(live_t) and (datetime.now() - live_t).total_seconds() < 30
    return fresh, live_t, live


def start_collector(mock: bool = False) -> None:
    exe = sys.executable
    pyw = exe.replace("python.exe", "pythonw.exe")
    if os.path.exists(pyw):
        exe = pyw
    args = [exe, "-m", "backend.collector"] + (["--mock"] if mock else [])
    flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    subprocess.Popen(args, cwd=str(cfg.BASE_DIR), creationflags=flags, close_fds=True,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def period_bounds(today: date | None = None) -> dict[str, tuple[date, date]]:
    t = today or date.today()
    w0 = t - timedelta(days=t.weekday())
    m0 = t.replace(day=1)
    m1 = (m0 + timedelta(days=32)).replace(day=1)
    return {"today": (t, t + timedelta(days=1)), "week": (w0, w0 + timedelta(days=7)), "month": (m0, m1)}


def daily_frame(db: Database, start: date | None = None, end: date | None = None) -> pd.DataFrame:
    """Per-day totals with every calendar day present (zero-filled)."""
    df = db.df("SELECT * FROM daily_expenses ORDER BY date")
    if df.empty:
        return df
    df["date"] = pd.to_datetime(df["date"])
    df = df.drop(columns=["updated_at"])
    start =pd.Timestamp(start) if start else df["date"].min()
    end = pd.Timestamp(end) if end else max(df["date"].max(), pd.Timestamp(date.today()))
    idx = pd.date_range(start, end, freq="D")
    df = df.set_index("date").reindex(idx).fillna(0).rename_axis("date").reset_index()
    df["charging_h"] = df["charging_s"] / 3600
    df["ac_h"] = df["ac_s"] / 3600
    return df


def fmt_hm(seconds: float | None) -> str:
    if seconds is None or pd.isna(seconds):
        return "—"
    m = int(seconds // 60)
    return f"{m // 60}h {m % 60:02d}m"


__all__ = ["format_inr", "format_kwh"]
