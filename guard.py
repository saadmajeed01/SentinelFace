"""
SentinelFace - duty-cycled, face-aware camera + screen recorder.

IDLE: the camera is released (privacy LED off) and re-opened for a brief
sample every CYCLE_SECONDS. A face matching any enrolled owner never
triggers recording; an unknown face starts webcam + screen recording to
timestamped AVI files until STALE_SECONDS pass without one.

Shared by the monitor (guard.py --no-preview), the enrollment wizard
(enroll.py) and the packaged setup (main.py / SentinelFace.exe).

All state lives in %LOCALAPPDATA%\\SentinelFace, with a legacy fallback
to ~/SecurityCam for models and owner.npz from older installs.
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
from pathlib import Path

import cv2
import mss
import numpy as np

import security

APP_DIR = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "SentinelFace"
LEGACY_DIR = Path.home() / "SecurityCam"
RECORD_DIR = APP_DIR / "Recordings"
LOG_FILE = APP_DIR / "guard.log"
PID_FILE = APP_DIR / "guard.pid"
MODELS_DIR = APP_DIR / "models"
OWNER_PATH = APP_DIR / "owner.npz"
SNAPSHOTS_DIR = APP_DIR / "snapshots"   # intruder snapshots (timestamped frames)
SNAPSHOTS_DIR.mkdir(parents=True, exist_ok=True)
YUNET_NAME = "face_detection_yunet_2023mar.onnx"
SFACE_NAME = "face_recognition_sface_2021dec.onnx"

APP_DIR.mkdir(parents=True, exist_ok=True)
# Personal data lives behind a user+SYSTEM-only ACL (biometric PII,
# recordings and snapshots are not readable by other local accounts).
security.harden_app_dirs()
logging.basicConfig(filename=LOG_FILE, level=logging.INFO,
                    format="%(asctime)s [%(levelname)s] %(message)s")
if sys.stdout is None:
    # frozen windowed / pythonw runs have no console - log instead
    print = lambda *a, **k: logging.info(*a)

STALE_SECONDS = 10.0        # stop recording this long after the last detection
CYCLE_SECONDS = 5.0         # idle gap between samples (camera off, LED dark)
SAMPLE_FRAMES = 8           # frames captured per idle sample
MIN_SAMPLE_HITS = 2         # triggering frames inside one sample needed to start
SEGMENT_SECONDS = 86400.0   # effectively never split (24h) - single file until owner returns
CAM_FPS = 20                # camera video framerate
SCR_FPS = 10                # screen video framerate
SCREEN_SIZE = (1280, 720)   # recorded screen resolution (width, height)
MAX_BAD_READS = 50          # give up on a camera that stops delivering frames
AUDIO_MAX_SECONDS = 900     # cap the in-memory audio buffer (15 min)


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
    # frozen onefile builds extract bundled data to sys._MEIPASS
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        p = Path(meipass) / name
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
        urllib.request.urlretrieve(url, str(dest))  # nosec B310 - allowlisted HTTPS + SHA-256 pin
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
    audited) rather than loaded - the monitor degrades to body detection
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
        emb = np.asarray(data["embeddings"], dtype="float32")
        threshold = float(data["threshold"])
        if emb.ndim != 2 or emb.shape[0] == 0 or not np.isfinite(threshold):
            raise ValueError("invalid owner payload (shape/threshold)")
        if not np.all(np.isfinite(emb)):
            raise ValueError("non-finite values in owner embeddings")
        norms = np.linalg.norm(emb, axis=1, keepdims=True)
        norms[norms == 0] = 1.0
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
    Detector load errors degrade to body-only detection (never to "the
    frame is known"); owner load errors degrade to "no owner enrolled".
    """
    global FACE_CASCADE, HOG, FACE_DET, FACE_REC, OWNER_EMB, OWNER_THRESHOLD

    FACE_DET = None
    FACE_REC = None
    OWNER_EMB = None
    OWNER_THRESHOLD = 0.0

    # Haar cascade is only a fallback for runs without the YuNet model,
    # so a missing file is a warning, not a fatal error.
    try:
        FACE_CASCADE = cv2.CascadeClassifier(
            cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
        if FACE_CASCADE.empty():
            logging.warning("Haar face cascade not available - relying on YuNet/HOG")
            FACE_CASCADE = None
        HOG = cv2.HOGDescriptor()
        HOG.setSVMDetector(cv2.HOGDescriptor_getDefaultPeopleDetector())
    except Exception:
        logging.exception("fallback detectors unavailable")
        FACE_CASCADE = None
        HOG = None

    yunet = _verified_find(YUNET_NAME, MODELS_DIR, LEGACY_DIR / "models")
    sface = _verified_find(SFACE_NAME, MODELS_DIR, LEGACY_DIR / "models")
    if not (yunet and sface):
        # Models missing or failed the SHA-256 pin: fetch verified copies.
        ensure_models()
        yunet = _verified_find(YUNET_NAME, MODELS_DIR, LEGACY_DIR / "models")
        sface = _verified_find(SFACE_NAME, MODELS_DIR, LEGACY_DIR / "models")
    if yunet and sface:
        try:
            # Lower score threshold (0.6 -> 0.5) for better recall on partial/occluded faces
            # Higher NMS threshold (0.3 -> 0.4) to keep more overlapping detections
            FACE_DET = cv2.FaceDetectorYN_create(str(yunet), "", (640, 480),
                                                 0.5, 0.4, 5000)
            FACE_REC = cv2.FaceRecognizerSF_create(str(sface), "")
        except Exception:
            logging.exception("face model load failed - body detection only")
            FACE_DET = None
            FACE_REC = None
    else:
        logging.error("verified face models unavailable in %s - body "
                      "detection only (fail closed)", MODELS_DIR.name)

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
    """True when at least one detection path (YuNet, Haar or HOG) works."""
    return FACE_DET is not None or FACE_CASCADE is not None or HOG is not None


# Defaults so analyze()/owner_score() are always safe to call, even when
# detector initialisation failed (fail closed: never "known", never crash).
FACE_CASCADE = None
HOG = None
FACE_DET = None
FACE_REC = None
OWNER_EMB = None
OWNER_THRESHOLD = 0.0

try:
    _init_detectors()
except Exception:
    logging.exception("failed to initialise detectors - failing closed "
                      "(no face will be treated as enrolled)")
    security.audit("detector_init_failed")
    FACE_CASCADE = None
    HOG = None
    FACE_DET = None
    FACE_REC = None
    OWNER_EMB = None
    OWNER_THRESHOLD = 0.0


def open_camera(preferred):
    """Try camera indexes until one actually delivers frames. Returns (cap, index)."""
    order = [preferred] + [i for i in range(4) if i != preferred]
    for idx in order:
        for backend in (cv2.CAP_DSHOW, cv2.CAP_MSMF, cv2.CAP_ANY):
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


def idle_placeholder():
    """Preview image shown while the camera is released (LED off)."""
    frame = np.zeros((480, 640, 3), np.uint8)
    ts = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    cv2.putText(frame, "SentinelFace - camera off (idle)", (70, 225),
                cv2.FONT_HERSHEY_SIMPLEX, 0.7, (180, 180, 180), 2, cv2.LINE_AA)
    cv2.putText(frame, ts, (70, 265), cv2.FONT_HERSHEY_SIMPLEX, 0.55,
                (180, 180, 180), 1, cv2.LINE_AA)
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
        if not self.ok:
            return None
        try:
            self.stream.stop()
            self.stream.close()
        except Exception:
            pass
        self.stream = None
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

    @property
    def active(self):
        return self.cam_writer is not None

    def _open_segment(self):
        self.stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
        self.session_dir.mkdir(parents=True, exist_ok=True)
        fourcc = cv2.VideoWriter_fourcc(*"MJPG")
        self.cam_path = self.session_dir / f"camera_{self.stamp}.avi"
        self.scr_path = self.session_dir / f"screen_{self.stamp}.avi"
        self.cam_writer = cv2.VideoWriter(str(self.cam_path), fourcc, CAM_FPS,
                                          self.cam_size)
        self.scr_writer = cv2.VideoWriter(str(self.scr_path), fourcc, SCR_FPS,
                                          SCREEN_SIZE)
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
            "session_%Y%m%d_%H%M%S")
        # Open the microphone first so audio and video timelines start
        # together (the device open can take a moment).
        self._audio = AudioRecorder()
        self._audio.start()
        self.started = time.time()
        self._open_segment()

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
        state[0] += n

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
                   "-shortest", "-movflags", "+faststart", str(dst)]
            try:
                r = subprocess.run(cmd, capture_output=True, text=True)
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
        if self._audio is not None:
            wav = self._audio.finish(self.session_dir, self.stamp)
        self._close()
        self._mux(wav)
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
    return float((OWNER_EMB @ feat).max())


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
    """Save a timestamped intruder frame under SNAPSHOTS_DIR. Returns path."""
    stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    path = SNAPSHOTS_DIR / f"intruder_{stamp}.jpg"
    cv2.imwrite(str(path), frame)
    return path


def analyze(frame, threshold=None, with_scores=False):
    """Return (trigger_boxes, owner_boxes) or, with ``with_scores=True``,
    (trigger_boxes, owner_boxes, face_scores).

    Enrolled mode: only faces that do NOT match an enrolled owner
    trigger recording; owner faces are returned separately (drawn cyan in
    the preview) and never start or sustain a recording.

    Not enrolled: any face, or - when no face is visible - any body,
    triggers.

    Fail closed: detector errors fall back to body detection, and a face
    is only ever excluded when the owner match positively succeeds.
    An exception from any stage can never classify a frame as known.

    ``threshold`` overrides OWNER_THRESHOLD for this call (e.g. the
    settings dialog's sensitivity slider); None uses the stored default.
    """
    triggers, owners, scores = [], [], []
    thr = OWNER_THRESHOLD if threshold is None else float(threshold)
    detection_ok = True

    if FACE_DET is not None:
        try:
            # Multi-scale detection: run at native resolution and 1.5x for better
            # recall on small/distant faces and partial occlusions
            h, w = frame.shape[:2]
            all_faces = []
            for scale in (1.0, 1.5):
                sw, sh = int(w * scale), int(h * scale)
                FACE_DET.setInputSize((sw, sh))
                if scale != 1.0:
                    scaled = cv2.resize(frame, (sw, sh))
                    _score, faces = FACE_DET.detect(scaled)
                    if faces is not None:
                        # Scale boxes back to original frame coordinates
                        faces[:, :4] /= scale
                else:
                    _score, faces = FACE_DET.detect(frame)
                if faces is not None:
                    all_faces.append(faces)
        except Exception:
            logging.exception("face detector failed - falling back to body "
                              "detection (fail closed)")
            security.audit("detection_failed")
            detection_ok = False
            all_faces = []
        if all_faces:
            faces = np.vstack(all_faces)
            # Simple NMS to merge overlapping detections from multi-scale
            faces = _nms(faces, iou_thresh=0.4)
            for row in faces:
                box = tuple(int(v) for v in row[:4])
                det_score = float(row[-1])
                is_owner, sim = _match_owner(frame, row, thr)
                scores.append((det_score, sim))
                if is_owner:
                    owners.append(box)
                else:
                    triggers.append(box)

    # Body/haar fallback: used when no owner is enrolled (any person
    # triggers) and whenever face detection itself failed - a broken
    # detector must never leave a frame silently unexamined.
    if (OWNER_EMB is None or not detection_ok) and not triggers:
        try:
            if not triggers and FACE_DET is None and FACE_CASCADE is not None:
                small = cv2.resize(frame, None, fx=0.5, fy=0.5)
                gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
                for (x, y, w, h) in FACE_CASCADE.detectMultiScale(
                        gray, scaleFactor=1.2, minNeighbors=6, minSize=(40, 40)):
                    triggers.append((int(x * 2), int(y * 2), int(w * 2), int(h * 2)))
            if not triggers and HOG is not None:
                small = cv2.resize(frame, None, fx=0.5, fy=0.5)
                rects, _weights = HOG.detectMultiScale(small, winStride=(8, 8),
                                                       scale=1.05, hitThreshold=0.5)
                for (x, y, w, h) in rects:
                    triggers.append((int(x * 2), int(y * 2), int(w * 2), int(h * 2)))
        except Exception:
            logging.exception("fallback detection failed - frame yields no "
                              "owner match (fail closed)")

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


def _nms(boxes, iou_thresh=0.4):
    """Non-maximum suppression on [x, y, w, h, score] boxes."""
    if boxes is None or len(boxes) == 0:
        return boxes
    x1 = boxes[:, 0]
    y1 = boxes[:, 1]
    x2 = boxes[:, 0] + boxes[:, 2]
    y2 = boxes[:, 1] + boxes[:, 3]
    scores = boxes[:, -1]
    areas = (x2 - x1) * (y2 - y1)
    order = scores.argsort()[::-1]
    keep = []
    while order.size > 0:
        i = order[0]
        keep.append(i)
        xx1 = np.maximum(x1[i], x1[order[1:]])
        yy1 = np.maximum(y1[i], y1[order[1:]])
        xx2 = np.minimum(x2[i], x2[order[1:]])
        yy2 = np.minimum(y2[i], y2[order[1:]])
        w = np.maximum(0.0, xx2 - xx1)
        h = np.maximum(0.0, yy2 - yy1)
        inter = w * h
        iou = inter / (areas[i] + areas[order[1:]] - inter + 1e-6)
        order = order[1:][iou <= iou_thresh]
    return boxes[keep]


def grab_screen(sct, monitor):
    img = np.asarray(sct.grab(monitor))
    bgr = cv2.cvtColor(img, cv2.COLOR_BGRA2BGR)
    return cv2.resize(bgr, SCREEN_SIZE)


def timed_out(args, t0):
    return bool(args.duration) and (time.time() - t0) > args.duration


def record_session(cap, first_frame, rec, sct, monitor, args, t0,
                   stop_check=None):
    """Record webcam + screen until STALE_SECONDS pass with no triggering face.

    Returns True if the user quit from the preview window (or --duration
    expired); the caller releases the camera and handles final cleanup.
    ``stop_check`` (optional callable) lets a Windows service stop cleanly.
    """
    rec.start(first_frame)
    if not args.no_beep:
        beep()
    last_seen = time.time()
    bad_reads = 0

    while True:
        if stop_check and stop_check():
            rec.stop()
            return True
        ok, frame = cap.read()
        if not ok:
            bad_reads += 1
            if bad_reads > MAX_BAD_READS:
                print("[guard] camera stopped delivering frames - resampling")
                rec.stop()
                return False
            time.sleep(0.1)
            continue
        bad_reads = 0

        now = time.time()
        if timed_out(args, t0):
            return True

        triggers, owners = analyze(frame)
        found = bool(triggers)
        if found:
            last_seen = now
            try:
                save_intruder_snapshot(frame)
            except Exception as e:
                logging.warning("intruder snapshot failed: %s", e)
        if not found and now - last_seen > STALE_SECONDS:
            rec.stop()
            return False                     # stranger left -> back to idle

        annotated = stamp_overlay(frame.copy(), True, found)
        for (x, y, w, h) in triggers:
            cv2.rectangle(annotated, (x, y), (x + w, y + h), (0, 255, 0), 2)
        for (x, y, w, h) in owners:
            cv2.rectangle(annotated, (x, y), (x + w, y + h), (255, 255, 0), 2)

        rec.write_cam(annotated)
        try:
            screen = grab_screen(sct, monitor)
        except Exception:
            screen = np.zeros((SCREEN_SIZE[1], SCREEN_SIZE[0], 3), np.uint8)
        screen = stamp_overlay(screen, True, False)
        rec.write_screen(screen)

        if not args.no_preview:
            cv2.imshow("SentinelFace (press q to quit)", annotated)
            if cv2.waitKey(1) & 0xFF == ord("q"):
                return True


def main(argv=None, stop_check=None):
    """Run the duty-cycled monitor.

    stop_check: optional callable returning True when asked to stop (used
    by the Windows service to shut down cleanly).
    """
    ap = argparse.ArgumentParser(description="Record webcam + screen when a stranger appears")
    ap.add_argument("--camera", type=int, default=0, help="preferred camera index")
    ap.add_argument("--no-preview", action="store_true", help="hide the live window")
    ap.add_argument("--duration", type=float, default=0, help="auto-quit after N seconds")
    ap.add_argument("--no-beep", action="store_true", help="silent on record start")
    args = ap.parse_args(argv)

    rec = Recorder(RECORD_DIR)
    sct = mss.MSS()
    monitor = sct.monitors[1]           # primary monitor
    t0 = time.time()
    cap = None
    printed_cam = False
    camera_errors = 0

    # Tamper-resistant PID file (DPAPI-sealed): a plain-text or forged
    # file fails verification and is discarded.
    security.write_pid(PID_FILE)

    print("[guard] running (duty-cycle: camera samples every "
          f"{CYCLE_SECONDS:.0f}s, LED off between samples)")
    if OWNER_EMB is not None:
        print("[guard] mode: enrolled faces excluded - only strangers trigger recording")
    else:
        print("[guard] mode: no owner enrolled - any person triggers recording "
              "(run setup to enroll faces)")
    security.audit("monitor_start", pid=os.getpid(),
                   enrolled=OWNER_EMB is not None)

    try:
        if not detection_ready():
            # Never silently run "monitoring" with no ability to detect:
            # surface the failure to the caller (service log / GUI banner).
            security.audit("detection_unavailable")
            raise RuntimeError(
                "no face/body detector available - refusing to claim "
                "monitoring (fail closed)")
        while True:
            # ---- IDLE: camera released, LED dark, wait for next sample ----
            security.write_state("idle")
            wait_until = time.time() + CYCLE_SECONDS
            while time.time() < wait_until:
                if timed_out(args, t0) or (stop_check and stop_check()):
                    return
                if not args.no_preview:
                    cv2.imshow("SentinelFace (press q to quit)", idle_placeholder())
                    if cv2.waitKey(100) & 0xFF == ord("q"):
                        return
                else:
                    time.sleep(0.2)

            # ---- SAMPLE: camera on for a moment, look for a stranger ----
            try:
                cap, idx = open_camera(args.camera)
                camera_errors = 0
            except RuntimeError as e:
                # Camera unavailable: retry quietly instead of dying.
                # Fail closed - with no frame there is never a "known" face.
                camera_errors += 1
                if camera_errors == 1:
                    logging.error("camera unavailable - retrying: %s", e)
                    security.audit("camera_unavailable")
                    print(f"[guard] {e}")
                security.write_state("no-camera")
                if stop_check and stop_check():
                    return
                time.sleep(max(CYCLE_SECONDS, 5.0))
                continue
            if not printed_cam:
                print(f"[guard] using camera {idx}")
                printed_cam = True
            security.write_state("monitoring")
            hits = 0
            frame = None
            for _ in range(SAMPLE_FRAMES):
                if stop_check and stop_check():
                    break
                ok, frame = cap.read()
                if not ok:
                    break
                triggers, owners = analyze(frame)
                if triggers:
                    hits += 1
                if not args.no_preview:
                    shown = stamp_overlay(frame.copy(), False, bool(triggers))
                    for (x, y, w, h) in triggers:
                        cv2.rectangle(shown, (x, y), (x + w, y + h), (0, 255, 0), 2)
                    for (x, y, w, h) in owners:
                        cv2.rectangle(shown, (x, y), (x + w, y + h), (255, 255, 0), 2)
                    cv2.imshow("SentinelFace (press q to quit)", shown)
                    if cv2.waitKey(1) & 0xFF == ord("q"):
                        return
                if hits >= MIN_SAMPLE_HITS:
                    break

            if stop_check and stop_check():
                cap.release()
                return

            if hits >= MIN_SAMPLE_HITS and frame is not None:
                security.audit("recording_start")
                quit_requested = record_session(cap, frame, rec, sct, monitor,
                                               args, t0, stop_check=stop_check)
                if quit_requested:
                    return
                print("[guard] stranger left - camera released (LED off), back to idle")

            cap.release()
            cap = None
            security.write_state("camera_off")   # LED dark between samples
    except KeyboardInterrupt:
        pass
    finally:
        rec.stop()
        if cap is not None:
            cap.release()
        cv2.destroyAllWindows()
        security.clear_pid(PID_FILE, pid=os.getpid())
        security.audit("monitor_stop")
        security.write_state("stopped")
        print("[guard] exited")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        logging.exception("fatal error")   # no console - keep it in guard.log
        raise
