"""D. Weekly and monthly analytics."""
from __future__ import annotations

from datetime import date, timedelta

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from backend.cost_calculator import format_inr
from dashboard.common import SERIES1, SERIES2, daily_frame, date_axis, get_db, style_fig


def _bar(x, y, title, money=False, unit="", hover_fmt=".3f", height=300):
    fig = go.Figure(go.Bar(x=x, y=y, marker_color=SERIES1, marker_cornerradius=4,
                           hovertemplate=f"%{{x}}<br>{'₹' if money else ''}%{{y:{hover_fmt}}} {unit}<extra></extra>"))
    return style_fig(fig, height, None if money else unit, money).update_layout(title=title)


def render():
    db = get_db()
    st.subheader("Weekly & monthly analytics")
    rng = st.segmented_control("Range", ["7 days", "30 days", "90 days", "1 year", "All"], default="30 days")
    days = {"7 days": 7, "30 days": 30, "90 days": 90, "1 year": 365}.get(rng)
    start = date.today() - timedelta(days=days - 1) if days else None
    df = daily_frame(db, start, date.today())
    if df.empty or df["wall_kwh"].sum() == 0 and df["battery_out_kwh"].sum() == 0:
        st.info("Not enough history yet. Charts fill in as the collector runs.")
        return

    c = st.columns(4)
    c[0].metric("Units in range", f"{df['wall_kwh'].sum():.3f} kWh")
    c[1].metric("Expense in range", format_inr(df["cost_inr"].sum()))
    active = df[df["monitored_s"] > 0]
    c[2].metric("Avg / monitored day", format_inr(active["cost_inr"].mean() if len(active) else 0))
    c[3].metric("Charging hours", f"{df['charging_h'].sum():.1f} h")

    l, r = st.columns(2)
    with l:
        st.plotly_chart(date_axis(_bar(df["date"], df["wall_kwh"], "Daily electricity consumption (kWh)",
                                       unit="kWh", hover_fmt=".4f"), len(df)), use_container_width=True)
    with r:
        st.plotly_chart(date_axis(_bar(df["date"], df["cost_inr"], "Daily electricity expense", money=True,
                                       hover_fmt=".2f"), len(df)), use_container_width=True)

    full = daily_frame(db)
    w = full.copy()
    w["week"] = w["date"] - pd.to_timedelta(w["date"].dt.day_of_week, unit="D")
    wk = w.groupby("week", as_index=False)[["cost_inr", "wall_kwh"]].sum().tail(12)
    wk["label"] = wk["week"].dt.strftime("Wk of %d %b")
    m = full.copy()
    m["month"] = m["date"].dt.to_period("M").dt.to_timestamp()
    mo = m.groupby("month", as_index=False)[["cost_inr", "wall_kwh"]].sum().tail(12)
    mo["label"] = mo["month"].dt.strftime("%b %Y")

    l, r = st.columns(2)
    with l:
        st.plotly_chart(_bar(wk["label"], wk["cost_inr"], "Weekly electricity expense (last 12 weeks)",
                             money=True, hover_fmt=".2f"), use_container_width=True)
    with r:
        st.plotly_chart(_bar(mo["label"], mo["cost_inr"], "Monthly electricity expense (last 12 months)",
                             money=True, hover_fmt=".2f"), use_container_width=True)

    l, r = st.columns(2)
    with l:
        fig = go.Figure()
        fig.add_scatter(x=df["date"], y=df["charging_h"], mode="lines+markers", name="Charging",
                        line_color=SERIES1, marker_size=8,
                        hovertemplate="%{x|%d %b}: %{y:.2f} h<extra>Charging</extra>")
        fig.add_scatter(x=df["date"], y=df["ac_h"], mode="lines+markers", name="Plugged in",
                        line_color=SERIES2, marker_size=8,
                        hovertemplate="%{x|%d %b}: %{y:.2f} h<extra>Plugged in</extra>")
        st.plotly_chart(date_axis(style_fig(fig, 300, "hours"), len(df)).update_layout(title="Charging duration trend"),
                        use_container_width=True)
    with r:
        cum = full[["date", "wall_kwh"]].copy()
        cum["cum"] = cum["wall_kwh"].cumsum()
        fig = go.Figure(go.Scatter(x=cum["date"], y=cum["cum"], mode="lines", line_color=SERIES1,
                                   fill="tozeroy", fillcolor="rgba(51,140,237,0.15)",
                                   hovertemplate="%{x|%d %b %Y}<br>%{y:.3f} kWh total<extra></extra>"))
        st.plotly_chart(style_fig(fig, 300, "kWh").update_layout(title="Historical electricity usage (cumulative)"),
                        use_container_width=True)

    # data-quality split for transparency
    q = db.df("SELECT data_quality, SUM(wall_kwh) kwh, SUM(cost_inr) cost FROM electricity_consumption "
              "WHERE substr(start_ts,1,10) >= ? GROUP BY data_quality",
              ((start or date(2000, 1, 1)).isoformat(),))
    q = q[q["kwh"] > 0]
    if not q.empty:
        st.markdown("**Where the numbers come from (this range)**")
        q["share"] = 100 * q["kwh"] / q["kwh"].sum()
        st.dataframe(q.rename(columns={"data_quality": "Data quality", "kwh": "kWh", "cost": "₹", "share": "Share"}),
                     hide_index=True, column_config={
                         "kWh": st.column_config.NumberColumn(format="%.4f"),
                         "₹": st.column_config.NumberColumn(format="₹%.2f"),
                         "Share": st.column_config.ProgressColumn(format="%.0f%%", min_value=0, max_value=100)})
        st.caption("estimated = measured battery charge rate + modelled system load; gap_estimate = battery % "
                   "gained while asleep/off; assumed = fixed fallback wattage; measured = smart plug.")

    with st.expander("Show data table"):
        st.dataframe(df[["date", "sessions", "charging_h", "ac_h", "wall_kwh", "cost_inr"]], hide_index=True)
