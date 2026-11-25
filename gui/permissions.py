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


def enable_desktop_camera():
    """Turn on the Windows desktop-apps camera toggle for this user.

    Returns (ok, message). Does not touch the device-wide HKLM setting.
    """
    try:
        import winreg
        key = _CONSENT + r"\webcam\NonPackaged"
        winreg.CreateKey(winreg.HKEY_CURRENT_USER, key)
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key, 0,
                            winreg.KEY_SET_VALUE) as k:
            winreg.SetValueEx(k, "Value", 0, winreg.REG_SZ, "Allow")
        return True, "Windows now allows desktop apps to use the camera."
    except Exception as e:
        return False, f"Could not change the Windows setting: {e}"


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
