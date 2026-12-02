"""A. Overview dashboard."""
from __future__ import annotations

from datetime import date, timedelta

import plotly.graph_objects as go
import streamlit as st

from backend.cost_calculator import format_inr, format_kwh, monthly_projection
from dashboard.common import (SERIES1, collector_status, daily_frame, date_axis, fmt_hm, get_db, kpi,
                              period_bounds, style_fig)


def render():
    db = get_db()
    s = db.get_settings()
    fresh, live_t, live = collector_status(db)
    b = period_bounds()
    today, week, month = (db.totals_between(*b[k]) for k in ("today", "week", "month"))

    # include energy measured since the last ledger write (< storage interval)
    pending_kwh = (live.get("pending_wh", 0) or 0) / 1000 if fresh else 0
    tariff = s["tariff_per_kwh"]
    t_kwh = today["kwh"] + pending_kwh
    t_cost = today["cost"] + pending_kwh * tariff
    w_cost = week["cost"] + pending_kwh * tariff
    m_cost = month["cost"] + pending_kwh * tariff

    r = live.get("reading", {}) if fresh else {}
    est = live.get("estimate", {}) if fresh else {}
    sess = live.get("session") if fresh else None
    on_ac = bool(r.get("ac_online"))

    st.subheader("Overview")
    c = st.columns(4)
    with c[0]:
        kpi("Today's consumption", format_kwh(t_kwh), f"{t_kwh:.4f} units (kWh)", "estimated")
    with c[1]:
        kpi("Today's expense", format_inr(t_cost), f"at ₹{tariff:.2f}/unit", "estimated")
    with c[2]:
        pct = r.get("percent")
        kpi("Battery", f"{pct:.0f}%" if pct is not None else "—",
            (f"{r.get('remaining_wh') or 0:.2f} / {r.get('full_wh') or 0:.2f} Wh" if r.get("full_wh") else ""),
            "measured" if pct is not None else None)
    with c[3]:
        if not fresh:
            status, sub = "Unknown", "collector not running"
        elif on_ac and r.get("charging"):
            status, sub = "⚡ Charging", f"since {sess['start_ts'][11:16]}" if sess else ""
        elif on_ac:
            status, sub = "🔌 Plugged in", "battery full / not charging"
        else:
            status, sub = "🔋 On battery", "no grid electricity drawn"
        kpi("Charging status", status, sub)

    c = st.columns(4)
    with c[0]:
        if est:
            if on_ac:
                kpi("Current power (wall)", f"{est['wall_w']:.1f} W", "drawn from socket", est["quality"])
            else:
                kpi("Current power (battery)", f"{(est.get('battery_out_w') or 0):.1f} W",
                    "laptop operating draw; 0 W from grid", est.get("system_quality"))
        else:
            kpi("Current power", "—", "no live data")
    with c[1]:
        kpi("Charging time today", fmt_hm(today["charging_s"]), f"plugged in {fmt_hm(today['ac_s'])}")
    with c[2]:
        kpi("This week", format_inr(w_cost), f"{week['kwh']:.3f} kWh · since {b['week'][0]:%a %d %b}", "estimated")
    with c[3]:
        proj = monthly_projection(m_cost, date.today())
        kpi("This month", format_inr(m_cost), f"projected {format_inr(proj)} · budget {format_inr(s['monthly_budget_inr'])}",
            "estimated")

    # budget progress
    budget = s["monthly_budget_inr"] or 0
    if budget:
        st.progress(min(1.0, m_cost / budget), text=f"Monthly budget used: {format_inr(m_cost)} of "
                    f"{format_inr(budget)} ({m_cost / budget:.0%})")

    # last 14 days
    df = daily_frame(db, date.today() - timedelta(days=13), date.today())
    if not df.empty:
        fig = go.Figure(go.Bar(x=df["date"], y=df["cost_inr"], marker_color=SERIES1,
                               marker_cornerradius=4, name="Expense",
                               customdata=df[["wall_kwh", "charging_h"]],
                               hovertemplate="%{x|%a %d %b}<br>₹%{y:.2f}<br>%{customdata[0]:.3f} kWh"
                                             "<br>charging %{customdata[1]:.1f} h<extra></extra>"))
        st.plotly_chart(date_axis(style_fig(fig, 280, money=True), 14).update_layout(
            title="Daily electricity expense — last 14 days"), use_container_width=True)
    else:
        st.info("No history yet. Data appears after the collector has been running for a minute.")

    st.markdown(
        '<div class="note"><b>How to read these numbers.</b> Battery %, charge rate and discharge rate are '
        '<b>measured</b> by the battery fuel gauge. Your Dell does not report how much power it draws from the '
        'wall socket, so wall power is <b>estimated</b> as (measured battery charge rate + modelled system load) '
        '÷ adapter efficiency. Electricity is only counted while the charger is connected; time on battery '
        'is paid for when the battery is recharged, so it is never counted twice. For true measured wall '
        'power, connect a smart plug (Settings).</div>', unsafe_allow_html=True)
