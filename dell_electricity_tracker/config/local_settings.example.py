"""Copy this file to config/local_settings.py (git-ignored) and fill in your own values.

Your electricity bills are used to work out an average cost per unit:
    tariff = total bill amount / total units
"""

LOCATION_LABEL = "My laptop · My electricity provider · INR"

HISTORICAL_BILLS = [
    # {"month": "January", "units": 300, "bill": 2400.00},
    # {"month": "February", "units": 280, "bill": 2250.00},
]

LOCAL_DEFAULTS = {
    # "tariff_per_kwh": 8.00,        # your average cost per unit (kWh)
    # "battery_design_wh": 42.0,     # from: powercfg /batteryreport
}
