"""Dell Laptop Electricity Tracker - Streamlit dashboard.

    streamlit run app.py              (real data; run.bat also starts the collector)
    set ELT_MOCK=1 && streamlit run app.py   (mock database)
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import streamlit as st  # noqa: E402

from config import settings as cfg  # noqa: E402

st.set_page_config(page_title="Laptop Electricity Tracker", page_icon="⚡", layout="wide")

from dashboard import analytics, charging_history, live_monitor, overview  # noqa: E402
from dashboard import settings as settings_page  # noqa: E402
from dashboard.common import collector_status, get_db, inject_css, start_collector  # noqa: E402

inject_css()
db = get_db()

PAGES = {
    "📊 Overview": overview.render,
    "⚡ Live monitor": live_monitor.render,
    "📅 Daily tracker": charging_history.render_daily,
    "📈 Analytics": analytics.render,
    "🔌 Charging history": charging_history.render_history,
    "⚙️ Settings": settings_page.render,
}

with st.sidebar:
    st.markdown(f"## ⚡ {cfg.APP_NAME}")
    st.caption(cfg.LOCATION_LABEL)
    # bookmarkable pages: ?page=overview | live | daily | analytics | history | settings
    slugs = dict(zip(["overview", "live", "daily", "analytics", "history", "settings"], PAGES))
    start = list(PAGES).index(slugs.get(st.query_params.get("page", ""), "📊 Overview"))
    page = st.radio("Navigate", list(PAGES), index=start, label_visibility="collapsed")
    st.divider()
    fresh, live_t, live = collector_status(db)
    if fresh:
        st.success(f"Collector running · {live_t:%H:%M:%S}", icon="🟢")
    else:
        st.error("Collector not running" + (f" (last seen {live_t:%d %b %H:%M})" if live_t else ""), icon="🔴")
        if st.button("Start collector", use_container_width=True):
            start_collector(mock=cfg.MOCK_MODE)
            st.toast("Collector starting… data appears within a few seconds.")
    s = db.get_settings()
    st.caption(f"Tariff ₹{s['tariff_per_kwh']:.2f}/kWh · poll {s['poll_interval_s']} s")
    if cfg.MOCK_MODE:
        st.warning("MOCK MODE - simulated data, separate database.", icon="🧪")
    st.caption(f"DB: `{cfg.DB_PATH.name}`")

if cfg.MOCK_MODE:
    st.markdown('<div class="warnbox"><b>MOCK MODE.</b> All values on this dashboard are simulated '
                'for testing and are not readings from your laptop.</div>', unsafe_allow_html=True)

PAGES[page]()
