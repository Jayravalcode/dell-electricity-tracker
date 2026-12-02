"""Windows toast notifications with no extra dependencies (uses PowerShell + WinRT)."""
from __future__ import annotations

import logging
import subprocess

log = logging.getLogger(__name__)

# PowerShell's own AppUserModelID is registered on every Windows 10/11 install,
# so toasts show without registering a custom app.
_APP_ID = r"{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe"

_TEMPLATE = r"""
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null
$x = New-Object Windows.Data.Xml.Dom.XmlDocument
$x.LoadXml('<toast><visual><binding template="ToastGeneric"><text>{title}</text><text>{msg}</text></binding></visual></toast>')
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('{app}').Show([Windows.UI.Notifications.ToastNotification]::new($x))
"""


def _xml_escape(s: str) -> str:
    return (s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;").replace("'", "&apos;"))  # no raw ' inside the PS string


class WindowsNotifier:
    def send(self, title: str, msg: str) -> None:
        script = (_TEMPLATE.replace("{title}", _xml_escape(title))
                  .replace("{msg}", _xml_escape(msg)).replace("{app}", _APP_ID))
        subprocess.Popen(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


class LogNotifier:
    """Used in tests / mock mode: records messages instead of showing toasts."""

    def __init__(self):
        self.sent: list[tuple[str, str]] = []

    def send(self, title: str, msg: str) -> None:
        self.sent.append((title, msg))
        log.info("[notification] %s: %s", title, msg)
