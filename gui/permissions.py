"""Windows privacy-permission helpers with graceful non-Windows fallbacks."""

import os
import subprocess

_CONSENT = (r"Software\Microsoft\Windows\CurrentVersion"
            r"\CapabilityAccessManager\ConsentStore")


def _read(capability, sub="", hive=None):
    """Read the Value of a Consent Store key, or None when absent."""
    try:
        import winreg
        root = hive if hive is not None else winreg.HKEY_CURRENT_USER
        key = winreg.OpenKey(root, _CONSENT + "\\" + capability +
                             (("\\" + sub) if sub else ""))
        value, _ = winreg.QueryValueEx(key, "Value")
        winreg.CloseKey(key)
        return str(value).lower()
    except Exception:
        return None


def _consent_state(capability):
    try:
        import winreg
        values = [_read(capability), _read(capability, "NonPackaged"),
                  _read(capability, hive=winreg.HKEY_LOCAL_MACHINE)]
        if any(v == "deny" for v in values if v):
            return "denied"
        if any(v == "allow" for v in values if v):
            return "allowed"
    except Exception:
        pass
    return "unknown"


def camera_state():
    return _consent_state("webcam")


def microphone_state():
    return _consent_state("microphone")


def desktop_camera_state():
    """State of the crucial 'Let desktop apps access your camera' toggle."""
    try:
        import winreg
        vals = [_read("webcam", "NonPackaged"),
                _read("webcam", "NonPackaged",
                      hive=winreg.HKEY_LOCAL_MACHINE)]
        if any(v == "deny" for v in vals if v):
            return "denied"
        if "allow" in [v for v in vals if v]:
            return "allowed"
    except Exception:
        pass
    return "unknown"


# Registry state is only trustworthy when we can read it back as "allow".
# Some Windows builds keep a machine-wide (HKLM) toggle that overrides the
# per-user value; when that happens we cannot enable it without elevation,
# so we open Settings and say so instead of claiming success.
_DESKTOP_KEY = r"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\webcam\NonPackaged"


def _write_desktop_allow():
    """Write the desktop-app camera consent value for the current user."""
    import winreg
    winreg.CreateKey(winreg.HKEY_CURRENT_USER, _DESKTOP_KEY)
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _DESKTOP_KEY, 0,
                        winreg.KEY_SET_VALUE) as k:
        winreg.SetValueEx(k, "Value", 0, winreg.REG_SZ, "Allow")
    # The ConsentStore caches app capabilities; a fresh read is the only
    # reliable proof that the toggle actually took effect.
    return desktop_camera_state()


def enable_desktop_camera():
    """Reliably turn on 'Let desktop apps access your camera'.

    Writes the Consent Store value, then re-reads it. Returns
    ``(True, message)`` only when verification succeeds; otherwise opens
    Settings at the exact page and returns ``(False, message)`` so callers
    never report a false success.
    """
    try:
        state = _write_desktop_allow()
    except Exception as exc:
        state = f"error: {exc}"
    if state == "allowed":
        return True, "Windows now allows desktop apps to use the camera."
    # HKCU write was not enough (machine-wide policy / older build).
    opened = open_camera_settings()
    hint = ("Windows did not accept the automatic change. Open Settings → "
            "Privacy & security → Camera and turn ON 'Let desktop apps "
            "access your camera' (near the bottom), then press Retry.")
    if not opened:
        hint += " Settings could not be opened automatically."
    return False, hint


def enable_camera_access():
    """Public alias used by the dashboard and camera dialog."""
    return enable_desktop_camera()


def _open(uri):
    try:
        os.startfile(uri)
        return True
    except Exception:
        try:
            subprocess.Popen(["cmd", "/c", "start", "", uri], shell=False)
            return True
        except Exception:
            return False


def open_camera_settings():
    return _open("ms-settings:privacy-webcam")


def open_microphone_settings():
    return _open("ms-settings:privacy-microphone")


def camera_permission_hint():
    """Explain the exact Windows toggle, regardless of other 'On' switches."""
    state = desktop_camera_state()
    if state == "denied":
        return ("IMPORTANT: 'Let desktop apps access your camera' is OFF in "
                "Windows Settings. The other camera toggles being On is not "
                "enough. Scroll down in Settings → Privacy & security → "
                "Camera and turn that specific toggle ON, then try again. "
                "You can also press 'Enable Now' to turn it on automatically.")
    if state == "unknown":
        return ("Check Settings → Privacy & security → Camera: scroll all "
                "the way down and turn ON 'Let desktop apps access your "
                "camera'. Camera access and 'Let apps access your camera' "
                "being On is not sufficient. Close other apps using the "
                "camera, then try again.")
    return ("Windows allows desktop apps to use the camera. If no camera is "
            "found, connect a webcam, enable it in Device Manager, or close "
            "other apps that may be using it, then try again.")
