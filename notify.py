"""Windows notifications (toasts) for Suivi Colis, with no extra package.

The app registers its own name and icon under HKCU\\Software\\Classes\\AppUserModelId,
so the toast shows "Suivi Colis" instead of "Windows PowerShell", then PowerShell
(always present) asks Windows to display it.
"""
import os
import subprocess
import sys
import winreg
from xml.sax.saxutils import escape

APP_ID = "SuiviColis.App"
TOAST_PS = (
    "[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType=WindowsRuntime] > $null;"
    "[Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType=WindowsRuntime] > $null;"
    "$x = New-Object Windows.Data.Xml.Dom.XmlDocument; $x.LoadXml($env:TOAST_XML);"
    "[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($env:TOAST_APP)"
    ".Show([Windows.UI.Notifications.ToastNotification]::new($x))"
)
_registered = False


def _icon() -> str:
    """colis.png sits next to the installed exe (see build_exe.py); none when run from sources."""
    folder = os.path.dirname(sys.executable) if getattr(sys, "frozen", False) else os.path.dirname(__file__)
    path = os.path.join(folder, "colis.png")
    return path if os.path.isfile(path) else ""


def _register():
    global _registered
    if _registered:
        return
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, rf"Software\Classes\AppUserModelId\{APP_ID}") as k:
        winreg.SetValueEx(k, "DisplayName", 0, winreg.REG_SZ, "Suivi Colis")
        icon = _icon()
        if icon:
            winreg.SetValueEx(k, "IconUri", 0, winreg.REG_SZ, icon)
    _registered = True


def toast(title: str, body: str = ""):
    """Show a notification without waiting; never raises (a missed toast must not break a refresh)."""
    try:
        _register()
        xml = ("<toast><visual><binding template='ToastGeneric'>"
               f"<text>{escape(title)}</text><text>{escape(body)}</text>"
               "</binding></visual><audio src='ms-winsoundevent:Notification.Default'/></toast>")
        env = {**os.environ, "TOAST_XML": xml, "TOAST_APP": APP_ID}
        subprocess.Popen(["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", TOAST_PS],
                         env=env, creationflags=subprocess.CREATE_NO_WINDOW)
    except Exception:
        pass
