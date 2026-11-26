"""Tiny JSON-backed settings store for SentinelFace (validated, fail-safe)."""

import json

import config

SETTINGS_PATH = config.APP_DIR / "settings.json"

DEFAULTS = {
    "sensitivity": 0.34,
    "audio_alerts": True,
    "visual_alerts": True,
    "cycle_seconds": config.CYCLE_SECONDS,
    "stale_seconds": config.STALE_SECONDS,
    "auto_start": False,
    "theme": "system",
    "camera_index": 0,
}

_THEMES = ("system", "dark", "light")


def _as_number(value, default, low, high, integer=False):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if number != number or number in (float("inf"), float("-inf")):
        return default
    number = max(low, min(high, number))
    return int(number) if integer else number


def _as_bool(value, default):
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value) if isinstance(value, (int, float)) else default


def validate_settings(data):
    """Return a safe, typed settings dict; unknown keys are discarded.

    Every value is clamped to its supported range, so a tampered or
    hand-edited settings.json can never disable monitoring or make the
    sensitivity threshold meaningless.
    """
    data = data if isinstance(data, dict) else {}
    return {
        "sensitivity": round(_as_number(
            data.get("sensitivity", DEFAULTS["sensitivity"]), 0.34, 0.25, 0.42), 3),
        "audio_alerts": _as_bool(data.get("audio_alerts"), True),
        "visual_alerts": _as_bool(data.get("visual_alerts"), True),
        "cycle_seconds": _as_number(
            data.get("cycle_seconds", config.CYCLE_SECONDS),
            config.CYCLE_SECONDS, 1.0, 60.0),
        "stale_seconds": _as_number(
            data.get("stale_seconds", config.STALE_SECONDS),
            config.STALE_SECONDS, 3.0, 120.0),
        "auto_start": _as_bool(data.get("auto_start"), False),
        "theme": (str(data.get("theme", "system")).lower()
                  if str(data.get("theme", "system")).lower() in _THEMES
                  else "system"),
        "camera_index": _as_number(data.get("camera_index", 0), 0, 0, 16,
                                   integer=True),
    }


def load_settings():
    data = dict(DEFAULTS)
    try:
        if SETTINGS_PATH.exists():
            with open(SETTINGS_PATH, "r", encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, dict):
                data.update(raw)
    except Exception:
        pass
    return validate_settings(data)


def save_settings(data):
    safe = validate_settings(data)
    try:
        SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
        with open(SETTINGS_PATH, "w", encoding="utf-8") as f:
            json.dump(safe, f, indent=2)
        try:
            import security
            security.harden(SETTINGS_PATH)
        except Exception:
            pass
    except Exception:
        pass
    return safe
