"""Tiny JSON-backed settings store for SentinelFace."""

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


def load_settings():
    data = dict(DEFAULTS)
    try:
        if SETTINGS_PATH.exists():
            with open(SETTINGS_PATH, "r", encoding="utf-8") as f:
                data.update(json.load(f))
    except Exception:
        pass
    return data


def save_settings(data):
    try:
        with open(SETTINGS_PATH, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
    except Exception:
        pass
