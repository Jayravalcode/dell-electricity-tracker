"""F. Charging history + C. Daily electricity tracker."""
from __future__ import annotations

from datetime import date, timedelta

import pandas as pd
import streamlit as st

from backend.cost_calculator import format_inr
from dashboard.common import daily_frame, fmt_hm, get_db

QUALITY_LABEL = {"estimated": "Estimated", "gap_estimate": "Gap estimate (asleep/off)",
                 "assumed": "Assumed", "measured": "Measured (smart plug)", "none": "—"}


def render_history():
    db = get_db()
    st.subheader("Charging history")
    c1, c2, c3 = st.columns([1, 1, 2])
    with c1:
        start = st.date_input("From", date.today() - timedelta(days=30), key="hist_from")
    with c2:
        end = st.date_input("To", date.today(), key="hist_to")
    df = db.df("SELECT * FROM charging_sessions WHERE substr(start_ts,1,10) BETWEEN ? AND ? "
               "ORDER BY start_ts DESC", (start.isoformat(), end.isoformat()))
    with c3:
        st.metric("Sessions in range", len(df),
                  f"{format_inr(df['cost_inr'].sum() if not df.empty else 0)} · "
                  f"{(df['energy_kwh'].sum() if not df.empty else 0):.3f} kWh", delta_color="off")
    if df.empty:
        st.info("No charging sessions in this date range.")
        return
    out = pd.DataFrame({
        "Date": df["start_ts"].str[:10],
        "Start": df["start_ts"].str[11:16],
        "End": df["end_ts"].fillna("").str[11:16].replace("", "in progress"),
        "Duration": df["duration_s"].map(fmt_hm),
        "Charging time": df["charging_s"].map(fmt_hm),
        "Start %": df["start_percent"],
        "End %": df["end_percent"],
        "Units (kWh)": df["energy_kwh"],
        "Expense (₹)": df["cost_inr"],
        "Avg wall W": df["avg_wall_w"],
        "Data quality": df["data_quality"].map(lambda q: QUALITY_LABEL.get(q, q)),
        "Ended because": df["end_reason"].fillna("—"),
    })
    st.dataframe(out, hide_index=True, use_container_width=True, column_config={
        "Start %": st.column_config.NumberColumn(format="%.0f%%"),
        "End %": st.column_config.NumberColumn(format="%.0f%%"),
        "Units (kWh)": st.column_config.NumberColumn(format="%.4f"),
        "Expense (₹)": st.column_config.NumberColumn(format="₹%.2f"),
        "Avg wall W": st.column_config.NumberColumn(format="%.1f"),
    })
    st.download_button("Download CSV", out.to_csv(index=False).encode(), "charging_sessions.csv", "text/csv")
    st.caption("A session lasts from charger connected to disconnected (including time spent at 100 %, "
               "when the laptop still draws wall power). Units are estimated wall-socket energy.")


def render_daily():
    db = get_db()
    st.subheader("Daily electricity tracker")
    c1, c2 = st.columns(2)
    with c1:
        start = st.date_input("From", date.today() - timedelta(days=30), key="daily_from")
    with c2:
        end = st.date_input("To", date.today(), key="daily_to")
    df = daily_frame(db, start, end)
    if df.empty:
        st.info("No daily data yet.")
        return
    df = df.sort_values("date", ascending=False)
    out = pd.DataFrame({
        "Date": df["date"].dt.strftime("%a %d %b %Y"),
        "Charging sessions": df["sessions"].astype(int),
        "Charging duration": df["charging_s"].map(fmt_hm),
        "Plugged-in time": df["ac_s"].map(fmt_hm),
        "Units (kWh)": df["wall_kwh"],
        "Expense (₹)": df["cost_inr"],
        "Battery operating (kWh, DC)": df["battery_out_kwh"],
    })
    st.dataframe(out, hide_index=True, use_container_width=True, column_config={
        "Units (kWh)": st.column_config.NumberColumn(format="%.4f"),
        "Expense (₹)": st.column_config.NumberColumn(format="₹%.2f"),
        "Battery operating (kWh, DC)": st.column_config.NumberColumn(
            format="%.4f", help="Measured energy used while unplugged. Informational, not costed: "
                                "it was paid for when the battery charged."),
    })
    c = st.columns(3)
    c[0].metric("Total units", f"{df['wall_kwh'].sum():.3f} kWh")
    c[1].metric("Total expense", format_inr(df["cost_inr"].sum()))
    days = max(1, len(df))
    c[2].metric("Average per day", format_inr(df["cost_inr"].sum() / days), f"{df['wall_kwh'].sum() / days * 1000:.1f} Wh/day",
                delta_color="off")
