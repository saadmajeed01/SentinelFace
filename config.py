"""
SentinelFace - configuration and constants.

Central place for branding, paths, and tunable defaults so the application
can be rebranded or retargeted by editing this single file.
"""

import os
from pathlib import Path

# ------------------------------------------------------------------ branding
APP_NAME = "SentinelFace"
APP_DISPLAY = "SentinelFace"
APP_DESCRIPTION = "Face-aware security monitor for your laptop"
ORGANIZATION = "SentinelFace"
ORGANIZATION_DOMAIN = "sentinelface.local"

# ------------------------------------------------------------------ paths
APP_DIR = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "SentinelFace"
LEGACY_DIR = Path.home() / "SecurityCam"
RECORD_DIR = APP_DIR / "Recordings"
LOG_FILE = APP_DIR / "sentinel.log"
PID_FILE = APP_DIR / "sentinel.pid"
MODELS_DIR = APP_DIR / "models"
OWNER_PATH = APP_DIR / "owner.npz"
FACES_DIR = APP_DIR / "faces"          # per-person thumbnail crops
SNAPSHOTS_DIR = APP_DIR / "snapshots"   # intruder snapshots (timestamped frames)
SHORTCUT_NAME = "SentinelFace.lnk"

MODELS_DIR.mkdir(parents=True, exist_ok=True)
RECORD_DIR.mkdir(parents=True, exist_ok=True)
FACES_DIR.mkdir(parents=True, exist_ok=True)
SNAPSHOTS_DIR.mkdir(parents=True, exist_ok=True)
CAMERA_INDEX = 0

APP_DIR.mkdir(parents=True, exist_ok=True)

# Face models (OpenCV Zoo)
YUNET_NAME = "face_detection_yunet_2023mar.onnx"
SFACE_NAME = "face_recognition_sface_2021dec.onnx"
MODEL_URLS = {
    YUNET_NAME:
        "https://media.githubusercontent.com/media/opencv/opencv_zoo/main/"
        "models/face_detection_yunet/face_detection_yunet_2023mar.onnx",
    SFACE_NAME:
        "https://media.githubusercontent.com/media/opencv/opencv_zoo/main/"
        "models/face_recognition_sface/face_recognition_sface_2021dec.onnx",
}

# ------------------------------------------------------------------ runtime
STALE_SECONDS = 10.0        # stop recording this long after last stranger
CYCLE_SECONDS = 5.0         # idle gap between camera samples
SAMPLE_FRAMES = 8           # frames captured per idle sample
MIN_SAMPLE_HITS = 2         # triggering frames inside one sample to start
CAM_FPS = 20                # camera video framerate
SCR_FPS = 10                # screen video framerate
SCREEN_SIZE = (1280, 720)   # recorded screen resolution
MAX_BAD_READS = 50          # give up on a camera that stops delivering frames
AUDIO_MAX_SECONDS = 900     # cap the in-memory audio buffer (15 min)

# Enrollment defaults (dynamic count replaces the old hard limit of 4)
DEFAULT_PEOPLE = 1
MIN_PERSON_SAMPLES = 20
NEAR_DUPLICATE = 0.98

# Detection sensitivity presets (mapped to SFace cosine threshold range)
# Lower = stricter (fewer false positives, stricter matching)
SENSITIVITY_PRESETS = {
    "Low (strict)": 0.45,
    "Medium (balanced)": 0.34,
    "High (sensitive)": 0.25,
}

# Camera consent helper (Microsoft Store Python has package-identity consent)
SYSTEM_PYTHONW = Path(
    "C:\\Users\\Saad\\AppData\\Local\\Microsoft\\WindowsApps\\"
    "PythonSoftwareFoundation.Python.3.13_qbz5n2kfra8p0\\pythonw.exe"
)

FROZEN = __import__("sys").getfrozen() if hasattr(__import__("sys"), "getfrozen") else bool(
    getattr(__import__("sys"), "frozen", False)
)

def is_frozen():
    return getattr(__import__("sys"), "frozen", False)
