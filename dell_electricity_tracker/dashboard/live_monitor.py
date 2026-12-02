"""B. Live laptop monitoring (auto-refreshing fragment)."""
from __future__ import annotations

from datetime import datetime, timedelta

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from backend.system_monitor import format_duration
from dashboard.common import (SERIES1, badge, battery_bar, collector_status, get_db, kpi,
                              style_fig)


def _row(label, value, quality=None):
    return f"<tr><td style='color:#9c9c9c;padding:4px 12px 4px 0'>{label}</td>" \
           f"<td style='padding:4px 0'><b>{value}</b> {badge(quality) if quality else ''}</td></tr>"


def _w(v):
    return "—" if v is None else f"{v:.2f} W"


def render():
    db = get_db()
    refresh = int(db.get_settings()["dashboard_refresh_s"])
    st.subheader("Live laptop monitoring")
    st.caption(f"Auto-refreshes every {refresh} s. The collector reads hardware every "
               f"{db.get_settings()['poll_interval_s']} s and writes to the database every "
               f"{db.get_settings()['storage_interval_s']} s.")
    _live(refresh)


def _live_body():
    db = get_db()
    s = db.get_settings()
    fresh, live_t, live = collector_status(db)
    if not live:
        st.warning("No live data yet - start the collector from the sidebar.")
        return
    if not fresh:
        st.error(f"Collector heartbeat is stale (last update {live_t:%d %b %H:%M:%S}). "
                 "Showing the last known values.")
    r, est, sess = live.get("reading", {}), live.get("estimate", {}), live.get("session")
    sysd = live.get("system", {})
    on_ac, charging = bool(r.get("ac_online")), bool(r.get("charging"))

    left, right = st.columns([1.1, 1])
    with left:
        st.markdown("**Battery**")
        battery_bar(r.get("percent"), charging)
        status = "⚡ Charging" if (on_ac and charging) else ("🔌 Plugged in, not charging" if on_ac else "🔋 Discharging (on battery)")
        st.markdown(f"### {status}")
        c = st.columns(3)
        with c[0]:
            if on_ac:
                kpi("Wall power", _w(est.get("wall_w")), "estimated grid draw", est.get("quality"))
            else:
                kpi("Grid power", "0.00 W", "not plugged in", "none")
        with c[1]:
            dur = sess["duration_s"] if sess else None
            kpi("Charging session", format_duration(dur) if sess else "—",
                f"from {sess['start_percent']:.0f}% at {sess['start_ts'][11:16]}" if sess and sess.get("start_percent") is not None else "")
        with c[2]:
            kpi("Laptop uptime", format_duration(sysd.get("uptime_s")),
                f"booted {sysd.get('boot_time', '')[:16].replace('T', ' ')}")

    with right:
        st.markdown("**Power breakdown**")
        full, design = r.get("full_wh"), s.get("battery_design_wh")
        health = f"{full / design:.0%} of design ({full:.2f} / {design:.2f} Wh)" if full and design else "—"
        rows = [
            _row("Battery charge rate (into battery)", _w(r.get("charge_rate_w")), "measured" if r.get("charge_rate_w") is not None else None),
            _row("Battery discharge rate (laptop on battery)", _w(r.get("discharge_rate_w")), "measured" if r.get("discharge_rate_w") is not None else None),
            _row("System load (running laptop)", _w(est.get("system_w")), est.get("system_quality")),
            _row("Adapter efficiency", f"{live.get('model', {}).get('efficiency', 0):.0%}", "assumed"),
            _row("<b>Wall power from socket</b>", _w(est.get("wall_w")), est.get("quality")),
            _row("CPU load", f"{live.get('cpu_percent') or 0:.0f}%", "measured"),
            _row("Battery voltage", f"{r['voltage_v']:.2f} V" if r.get("voltage_v") else "—", "measured" if r.get("voltage_v") else None),
            _row("Battery health", health, None),
            _row("Telemetry source", (r.get("source") or "—").upper(), None),
            _row("Last successful hardware reading", (live.get("last_ok_ts") or "—"), None),
        ]
        st.markdown(f"<table>{''.join(rows)}</table>", unsafe_allow_html=True)
        if est.get("notes"):
            st.caption(" · ".join(est["notes"]))
        if full and design and full / design < 0.4:
            st.markdown(f'<div class="warnbox">The battery reports a full-charge capacity of only '
                        f'{full:.2f} Wh versus a design capacity of {design:.2f} Wh. It is either heavily worn '
                        'or the firmware is mis-reporting capacity. Either way, little energy goes into the '
                        'battery; most wall power runs the laptop directly.</div>', unsafe_allow_html=True)

    since = (datetime.now() - timedelta(hours=6)).strftime("%Y-%m-%d %H:%M:%S")
    df = db.df("SELECT ts, est_wall_w, battery_percent FROM battery_readings WHERE ts >= ? ORDER BY ts", (since,))
    if len(df) > 1:
        df["ts"] = pd.to_datetime(df["ts"])
        fig = go.Figure(go.Scatter(x=df["ts"], y=df["est_wall_w"], mode="lines", line_color=SERIES1,
                                   line_shape="hv", name="Wall power",
                                   hovertemplate="%{x|%H:%M}<br>%{y:.1f} W<extra></extra>"))
        st.plotly_chart(style_fig(fig, 240, "W").update_layout(
            title="Estimated wall power — last 6 hours (0 W = on battery)"), use_container_width=True)
    if live.get("events"):
        with st.expander("Recent collector events"):
            for e in reversed(live["events"]):
                st.text(e)


def _live(refresh: int):
    st.fragment(run_every=refresh)(_live_body)()
