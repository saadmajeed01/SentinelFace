"""Windows privacy-permission helpers with graceful non-Windows fallbacks."""

import os
import subprocess
import sys

_CONSENT = (r"Software\Microsoft\Windows\CurrentVersion"
            r"\CapabilityAccessManager\ConsentStore")


def _consent_state(capability):
    """Return 'allowed', 'denied' or 'unknown' for a Windows capability."""
    try:
        import winreg
        results = []
        for sub in (capability, capability + r"\NonPackaged"):
            try:
                key = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                                     _CONSENT + "\\" + sub)
                value, _ = winreg.QueryValueEx(key, "Value")
                winreg.CloseKey(key)
                results.append(str(value).lower())
            except OSError:
                continue
        if any(v == "deny" for v in results):
            return "denied"
        if "allow" in results:
            return "allowed"
    except Exception:
        pass
    return "unknown"


def camera_state():
    return _consent_state("webcam")


def microphone_state():
    return _consent_state("microphone")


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
    """Short guidance tailored to the detected Windows setting."""
    state = camera_state()
    if state == "denied":
        return ("Camera access is turned OFF for desktop apps. "
                "Open Windows Settings → Privacy & security → Camera and "
                "turn on 'Let desktop apps access your camera'.")
    return ("Enable Settings → Privacy & security → Camera → "
            "'Let desktop apps access your camera', make sure no other app "
            "is using the camera, then try again.")
