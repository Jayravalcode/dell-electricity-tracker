"""Headless render of every dashboard page (Streamlit AppTest).

Uses whichever database config points to. To test against seeded mock data:
    set ELT_MOCK=1 && .venv\\Scripts\\python.exe -m pytest tests\\test_dashboard.py
"""
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

APP = str(Path(__file__).resolve().parent.parent / "app.py")
PAGES = ["📊 Overview", "⚡ Live monitor", "📅 Daily tracker", "📈 Analytics",
         "🔌 Charging history", "⚙️ Settings"]


@pytest.mark.parametrize("page", PAGES)
def test_page_renders(page):
    at = AppTest.from_file(APP, default_timeout=60)
    at.run()
    assert not at.exception, at.exception
    at.sidebar.radio[0].set_value(page).run()
    assert not at.exception, [e.message for e in at.exception]
