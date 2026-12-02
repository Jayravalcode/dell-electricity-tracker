"""F. Settings page (tariff, refresh, power model, budgets, retention, notifications, smart plug)."""
from __future__ import annotations

from datetime import date

import streamlit as st

from backend.cost_calculator import format_inr
from config.settings import HISTORICAL_BILLS
from dashboard.common import get_db


def render():
    db = get_db()
    s = db.get_settings()
    st.subheader("Settings")

    with st.form("settings"):
        st.markdown("#### 💰 Electricity tariff & budgets")
        c = st.columns(3)
        tariff = c[0].number_input("Tariff (₹ per kWh / unit)", 0.0, 50.0, float(s["tariff_per_kwh"]), 0.01,
                                   help="Tip: total bill amount ÷ total units from your recent electricity "
                                        "bills gives your average cost per unit (not the marginal slab rate).")
        monthly = c[1].number_input("Monthly budget (₹)", 0.0, 100000.0, float(s["monthly_budget_inr"]), 10.0)
        daily = c[2].number_input("Daily budget (₹)", 0.0, 10000.0, float(s["daily_budget_inr"]), 0.5)

        st.markdown("#### ⏱️ Refresh & storage")
        c = st.columns(4)
        poll = c[0].number_input("Hardware poll interval (s)", 2, 60, int(s["poll_interval_s"]),
                                 help="3–5 s recommended.")
        store = c[1].number_input("Database write interval (s)", 15, 900, int(s["storage_interval_s"]),
                                  help="Energy is accumulated in memory and written once per interval.")
        dash = c[2].number_input("Dashboard refresh (s)", 2, 60, int(s["dashboard_refresh_s"]))
        retention = c[3].number_input("Keep raw readings (days)", 0, 3650, int(s["retention_days_readings"]),
                                      help="Raw battery snapshots older than this are deleted. Energy/cost "
                                           "history is always kept. 0 = keep forever.")

        st.markdown("#### ⚙️ Power-estimation assumptions")
        st.caption("Used for the part of wall power Windows cannot measure: the running laptop's own draw while "
                   "plugged in. Battery charge/discharge rates are always measured.")
        c = st.columns(4)
        idle = c[0].number_input("System idle power (W)", 1.0, 100.0, float(s["system_idle_w"]), 0.5)
        mx = c[1].number_input("System full-load power (W)", 2.0, 200.0, float(s["system_max_w"]), 0.5)
        eff = c[2].number_input("Adapter efficiency", 0.5, 1.0, float(s["adapter_efficiency"]), 0.01)
        fallback = c[3].number_input("Fallback wattage when no telemetry (W)", 1.0, 200.0,
                                     float(s["fallback_ac_w"]), 1.0)
        c = st.columns(3)
        use_cal = c[0].toggle("Auto-calibrate from on-battery measurements", bool(s["use_calibration"]))
        gap = c[1].toggle("Estimate charging while asleep / off", bool(s["estimate_gap_charging"]))
        design = c[2].number_input("Battery design capacity (Wh)", 1.0, 200.0, float(s["battery_design_wh"]), 0.1)
        if s.get("calib_idle_w"):
            st.info(f"Calibration from {s.get('calib_samples')} on-battery readings: idle ≈ {s['calib_idle_w']:.1f} W, "
                    f"full load ≈ {s['calib_max_w']:.1f} W (R² {s.get('calib_r2') or '—'}, updated {s.get('calib_updated')}).")
        else:
            st.caption("Calibration needs ≥30 readings taken while unplugged. Use the laptop on battery for a while.")

        st.markdown("#### 🔔 Notifications")
        c = st.columns(6)
        n_all = c[0].toggle("Enabled", bool(s["notifications_enabled"]))
        n1 = c[1].checkbox("Charging started", bool(s["notify_charging_started"]))
        n2 = c[2].checkbox("Charging stopped", bool(s["notify_charging_stopped"]))
        n3 = c[3].checkbox("Battery full", bool(s["notify_battery_full"]))
        n4 = c[4].checkbox("Daily budget", bool(s["notify_daily_budget"]))
        n5 = c[5].checkbox("Monthly budget", bool(s["notify_monthly_budget"]))

        st.markdown("#### 🔌 Smart plug (optional - gives MEASURED wall power)")
        c = st.columns([1, 1, 3, 1.4])
        sp_on = c[0].toggle("Use smart plug", bool(s["smart_plug_enabled"]))
        sp_type = c[1].selectbox("Type", ["none", "http_json"], ["none", "http_json"].index(s["smart_plug_type"])
                                 if s["smart_plug_type"] in ("none", "http_json") else 0)
        sp_url = c[2].text_input("Status URL", s["smart_plug_url"],
                                 placeholder="http://192.168.1.50/rpc/Switch.GetStatus?id=0")
        sp_field = c[3].text_input("JSON field (dot path)", s["smart_plug_json_field"], placeholder="apower")

        if st.form_submit_button("Save settings", type="primary"):
            db.set_settings({
                "tariff_per_kwh": tariff, "monthly_budget_inr": monthly, "daily_budget_inr": daily,
                "poll_interval_s": poll, "storage_interval_s": store, "dashboard_refresh_s": dash,
                "retention_days_readings": retention, "system_idle_w": idle, "system_max_w": max(mx, idle + 1),
                "adapter_efficiency": eff, "fallback_ac_w": fallback, "use_calibration": use_cal,
                "estimate_gap_charging": gap, "battery_design_wh": design,
                "notifications_enabled": n_all, "notify_charging_started": n1, "notify_charging_stopped": n2,
                "notify_battery_full": n3, "notify_daily_budget": n4, "notify_monthly_budget": n5,
                "smart_plug_enabled": sp_on, "smart_plug_type": sp_type, "smart_plug_url": sp_url,
                "smart_plug_json_field": sp_field,
            })
            st.success("Saved. The collector picks up changes within 30 seconds. Changing the tariff affects "
                       "new readings only - use 'Recalculate history' below to re-price old data.")
            if sp_on:
                st.warning("Restart the collector (or the app) to connect to the smart plug.")

    st.markdown("#### ♻️ Recalculate historical costs")
    st.caption("History keeps the tariff that applied when it was recorded. Only do this if you want old "
               "records re-priced at the current tariff.")
    c = st.columns([1, 1, 2])
    since = c[0].date_input("Re-price records from", date(date.today().year, 1, 1))
    confirm = c[1].checkbox("I understand this rewrites costs")
    if c[2].button(f"Recalculate at ₹{s['tariff_per_kwh']:.2f}/kWh", disabled=not confirm):
        n = db.recalculate_costs(float(s["tariff_per_kwh"]), since)
        st.success(f"Re-priced {n} ledger intervals.")

    if not HISTORICAL_BILLS:
        st.caption("Add your electricity bills in config/local_settings.py (see local_settings.example.py) "
                   "to see your average cost per unit here.")
        return
    with st.expander("Your electricity bill history (source of the default tariff)"):
        tot_u = sum(b["units"] for b in HISTORICAL_BILLS)
        tot_b = sum(b["bill"] for b in HISTORICAL_BILLS)
        st.table([{"Month": b["month"], "Units": b["units"], "Bill": format_inr(b["bill"]),
                   "₹/unit": f"{b['bill'] / b['units']:.2f}"} for b in HISTORICAL_BILLS] +
                 [{"Month": "Total", "Units": tot_u, "Bill": format_inr(tot_b), "₹/unit": f"{tot_b / tot_u:.2f}"}])
