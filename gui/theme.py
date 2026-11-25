"""Theme helpers: follow Windows Light/Dark mode or use a manual override."""

import os

DARK = "dark"
LIGHT = "light"
SYSTEM = "system"
CHOICES = ((SYSTEM, "System Default"), (DARK, "Dark"), (LIGHT, "Light"))


def system_theme():
    """Return 'dark' or 'light' from the Windows personalisation setting."""
    try:
        import winreg
        key = winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize")
        value, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
        winreg.CloseKey(key)
        return LIGHT if int(value) else DARK
    except Exception:
        # Non-Windows or registry unavailable: stay with the app default
        return DARK


def resolve_theme(selection):
    """Map a settings value to an actual stylesheet name."""
    return system_theme() if selection == SYSTEM else (
        LIGHT if selection == LIGHT else DARK)
