"""Verified YuNet/SFace inference and local recording primitives.

All monitoring entry points use monitoring.MonitorEngine. Imports never
initialize models or perform network requests. Missing models are explicit
errors, never a fallback to body-triggered unknown-face alerts.
"""

import argparse
import datetime as dt
import io
import logging
import os
import subprocess
import sys
import time
import wave
import threading

from pathlib import Path

import cv2
import numpy as np

import security
import config
import liveness
import media_crypto

# Module aliases retain compatibility with existing scripts and test fixtures.
APP_DIR = config.APP_DIR
LEGACY_DIR = config.LEGACY_DIR
RECORD_DIR = config.RECORD_DIR
LOG_FILE = APP_DIR / 'guard.log'
PID_FILE = APP_DIR / 'guard.pid'
MODELS_DIR = config.MODELS_DIR
OWNER_PATH = config.OWNER_PATH
SNAPSHOTS_DIR = config.SNAPSHOTS_DIR
YUNET_NAME = config.YUNET_NAME
SFACE_NAME = config.SFACE_NAME

APP_DIR.mkdir(parents=True, exist_ok=True)
# Personal data lives behind a user+SYSTEM-only ACL (biometric PII,
# recordings and snapshots are not readable by other local accounts).
security.harden_app_dirs()
logging.basicConfig(filename=LOG_FILE, level=logging.INFO,
                    format="%(asctime)s [%(levelname)s] %(message)s")
if sys.stdout is None:
    # frozen windowed / pythonw runs have no console - log instead
    print = lambda *a, **k: logging.info(" ".join(map(str, a)))

CAM_FPS = config.CAM_FPS
SCR_FPS = config.SCR_FPS
SCREEN_SIZE = config.SCREEN_SIZE
AUDIO_MAX_SECONDS = config.AUDIO_MAX_SECONDS

# YuNet detection floor. A person who walks into view is often moving, at an
# angle, partly occluded or further from the camera, so real detections
# regularly score well below 0.85. Keep the detector sensitive enough to see
# them; alert candidates must score strictly above this floor (see analyze()).
# Owner exclusion is decided separately by SFace and is unaffected.
DETECT_SCORE_MIN = 0.5
MIN_FACE_SIDE = 32


def beep():
    try:
        import winsound
        winsound.Beep(1000, 200)
    except Exception:
        pass


def _find(name, *bases):
    for base in bases:
        p = base / name
        if p.exists():
            return p
    # Source distributions and frozen builds keep models in a subdirectory.
    if name in (YUNET_NAME, SFACE_NAME):
        source = Path(__file__).resolve().parent / "models" / name
        if source.exists():
            return source
    # frozen onefile builds extract bundled data to sys._MEIPASS
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        for p in (Path(meipass) / name, Path(meipass) / "models" / name):
            if p.exists():
                return p
    return None


def _download_file(url, dest):
    """Download url to dest, returning True on success (skip if present)."""
    import urllib.request
    if dest.exists() and dest.stat().st_size > 1000:
        return True
    from config import validate_download_url
    try:
        url = validate_download_url(url)
    except ValueError as exc:
        logging.warning("refusing unapproved model URL: %s", exc)
        security.audit("model_url_refused")
        return False
    dest.parent.mkdir(parents=True, exist_ok=True)
    logging.info("downloading model %s", dest.name)
    try:
        temporary = dest.with_suffix('.download')
        try:
            with urllib.request.urlopen(url, timeout=20) as response:  # nosec B310 - allowlisted HTTPS + SHA-256 pin
                with temporary.open('wb') as output:
                    total = 0
                    while True:
                        chunk = response.read(1024 * 1024)
                        if not chunk:
                            break
                        total += len(chunk)
                        if total > 50 * 1024 * 1024:
                            raise ValueError('model download exceeds size limit')
                        output.write(chunk)
            os.replace(temporary, dest)
        finally:
            temporary.unlink(missing_ok=True)
    except Exception as e:
        logging.warning("model download failed for %s: %s", dest.name, e)
        return False
    if dest.exists() and dest.stat().st_size > 1000:
        logging.info("downloaded %s (%d bytes)", dest.name, dest.stat().st_size)
        return True
    logging.warning("model download produced empty file: %s", dest.name)
    return False


def _verified_find(name, *bases):
    """Locate a model and only return it when its SHA-256 matches the pin.

    Fail closed: a missing, tampered or unpinned model is refused (and
    audited) rather than loaded - the monitor degrades to an explicit unavailable state
    instead of trusting attacker-controlled weights.
    """
    path = _find(name, *bases)
    if path is None:
        return None
    ok, reason = security.verify_model(path, name)
    if ok:
        return path
    logging.error("refusing to load model %s: %s", name, reason)
    security.audit("model_refused", model=name, reason=reason.split(" (")[0])
    return None


def ensure_models():
    """Download YuNet + SFace ONNX models into MODELS_DIR when missing.

    Returns True when both models are present *and* pass the pinned
    SHA-256 check; tampered files are discarded and re-downloaded.
    """
    from config import MODEL_URLS
    ok = True
    for name, url in MODEL_URLS.items():
        path = _verified_find(name, MODELS_DIR, LEGACY_DIR / "models")
        if path is None:
            stale = MODELS_DIR / name
            if stale.exists():
                logging.error("discarding model %s (failed integrity check)",
                              name)
                try:
                    stale.unlink()
                except OSError:
                    ok = False
                    continue
            ok = _download_file(url, MODELS_DIR / name) and ok
            if (MODELS_DIR / name).exists():
                good, reason = security.verify_model(MODELS_DIR / name, name)
                if not good:
                    logging.error("downloaded model %s rejected: %s", name,
                                  reason)
                    security.audit("model_refused", model=name,
                                   reason=reason.split(" (")[0])
                    try:
                        (MODELS_DIR / name).unlink()
                    except OSError:
                        pass
                    ok = False
    return ok


def _load_owner_embeds(owner_file):
    """Load enrolled embeddings from a sealed owner.npz.

    Fail closed: any read/decrypt/validation error means OWNER_EMB stays
    None, i.e. NO face is ever treated as enrolled/known - the monitor
    then records everything rather than trusting damaged biometric data.
    """
    try:
        raw = security.read_payload(owner_file)
        data = np.load(io.BytesIO(raw), allow_pickle=False)
        if "embedding_model" in data.files and str(data["embedding_model"]) != SFACE_NAME:
            raise ValueError("incompatible embedding model")
        emb = np.asarray(data["embeddings"], dtype="float32")
        threshold = float(data["threshold"])
        if emb.ndim != 2 or not np.isfinite(threshold) or not 0.25 <= threshold <= 0.45:
            raise ValueError("invalid owner payload (shape/threshold)")
        if not np.all(np.isfinite(emb)):
            raise ValueError("non-finite values in owner embeddings")
        norms = np.linalg.norm(emb, axis=1, keepdims=True)
        if np.any(norms == 0) or not np.all(np.isfinite(norms)):
            raise ValueError("zero embedding")
        if not security.is_sealed(owner_file.read_bytes()):
            security.migrate_legacy(owner_file)     # encrypt old plaintext npz
        return emb / norms, threshold
    except Exception:
        logging.exception("owner data unreadable - failing closed (no face "
                          "is treated as enrolled)")
        security.audit("owner_load_failed")
        return None, 0.0


def _init_detectors():
    """Load detectors and enrolled owner faces.

    Failures land in guard.log even when running hidden (no console).
    Detector load errors prevent monitoring from starting; owner load
    errors can never positively recognize a face.
    """
    global FACE_CASCADE, HOG, FACE_DET, FACE_REC, OWNER_EMB, OWNER_THRESHOLD
    cv2.setNumThreads(min(2, os.cpu_count() or 1))

    FACE_DET = None
    FACE_REC = None
    OWNER_EMB = None
    OWNER_THRESHOLD = 0.0

    FACE_CASCADE = None
    HOG = None

    yunet = _verified_find(YUNET_NAME, MODELS_DIR, LEGACY_DIR / "models")
    sface = _verified_find(SFACE_NAME, MODELS_DIR, LEGACY_DIR / "models")
    if yunet and sface:
        try:
            # A low floor keeps partial/occluded faces visible; a relaxed NMS
            # keeps overlapping faces (e.g. two people side by side).
            FACE_DET = cv2.FaceDetectorYN_create(str(yunet), "", (640, 480),
                                                 DETECT_SCORE_MIN, 0.4, 5000)
            FACE_REC = cv2.FaceRecognizerSF_create(str(sface), "")
        except Exception:
            logging.exception("face model load failed - monitoring unavailable")
            FACE_DET = None
            FACE_REC = None
    else:
        logging.error("verified face models unavailable in %s - face "
                      "models required for monitoring", MODELS_DIR.name)

    owner_file = _find(OWNER_PATH.name, APP_DIR, LEGACY_DIR)
    if owner_file and FACE_REC is not None:
        OWNER_EMB, OWNER_THRESHOLD = _load_owner_embeds(owner_file)
        if OWNER_EMB is not None:
            logging.info("owner face loaded (%d samples, threshold %.3f) - "
                         "enrolled faces will not trigger recording",
                         len(OWNER_EMB), OWNER_THRESHOLD)
    elif owner_file:
        logging.error("owner.npz exists but face models are unavailable - "
                      "cannot ignore enrolled faces; failing closed")
    else:
        logging.info("no owner enrolled - any person triggers recording")


def detection_ready():
    """True only when verified face detection and recognition are available."""
    return FACE_DET is not None and FACE_REC is not None


# Defaults so analyze()/owner_score() are always safe to call, even when
# detector initialisation failed (fail closed: never "known", never crash).
FACE_CASCADE = None
HOG = None
FACE_DET = None
FACE_REC = None
OWNER_EMB = None
OWNER_THRESHOLD = 0.0

MODEL_LOCK = threading.RLock()


def initialize_models():
    """Explicit initialization; importing the app never downloads or blocks UI."""
    with MODEL_LOCK:
        if FACE_DET is None or FACE_REC is None:
            ensure_models()
            _init_detectors()
        if FACE_DET is None or FACE_REC is None:
            raise RuntimeError("Verified YuNet/SFace models unavailable. Install models before monitoring.")
        reload_owner()
        if OWNER_PATH.exists() and OWNER_EMB is None:
            raise RuntimeError("Enrollment data could not be read. Restore it or remove it explicitly in Manage Faces.")


def reload_owner():
    """Refresh normalized enrollment after add/edit/delete, including empty sets."""
    global OWNER_EMB, OWNER_THRESHOLD
    with MODEL_LOCK:
        path = _find(OWNER_PATH.name, APP_DIR, LEGACY_DIR)
        # A configured owner path (including tests) takes precedence.
        if OWNER_PATH.exists():
            path = OWNER_PATH
        OWNER_EMB, OWNER_THRESHOLD = (_load_owner_embeds(path) if path
                                      else (None, 0.34))



def open_camera(preferred):
    """Try camera indexes until one actually delivers frames. Returns (cap, index)."""
    order = [preferred] + [i for i in range(4) if i != preferred]
    for idx in order:
        for backend in ((cv2.CAP_DSHOW, cv2.CAP_MSMF, cv2.CAP_ANY)
                        if os.name == "nt" else (cv2.CAP_ANY,)):
            cap = cv2.VideoCapture(idx, backend)
            if cap.isOpened():
                cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
                cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
                cap.set(cv2.CAP_PROP_FPS, CAM_FPS)
                ok, _ = cap.read()
                if ok:
                    return cap, idx
            cap.release()
    # Helpful error for frozen exe: Windows blocks desktop apps unless
    # Settings > Privacy > Camera > "Let desktop apps access your camera" = On
    raise RuntimeError(
        "No working camera found on indexes 0-3.\n"
        "If running SentinelFace.exe: enable "
        "Settings > Privacy & security > Camera > "
        "\"Let desktop apps access your camera\" (toggle ON).\n"
        "Also ensure Camera access for this device is ON.")


def stamp_overlay(frame, rec_active, detected):
    """Timestamp + REC badge, drawn in frame coordinates so it works for any size."""
    h = frame.shape[0]
    ts = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    cv2.putText(frame, ts, (10, h - 12), cv2.FONT_HERSHEY_SIMPLEX, 0.5,
                (255, 255, 255), 1, cv2.LINE_AA)
    if rec_active:
        cv2.circle(frame, (22, 24), 8, (0, 0, 255), -1)
        cv2.putText(frame, "REC", (40, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.7,
                    (0, 0, 255), 2, cv2.LINE_AA)
    if detected:
        cv2.putText(frame, "PERSON", (frame.shape[1] - 135, 30),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.7, (0, 255, 0), 2, cv2.LINE_AA)
    return frame


class AudioRecorder:
    """Captures microphone audio in parallel with video using sounddevice.

    The PortAudio callback appends 16-bit PCM blocks as they arrive, so the
    resulting WAV duration matches wall-clock time (real-time audio).
    """

    def __init__(self):
        self.stream = None
        self.blocks = []
        self.samplerate = 0
        self.channels = 1
        self.ok = False
        self._frames = 0
        self._capped = False

    def start(self):
        try:
            import sounddevice as sd

            dev = sd.default.device
            try:
                inp = dev[0]                 # _InputOutputPair is indexable
            except Exception:
                inp = dev
            if inp is None or int(inp) < 0:
                raise RuntimeError("no default microphone")
            info = sd.query_devices(int(inp))
            rate = int(round(info.get("default_samplerate") or 44100))
            max_ch = int(info.get("max_input_channels") or 1) or 1
            self.samplerate = rate
            self.channels = 1 if max_ch < 2 else 2

            def callback(indata, frames, _time, status):
                if status:
                    logging.warning("audio status: %s", status)
                if self._frames >= self.samplerate * AUDIO_MAX_SECONDS:
                    if not self._capped:
                        self._capped = True
                        logging.warning("audio buffer cap reached (%ss)",
                                        AUDIO_MAX_SECONDS)
                    return
                pcm = (np.clip(indata, -1.0, 1.0) * 32767.0).astype(np.int16)
                self.blocks.append(pcm)
                self._frames += frames

            self.stream = sd.InputStream(samplerate=rate, channels=self.channels,
                                         dtype="float32", callback=callback)
            self.stream.start()
            self.ok = True
            logging.info("audio capture started (%d Hz, %d ch)", rate,
                         self.channels)
        except Exception as e:
            self.ok = False
            logging.warning("audio capture unavailable: %s", e)
            print(f"[guard] audio disabled: {e}")

    def finish(self, session_dir, stamp):
        """Stop capture and write a 16-bit WAV. Returns the Path or None."""
        if self.stream is not None:
            try:
                self.stream.stop()
            except Exception:
                logging.warning("audio stream stop failed")
            finally:
                try:
                    self.stream.close()
                except Exception:
                    logging.warning("audio stream close failed")
                self.stream = None
        was_ok, self.ok = self.ok, False
        if not was_ok:
            return None
        if not self.blocks:
            return None
        pcm = np.concatenate(self.blocks, axis=0)   # (n,) mono or (n, ch)
        self.blocks = []
        path = session_dir / f"audio_{stamp}.wav"
        try:
            with wave.open(str(path), "wb") as w:
                w.setnchannels(self.channels)
                w.setsampwidth(2)
                w.setframerate(self.samplerate)
                w.writeframes(np.ascontiguousarray(pcm).tobytes())
            return path
        except Exception as e:
            logging.error("failed to write audio wav: %s", e)
            return None


class Recorder:
    """Writes timestamped camera + screen AVI pairs (and mic audio) into
    session folders, paced so the files play back in real time, then muxes
    audio + video into MP4 (H.264 + AAC) when ffmpeg is available."""

    def __init__(self, root):
        self.root = root
        self.session_dir = None
        self.cam_writer = None
        self.scr_writer = None
        self.cam_size = None
        self.started = 0.0
        self.stamp = None
        self.cam_path = None
        self.scr_path = None
        self._t0 = 0.0
        self._cam_n = [0]
        self._scr_n = [0]
        self._audio = None
        self.protection_failures = []

    @property
    def active(self):
        return self.cam_writer is not None

    def _open_segment(self):
        self.stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        self.session_dir.mkdir(parents=True, exist_ok=True)
        fourcc = cv2.VideoWriter_fourcc(*"MJPG")
        self.cam_path = self.session_dir / f"camera_{self.stamp}.avi"
        self.scr_path = self.session_dir / f"screen_{self.stamp}.avi"
        self.cam_writer = cv2.VideoWriter(str(self.cam_path), fourcc, CAM_FPS,
                                          self.cam_size)
        self.scr_writer = cv2.VideoWriter(str(self.scr_path), fourcc, SCR_FPS,
                                          SCREEN_SIZE)
        if not self.cam_writer.isOpened() or not self.scr_writer.isOpened():
            self._close()
            if self._audio is not None:
                self._audio.finish(self.session_dir, self.stamp)
            self._protect_session_media()
            raise RuntimeError("Could not open recording files. Check available disk space.")
        security.harden(self.session_dir)
        self._t0 = time.monotonic()
        self._cam_n = [0]
        self._scr_n = [0]
        print(f"[guard] REC -> {self.cam_path}")
        print(f"[guard] REC -> {self.scr_path}")
        print(f"[guard] audio {'ON (%d Hz)' % self._audio.samplerate if self._audio.ok else 'OFF'}")

    def start(self, cam_frame):
        h, w = cam_frame.shape[:2]
        self.cam_size = (w, h)
        self.session_dir = self.root / dt.datetime.now().strftime(
            "session_%Y%m%d_%H%M%S_%f")
        # Open the microphone first so audio and video timelines start
        # together (the device open can take a moment).
        self._audio = AudioRecorder()
        try:
            self._audio.start()
            self.started = time.time()
            self._open_segment()
        except Exception:
            self._close()
            try:
                self._audio.finish(self.session_dir, self.stamp)
            except Exception:
                logging.exception("audio cleanup after recording setup failure")
            self._protect_session_media()
            raise

    def _protect_session_media(self):
        """Encrypt every finalized media file in the current session.

        Fail closed: if a file cannot be encrypted it is deleted (never left
        as plaintext at rest), logged and reported to the caller. Filenames
        are used in the audit log, never full paths.
        """
        self.protection_failures = []
        if self.session_dir is None or not self.session_dir.is_dir():
            return
        for path in sorted(self.session_dir.rglob("*")):
            if not path.is_file() or path.name.startswith("."):
                continue
            try:
                if media_crypto.is_protected(path):
                    continue
                media_crypto.protect_file(path, in_place=True)
            except Exception as exc:
                logging.exception("could not encrypt recording media")
                security.audit("media_protection_failed", name=path.name,
                               reason=type(exc).__name__)
                self.protection_failures.append(path.name)
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    logging.exception("could not remove unprotected media")

    def _emit(self, writer, frame, fps, state):
        """Write frames on a fixed monotonic schedule so the frame count
        equals wall-clock * fps (real-time playback). If the capture loop
        falls behind, duplicate the current frame to stay on schedule."""
        now = time.monotonic()
        target = int((now - self._t0) * fps)
        n = target - state[0]
        if n <= 0:
            return
        n = min(n, fps * 2)          # bound a single catch-up burst
        for _ in range(n):
            writer.write(frame)
        state[0] = target

    def write_cam(self, cam_frame):
        if (cam_frame.shape[1], cam_frame.shape[0]) != self.cam_size:
            cam_frame = cv2.resize(cam_frame, self.cam_size)
        self._emit(self.cam_writer, cam_frame, CAM_FPS, self._cam_n)

    def write_screen(self, screen_frame):
        self._emit(self.scr_writer, screen_frame, SCR_FPS, self._scr_n)

    def _close(self):
        for w in (self.cam_writer, self.scr_writer):
            if w is not None:
                w.release()
        self.cam_writer = None
        self.scr_writer = None

    def _mux(self, wav_path):
        """Remux each AVI + the WAV into an MP4 with H.264 video and AAC
        audio. Keeps the AVI (+WAV) whenever ffmpeg or audio is missing."""
        if wav_path is None:
            return
        try:
            import imageio_ffmpeg
            ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
        except Exception as e:
            logging.warning("ffmpeg unavailable, keeping AVI+WAV: %s", e)
            return
        all_ok = True
        for src in (self.cam_path, self.scr_path):
            if src is None or not src.exists():
                continue
            dst = src.with_suffix(".mp4")
            cmd = [ffmpeg, "-y", "-i", str(src), "-i", str(wav_path),
                   "-c:v", "libx264", "-preset", "ultrafast", "-crf", "26",
                   "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k",
                   "-af", "apad", "-shortest", "-movflags", "+faststart", str(dst)]
            try:
                r = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
                if r.returncode == 0 and dst.exists() and dst.stat().st_size > 0:
                    src.unlink(missing_ok=True)
                    print(f"[guard] A/V -> {dst}")
                else:
                    all_ok = False
                    logging.error("mux failed for %s: %s", src,
                                  (r.stderr or "")[-500:])
            except Exception as e:
                all_ok = False
                logging.error("mux error for %s: %s", src, e)
        if all_ok:
            wav_path.unlink(missing_ok=True)

    def stop(self):
        if not self.active:
            return
        dur = time.time() - self.started
        wav = None
        try:
            if self._audio is not None:
                wav = self._audio.finish(self.session_dir, self.stamp)
        finally:
            self._close()
        self._mux(wav)
        self._protect_session_media()
        print(f"[guard] STOP ({dur:.1f}s) -> {self.session_dir}")


def owner_score(aligned_face):
    """Cosine similarity of an aligned face against every enrolled sample.

    Fail closed: when no owner data or recognizer is available the score
    is -1.0 (never >= threshold), so a frame can never be mistaken for an
    enrolled face because of a missing/broken model.
    """
    if OWNER_EMB is None or FACE_REC is None or len(OWNER_EMB) == 0:
        return -1.0
    feat = np.asarray(FACE_REC.feature(aligned_face), dtype="float32").ravel()
    n = np.linalg.norm(feat)
    if n:
        feat = feat / n
    if not np.isfinite(n) or n <= 0 or OWNER_EMB.shape[1] != feat.size:
        return -1.0
    return float((OWNER_EMB @ feat).max())


# Optional advisory liveness signal. Disabled by default: it is a weak cue,
# NOT presentation-attack protection. See liveness.py / RESIDUAL_RISKS.md.
_LIVENESS_ENABLED = bool(config.LIVENESS_ENABLED)
_LIVENESS_TRACKER = liveness.LivenessTracker(
    live_threshold=config.LIVENESS_MIN_SCORE)
_LIVENESS_CENTERS = {}
_LIVENESS_NEXT_ID = 0
_LAST_LIVENESS = None


def configure_liveness(enabled=None, threshold=None):
    """Enable/disable the advisory signal and set its threshold.

    Returns the effective enabled state. Never enables anything when the
    liveness module is unavailable (fail closed to "no liveness check").
    """
    global _LIVENESS_ENABLED, _LIVENESS_TRACKER, _LIVENESS_CENTERS, _LIVENESS_NEXT_ID
    if enabled is not None:
        _LIVENESS_ENABLED = bool(enabled)
    if threshold is not None:
        try:
            value = float(threshold)
        except (TypeError, ValueError):
            value = config.LIVENESS_MIN_SCORE
        if 0.0 < value < 1.0:
            _LIVENESS_TRACKER.live_threshold = value
    if not _LIVENESS_ENABLED:
        _LIVENESS_TRACKER.reset()
        _LIVENESS_CENTERS.clear()
    return _LIVENESS_ENABLED


def last_liveness_result():
    """Most recent advisory result, or None when the check is disabled."""
    return _LAST_LIVENESS if _LIVENESS_ENABLED else None


def _liveness_check(box, row, gray_crop):
    """Return the advisory result for one owner-like detection."""
    global _LIVENESS_NEXT_ID, _LAST_LIVENESS
    x, y, w, h = box
    centre = (x + w / 2.0, y + h / 2.0)
    radius = max(48.0, 0.75 * max(w, h))
    live_ids = set(_LIVENESS_TRACKER.track_ids())
    for stale in set(_LIVENESS_CENTERS) - live_ids:
        del _LIVENESS_CENTERS[stale]
    nearest, best = None, radius
    for track_id, (cx, cy) in _LIVENESS_CENTERS.items():
        distance = np.hypot(centre[0] - cx, centre[1] - cy)
        if distance <= best:
            nearest, best = track_id, distance
    if nearest is None:
        nearest = _LIVENESS_NEXT_ID
        _LIVENESS_NEXT_ID += 1
    _LIVENESS_CENTERS[nearest] = centre
    result = _LIVENESS_TRACKER.update(nearest, row, gray_crop)
    _LAST_LIVENESS = result
    return result


def _match_owner(frame, row, thr):
    """True only when the face *positively* matches an enrolled owner.

    Every failure mode (recognizer error, align error, missing owner
    data) returns False - the face is treated as unknown and triggers
    recording. Nothing here can silently classify a frame as known.
    """
    if OWNER_EMB is None or FACE_REC is None or len(OWNER_EMB) == 0:
        return False, -1.0
    try:
        aligned = FACE_REC.alignCrop(frame, row)
        sim = owner_score(aligned)
    except Exception:
        logging.warning("owner match failed - treating face as unknown "
                        "(fail closed)")
        security.audit("match_failed")
        return False, -1.0
    return bool(sim >= thr), float(sim)


def save_intruder_snapshot(frame):
    """Save a timestamped, encrypted intruder frame under SNAPSHOTS_DIR.

    The JPEG is written into a private staging directory and atomically
    replaced with an authenticated AES-256-GCM envelope, so no plaintext
    snapshot is ever left at rest. Returns the protected path.
    """
    stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    path = SNAPSHOTS_DIR / f"intruder_{stamp}.jpg"
    SNAPSHOTS_DIR.mkdir(parents=True, exist_ok=True)
    with media_crypto.protected_sink(path) as sink:
        if not cv2.imwrite(str(sink), frame):
            raise OSError("Could not save event snapshot")
    security.harden(path)
    return path


def analyze(frame, threshold=None, with_scores=False, strict=False):
    """Analyze actual faces only. Never substitute bodies for unknown faces.

    One bounded-resolution YuNet pass retains real landmarks for SFace.
    Inference failures are surfaced, not reported as a clear camera feed.
    """
    triggers, owners, scores = [], [], []
    empty = (triggers, owners, scores) if with_scores else (triggers, owners)
    if not isinstance(frame, np.ndarray) or frame.ndim != 3 or not frame.size:
        return empty
    with MODEL_LOCK:
        if FACE_DET is None:
            if strict:
                raise RuntimeError("Face detector is unavailable; monitoring stopped.")
            return empty
        thr = OWNER_THRESHOLD if threshold is None else float(threshold)
        if not np.isfinite(thr) or not 0.25 <= thr <= 0.45:
            thr = 0.34
        h, w = frame.shape[:2]
        scale = min(1.0, 960.0 / max(h, w))
        image = cv2.resize(frame, (round(w * scale), round(h * scale))) if scale < 1 else frame
        try:
            FACE_DET.setInputSize((image.shape[1], image.shape[0]))
            _, faces = FACE_DET.detect(image)
        except Exception:
            logging.exception("face detector failed")
            security.audit("detection_failed")
            if strict:
                raise RuntimeError("Face detection failed; monitoring stopped.")
            return empty
        if faces is not None:
            for detected in faces:
                row = detected.copy()
                # Box AND all five landmark pairs belong to the scaled image.
                row[:14] /= scale
                # YuNet returns faces at DETECT_SCORE_MIN and above. A
                # detection exactly at the floor is too uncertain to alert
                # on; anything above it is a valid alert candidate. The old
                # 0.85 cut-off here made ordinary walk-ins invisible.
                if (not np.all(np.isfinite(row))
                        or min(row[2:4]) < MIN_FACE_SIDE
                        or row[-1] <= DETECT_SCORE_MIN):
                    continue
                box = tuple(int(v) for v in row[:4])
                is_owner, sim = _match_owner(frame, row, thr)
                if is_owner and _LIVENESS_ENABLED:
                    # ADVISORY ONLY: enough low-evidence frames can downgrade
                    # an otherwise matched owner. Never promote an unknown.
                    grey = None
                    try:
                        aligned = FACE_REC.alignCrop(frame, row)
                        grey = cv2.cvtColor(aligned, cv2.COLOR_BGR2GRAY)
                    except Exception:
                        logging.debug("liveness crop unavailable", exc_info=True)
                    result = _liveness_check(box, row, grey)
                    if not result.is_live:
                        security.audit("advisory_low_liveness", score=result.score)
                        is_owner = False
                scores.append((float(row[-1]), sim))
                (owners if is_owner else triggers).append(box)
    return (triggers, owners, scores) if with_scores else (triggers, owners)


def detection_confidence(scores, threshold=None):
    """Return a 0..100 confidence value for the current detection set.

    Combines detector confidence with how far an unknown face is from the
    enrolled-owner threshold, so the displayed metric is meaningful.
    """
    if not scores:
        return 0.0
    thr = OWNER_THRESHOLD if threshold is None else float(threshold)
    best = 0.0
    for det, sim in scores:
        novelty = max(0.0, min(1.0, (thr - sim) / max(thr, 0.01) + 0.5))
        value = 0.55 * min(1.0, det) + 0.45 * novelty
        best = max(best, value)
    return round(best * 100, 1)


def grab_screen(sct, monitor):
    img = np.asarray(sct.grab(monitor))
    bgr = cv2.cvtColor(img, cv2.COLOR_BGRA2BGR)
    return cv2.resize(bgr, SCREEN_SIZE)


def main(argv=None, stop_check=None):
    """CLI/service adapter around the same continuous engine as the GUI."""
    from monitoring import MonitorEngine
    from gui.settings_store import load_settings
    ap = argparse.ArgumentParser(description="Monitor for unknown faces")
    ap.add_argument("--camera", type=int, default=0)
    ap.add_argument("--no-preview", action="store_true", help="Compatibility flag; monitoring is headless")
    ap.add_argument("--duration", type=float, default=0)
    ap.add_argument("--no-beep", action="store_true")
    args = ap.parse_args(argv)
    settings = load_settings()
    settings["camera_index"] = args.camera
    if args.no_beep:
        settings["audio_alerts"] = False
    engine = MonitorEngine(settings, stop_check=stop_check, duration=args.duration)
    security.write_pid(PID_FILE)
    try:
        engine.run()
    finally:
        security.clear_pid(PID_FILE, pid=os.getpid())


if __name__ == "__main__":
    main()
