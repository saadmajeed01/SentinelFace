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

# ------------------------------------------------------------------ checkout
# No checkout URL is invented. Deployments set SENTINELFACE_CHECKOUT_URL (or
# CHECKOUT_URL) to the real vendor storefront; the Upgrade button stays honest
# when it is missing.
CHECKOUT_URL = os.environ.get("SENTINELFACE_CHECKOUT_URL", "").strip()


def checkout_url() -> str:
    """Configured upgrade URL, or an empty string when none was provided."""
    return os.environ.get("SENTINELFACE_CHECKOUT_URL", CHECKOUT_URL).strip()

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

# Pinned model integrity (security: refuse to load anything else).
# Verified before every load; a mismatch refuses the model and
# monitoring cannot start until valid face models are available.
MODEL_SHA256 = {
    YUNET_NAME:
        "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4",
    SFACE_NAME:
        "0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79",
}
MODEL_SIZES = {
    YUNET_NAME: 232589,
    SFACE_NAME: 38696353,
}

# ------------------------------------------------------------------ runtime
STALE_SECONDS = 10.0        # stop recording this long after last unknown face
ANALYSIS_FPS = 8
CONFIRMATION_HITS = 3
TRACK_GRACE_SECONDS = 3.0
EVENT_COOLDOWN_SECONDS = 20.0
CAM_FPS = 20                # camera video framerate
SCR_FPS = 10                # screen video framerate
SCREEN_SIZE = (1280, 720)   # recorded screen resolution
MAX_BAD_READS = 10          # give up on a camera that stops delivering frames
AUDIO_MAX_SECONDS = 900     # cap the in-memory audio buffer (15 min)

# --------------------------------------------------------------- licensing
# The signing key lives ONLY on the activation server.  Clients get Ed25519
# tokens; additional HMAC integrity tokens are sealed with a per-device
# secret (LICENSE_SECRET_FILENAME) that is never persisted in plaintext.
LICENSE_SECRET_FILENAME = "license_device.key"
LICENSE_KEY_PATH = None            # optional vendor key file, e.g. APP_DIR / "license.txt"

# Verification key for Ed25519 entitlement tokens. Leave unset to use the
# bundled key; set the public half of YOUR keypair before issuing licenses.
LICENSE_PUBLIC_KEY_B64 = os.environ.get("SENTINELFACE_LICENSE_PUBLIC_KEY_B64", "")
LICENSE_PUBLIC_KEY_FILE = os.environ.get("SENTINELFACE_LICENSE_PUBLIC_KEY_FILE", "")

# Activation server and hosted checkout link. Both are optional in this
# reference build; set them in production (HTTPS is enforced by the client).
LICENSE_SERVER_URL = os.environ.get("SENTINELFACE_LICENSE_SERVER", "")
CHECKOUT_URL = os.environ.get("SENTINELFACE_CHECKOUT_URL", "")

ENTITLEMENT_CHECK_URL = ""         # optional external entitlement service (HTTPS)
ENTITLEMENT_CHECK_PATH = "/verify"
TRIAL_DURATION_DAYS = 14
GRACE_PERIOD_DAYS = 7
OFFLINE_GRACE_DAYS = GRACE_PERIOD_DAYS  # alias used by older configuration
MAX_ACTIVATIONS = 3  # activation server limit; earlier duplicate removed

# Free-tier usage limits (per local calendar day, UTC).  These are soft
# product limits, not license grants: a paid entitlement removes them.
FREE_DAILY_CAPTURE_LIMIT = 20
FREE_DAILY_EXPORT_LIMIT = 5

# Media encryption and retention. 0 disables a retention limit. These are
# engineering defaults, not a data-retention guarantee; see PRIVACY.md.
MEDIA_KEY_PATH = APP_DIR / "media.key"
RETENTION_MAX_MIB = 2048
RETENTION_MAX_DAYS = 90
RETENTION_GRACE_SECONDS = 300

# Advisory liveness signal. This is NOT presentation-attack protection;
# see liveness.py and RESIDUAL_RISKS.md before enabling it in production.
LIVENESS_ENABLED = False
LIVENESS_MIN_SCORE = 0.55

# Enrollment defaults (dynamic count replaces the old hard limit of 4)
MIN_PERSON_SAMPLES = 20

# Detection sensitivity presets (mapped to SFace cosine threshold range)
# Higher = stricter identity matching; lower = more faces accepted as trusted
SENSITIVITY_PRESETS = {
    "Low (strict)": 0.45,
    "Medium (balanced)": 0.34,
    "High (sensitive)": 0.25,
}

# ------------------------------------------------------- download allowlist
# Only these HTTPS hosts may be used for the automatic model / prerequisite
# downloads. Everything is additionally SHA-256-verified before use.
ALLOWED_DOWNLOAD_HOSTS = frozenset({
    "media.githubusercontent.com",
    "aka.ms",
})


def validate_download_url(url):
    """Fail closed on any scheme/host outside the official allowlist."""
    from urllib.parse import urlparse
    parsed = urlparse(str(url))
    if parsed.scheme != "https" or parsed.hostname not in ALLOWED_DOWNLOAD_HOSTS:
        raise ValueError(f"refusing download from unapproved URL: {parsed.scheme}")
    return url
