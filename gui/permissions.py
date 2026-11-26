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
    """Open the Windows camera-privacy Settings page.

    Windows does NOT allow applications to flip the camera privacy toggle
    themselves (registry writes are ignored/reverted). The only reliable
    mechanism is to open ``ms-settings:privacy-webcam`` and let the user
    decide. Returns ``(False, message)`` with an explicit *Retry* prompt —
    it never claims access was granted.
    """
    if desktop_camera_state() == "allowed":
        return True, "Camera access is already enabled — press Retry."
    opened = open_camera_settings()
    if opened:
        return False, ("Settings opened. Turn ON 'Let desktop apps access "
                       "your camera' (near the bottom of the Camera page), "
                       "then press Retry.")
    return False, ("Could not open Settings automatically. Open "
                   "ms-settings:privacy-webcam, turn ON 'Let desktop apps "
                   "access your camera', then press Retry.")


def enable_camera_access():
    """Public alias used by the dashboard and camera dialog (Settings only)."""
    return enable_desktop_camera()


def wait_for_camera_access(timeout=30.0, interval=0.5, probe=None):
    """Poll the privacy state until the user enables it (or timeout).

    ``probe`` is an optional callable (e.g. a mocked camera-open) that must
    also succeed before this returns True. Used by tests/dialogs to verify
    that, once the user toggles the setting, the monitor can open the camera.
    """
    import time
    deadline = time.monotonic() + max(0.0, float(timeout))
    while time.monotonic() < deadline:
        if desktop_camera_state() == "allowed":
            if probe is None:
                return True
            try:
                probe()
                return True
            except Exception:
                pass
        time.sleep(max(0.01, float(interval)))
    return False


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
                "Press 'Enable Now' to open Settings, then press Retry.")
    if state == "unknown":
        return ("Check Settings → Privacy & security → Camera: scroll all "
                "the way down and turn ON 'Let desktop apps access your "
                "camera'. Camera access and 'Let apps access your camera' "
                "being On is not sufficient. Press 'Enable Now' to open "
                "Settings, turn that toggle ON, then press Retry.")
    return ("Windows allows desktop apps to use the camera. If no camera is "
            "found, connect a webcam, enable it in Device Manager, or close "
            "other apps that may be using it, then try again.")
