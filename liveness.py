"""Lightweight, ADVISORY liveness cues for face tracks.

NOT AN ANTI-SPOOFING SECURITY CONTROL.

These are cheap, model-free signals that can only *slightly* reduce the chance
that a plain static image or a short still-frame loop is accepted as a live
owner. They do NOT defeat video replay, printed photos, paper/mask cut-outs,
or a determined attacker. Blink detection from five YuNet landmarks is only a
crude proxy (YuNet supplies one point per eye, not a full eye contour), and a
replayed video of a real person blinks too. Texture and motion cues are
equally easy to satisfy with a good print or a screen recording.

Consequences for callers:
  * ``LivenessResult.is_live`` is TENTATIVE ADVICE, never identity proof and
    never a reason to *accept* an otherwise unknown face.
  * The intended use is conservative: only *downgrade* an otherwise positively
    matched owner to "unknown" when enough evidence exists and the score is
    clearly below the configured threshold. With insufficient data,
    ``is_live`` is True (neutral), so one noisy frame cannot turn the owner
    into an intruder.
  * Thresholds are heuristics for general webcams and REQUIRE real-device
    validation on the target camera, lighting and user population before even
    advisory use. No accuracy guarantee is made.

Implementation constraints: numpy only - no OpenCV, no models, no I/O.
Everything is a pure function over arrays or small in-memory per-track state,
testable without cameras or downloaded model files.

YuNet landmark order (OpenCV Zoo standard) is
[right_eye, left_eye, nose, right_mouth, left_mouth]. A detection row is
[x, y, w, h, re_x, re_y, le_x, le_y, nose_x, nose_y,
 rm_x, rm_y, lm_x, lm_y, score]; 10-value landmark sequences are also
accepted by :func:`eye_aspect_ratio` and :meth:`LivenessTracker.update`.
"""

import math
import time
from dataclasses import dataclass

import numpy as np

# Heuristic defaults (all explicitly overridable).
EAR_CLOSE_RATIO = 0.65    # EAR <= baseline * this starts a blink
EAR_REOPEN_RATIO = 0.80   # EAR >= baseline * this completes a blink
MIN_EAR_BASELINE = 0.02   # ignore implausibly small / noisy baselines
BLINKS_FOR_FULL_SCORE = 2.0
LAPLACIAN_GOOD = 200.0    # log-scaled Laplacian variance considered "textured"
HF_LOW = 0.02             # high-frequency energy ratio of a flat image
HF_HIGH = 0.25            # ratio considered sufficiently detailed
MOTION_DIFF_GOOD = 12.0   # normalized mean |difference| for clear motion
MOTION_FRAC_GOOD = 0.30   # fraction of visibly changed pixels for clear motion
DEFAULT_LIVE_THRESHOLD = 0.50
DEFAULT_MIN_FRAMES = 3
DEFAULT_EXPIRY_SECONDS = 2.0
WEIGHT_BLINK = 0.40
WEIGHT_TEXTURE = 0.35
WEIGHT_MOTION = 0.25


def _clamp01(value):
    """Clamp to [0, 1]; NaN/inf are treated as 0 (no evidence)."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    if not math.isfinite(number):
        return 0.0
    return min(1.0, max(0.0, number))


def _gray_array(crop):
    """Return a finite 2-D float array, or None when unusable."""
    if crop is None:
        return None
    try:
        arr = np.asarray(crop, dtype=np.float64)
    except (TypeError, ValueError):
        return None
    if arr.ndim != 2 or arr.size == 0 or not np.all(np.isfinite(arr)):
        return None
    return arr


def _points(landmarks):
    """Extract the five YuNet (x, y) points from a row or landmark sequence."""
    try:
        arr = np.asarray(landmarks, dtype=np.float64).ravel()
    except (TypeError, ValueError):
        return None
    if arr.size >= 15:
        arr = arr[4:14]
    if arr.size != 10 or not np.all(np.isfinite(arr)):
        return None
    return arr.reshape(5, 2)


def eye_aspect_ratio(landmarks):
    """Pseudo-EAR from the five YuNet landmarks; 0.0 when unusable.

    YuNet gives only ONE landmark per eye, so a classical 6-point eye Aspect
    Ratio cannot be computed. We use a scale-invariant proxy: the mean
    vertical distance from the eye landmarks down to the nose, divided by the
    inter-ocular distance. Eyes that close/squint move toward the nose, so the
    value drops. This is a weak, noisy proxy - never an identity or liveness
    proof. ``landmarks`` may be a 15-value detection row or the five (x, y)
    pairs (10 values).
    """
    pts = _points(landmarks)
    if pts is None:
        return 0.0
    re_eye, le_eye, nose = pts[0], pts[1], pts[2]
    inter_eye = float(np.linalg.norm(re_eye - le_eye))
    if not math.isfinite(inter_eye) or inter_eye <= 1e-6:
        return 0.0
    drop = (max(0.0, float(nose[1] - re_eye[1]))
            + max(0.0, float(nose[1] - le_eye[1]))) / 2.0
    return float(_clamp01(drop / inter_eye))


def texture_score(face_crop_gray):
    """Flat/printed/masked-face heuristic in [0, 1]; 1 = rich detail.

    Combines Laplacian variance (sharp local detail; flat/defocused/printed
    crops score low) with an FFT high-frequency energy ratio (printed or
    heavily smoothed faces lack fine detail). A plain photograph or a mask can
    easily score highly - this is only a weak cue, not spoof detection.
    Small (<3 px) or invalid crops return 0.0.
    """
    gray = _gray_array(face_crop_gray)
    if gray is None or min(gray.shape) < 3:
        return 0.0
    interior = gray[1:-1, 1:-1]
    laplacian = (gray[:-2, 1:-1] + gray[2:, 1:-1]
                 + gray[1:-1, :-2] + gray[1:-1, 2:] - 4.0 * interior)
    lap_variance = float(np.var(laplacian))
    sharpness = _clamp01(math.log1p(max(0.0, lap_variance))
                         / math.log1p(LAPLACIAN_GOOD))

    spectrum = np.abs(np.fft.fftshift(np.fft.fft2(gray))) ** 2
    total = float(spectrum.sum())
    if not math.isfinite(total) or total <= 0.0:
        return sharpness
    rows, cols = gray.shape
    yy = np.arange(rows, dtype=np.float64) - (rows - 1) / 2.0
    xx = np.arange(cols, dtype=np.float64) - (cols - 1) / 2.0
    radius = np.hypot(yy[:, None], xx[None, :])
    cutoff = 0.25 * float(radius.max())
    high_ratio = float(spectrum[radius >= cutoff].sum() / total)
    hf = _clamp01((high_ratio - HF_LOW) / (HF_HIGH - HF_LOW))
    return float(_clamp01(0.5 * sharpness + 0.5 * hf))


def _center_crop(gray, height, width):
    top = (gray.shape[0] - height) // 2
    left = (gray.shape[1] - width) // 2
    return gray[top:top + height, left:left + width]


def motion_score(previous_crop, current_crop):
    """Optical-flow-like frame difference in aligned face crops, in [0, 1].

    Both crops are mean-centred (exposure/global brightness changes are
    suppressed) and centre-cropped to a common size. The score blends the
    normalized mean absolute difference with the fraction of clearly changed
    pixels. Identical/near-identical crops score near 0; a moving face scores
    higher. A motionless real person also scores near 0, and a replayed video
    also contains motion, so this cue is advisory only - never a decision on
    its own.
    """
    prev = _gray_array(previous_crop)
    curr = _gray_array(current_crop)
    if prev is None or curr is None:
        return 0.0
    height, width = min(prev.shape[0], curr.shape[0]), min(prev.shape[1], curr.shape[1])
    if height < 2 or width < 2:
        return 0.0
    prev = _center_crop(prev, height, width)
    curr = _center_crop(curr, height, width)
    prev = prev - prev.mean()
    curr = curr - curr.mean()
    scale = max(float(np.std(prev)), float(np.std(curr)), 1.0)
    diff = np.abs(prev - curr)
    mean_diff = float(diff.mean()) / scale
    changed = float(np.mean(diff > 0.05 * scale))
    magnitude = _clamp01(mean_diff / MOTION_DIFF_GOOD)
    spread = _clamp01(changed / MOTION_FRAC_GOOD)
    return float(_clamp01(0.5 * magnitude + 0.5 * spread))


@dataclass(frozen=True)
class LivenessResult:
    """Advisory output for one track at one point in time.

    ``score`` in [0, 1] is evidence FOR liveness (higher = more evidence);
    it is deliberately capped so no single cue can make it 1.0.
    ``is_live`` is NEUTRAL (True) while there is insufficient data: the
    intended consumer only downgrades a matched owner to "unknown" when
    ``is_live`` is False, i.e. when enough frames were seen AND the score is
    clearly below the threshold. Never use it to accept an unknown face.
    """
    score: float
    is_live: bool
    reason: str
    blink_score: float = 0.0
    texture_score: float = 0.0
    motion_score: float = 0.0
    blinks: int = 0
    frames_seen: int = 0


def liveness_signal(blink_score=0.0, texture_score=0.0, motion_score=0.0,
                    live_threshold=DEFAULT_LIVE_THRESHOLD,
                    frames_seen=0, min_frames=DEFAULT_MIN_FRAMES, blinks=0):
    """Combine normalized cues into a conservative ``LivenessResult``.

    Inputs outside [0, 1] are clamped and NaN/inf count as zero evidence.
    Weights sum to 1; texture is mandatory for a high score because a flat
    (e.g. plain printed) crop should never look convincingly live on blinks
    and motion alone. ``is_live`` becomes False only after ``min_frames``
    observations with a score strictly below ``live_threshold``.
    """
    blink = _clamp01(blink_score)
    texture = _clamp01(texture_score)
    motion = _clamp01(motion_score)
    score = _clamp01(WEIGHT_BLINK * blink * (0.5 + 0.5 * texture)
                     + WEIGHT_TEXTURE * texture
                     + WEIGHT_MOTION * motion * (0.5 + 0.5 * texture))
    try:
        threshold = float(live_threshold)
    except (TypeError, ValueError):
        threshold = DEFAULT_LIVE_THRESHOLD
    if not math.isfinite(threshold):
        threshold = DEFAULT_LIVE_THRESHOLD
    threshold = _clamp01(threshold)
    enough = int(frames_seen) >= max(1, int(min_frames))
    live = (not enough) or score >= threshold
    reason = ("insufficient_data" if not enough
              else "live" if live else "non_live")
    return LivenessResult(score=score, is_live=bool(live), reason=reason,
                          blink_score=blink, texture_score=texture,
                          motion_score=motion, blinks=int(blinks),
                          frames_seen=int(frames_seen))


@dataclass
class _TrackState:
    """Per-track temporal state; private implementation detail."""
    baseline: float = 0.0
    closed: bool = False
    blinks: int = 0
    frames: int = 0
    last_seen: float = 0.0
    prev_crop: np.ndarray = None


def _update_blink(state, ear, close_ratio, reopen_ratio):
    """Advance blink hysteresis; count a blink when the eye re-opens."""
    if not math.isfinite(ear) or ear <= MIN_EAR_BASELINE:
        return
    if state.baseline <= 0.0:
        state.baseline = ear
        return
    # Slow decay avoids locking onto a stale high baseline as lighting/pose
    # change, while still requiring a real drop to register a blink.
    state.baseline = max(ear, state.baseline * 0.995)
    baseline = state.baseline
    if state.closed:
        if ear >= baseline * reopen_ratio:
            state.closed = False
            state.blinks += 1
    elif ear <= baseline * close_ratio:
        state.closed = True


class LivenessTracker:
    """Small in-memory temporal state keyed by track id.

    ``update(track_id, landmarks, face_crop_gray)`` advances the track and
    returns a :class:`LivenessResult`. A track unseen for ``expiry_seconds``
    is discarded automatically on its next update (or via ``prune``), so
    recycled track ids cannot inherit stale blink/motion evidence. Inject a
    ``clock`` (e.g. a fake) for deterministic tests; no sleeping is required.
    """

    def __init__(self, expiry_seconds=DEFAULT_EXPIRY_SECONDS,
                 min_frames=DEFAULT_MIN_FRAMES,
                 live_threshold=DEFAULT_LIVE_THRESHOLD,
                 close_ratio=EAR_CLOSE_RATIO,
                 reopen_ratio=EAR_REOPEN_RATIO,
                 clock=time.monotonic):
        self.expiry_seconds = float(expiry_seconds)
        self.min_frames = int(min_frames)
        self.live_threshold = float(live_threshold)
        self.close_ratio = float(close_ratio)
        self.reopen_ratio = float(reopen_ratio)
        self._clock = clock
        self._tracks = {}

    def update(self, track_id, landmarks, face_crop_gray=None):
        """Advance one track; return an advisory :class:`LivenessResult`."""
        now = float(self._clock())
        state = self._tracks.get(track_id)
        if state is not None and (now - state.last_seen) > self.expiry_seconds:
            del self._tracks[track_id]
            state = None
        if state is None:
            state = _TrackState()
            self._tracks[track_id] = state
        state.last_seen = now
        state.frames += 1

        _update_blink(state, eye_aspect_ratio(landmarks),
                      self.close_ratio, self.reopen_ratio)
        crop = _gray_array(face_crop_gray)
        texture = texture_score(crop) if crop is not None else 0.0
        motion = motion_score(state.prev_crop, crop)
        if crop is not None:
            side = min(96, crop.shape[0], crop.shape[1])
            state.prev_crop = np.array(_center_crop(crop, side, side), copy=True)

        blink = min(1.0, state.blinks / BLINKS_FOR_FULL_SCORE)
        return liveness_signal(
            blink, texture, motion, live_threshold=self.live_threshold,
            frames_seen=state.frames, min_frames=self.min_frames,
            blinks=state.blinks)

    def reset(self, track_id=None):
        """Forget one track, or all tracks when ``track_id`` is None."""
        if track_id is None:
            self._tracks.clear()
        else:
            self._tracks.pop(track_id, None)

    def prune(self, now=None):
        """Drop tracks unseen for longer than ``expiry_seconds``."""
        now = float(self._clock() if now is None else now)
        stale = [key for key, state in self._tracks.items()
                 if (now - state.last_seen) > self.expiry_seconds]
        for key in stale:
            del self._tracks[key]
        return len(stale)

    def track_ids(self):
        """Return a tuple of currently tracked ids."""
        return tuple(self._tracks)


__all__ = [
    "LivenessResult", "LivenessTracker", "eye_aspect_ratio",
    "liveness_signal", "motion_score", "texture_score",
]
