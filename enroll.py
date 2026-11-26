"""
Guided multi-person face enrollment for SentinelFace.

Walks each person through pose + expression checkpoints in front of the
camera, collects face embeddings, and saves them to guard.OWNER_PATH so
the monitor ignores every enrolled face.

Usage:
    python enroll.py                 # enroll exactly ONE face (appends to existing)
    python enroll.py --name Alice    # same, with a display name
Run it again to add another face; up to 50 faces are supported.

Keys during enrollment:
    SPACE = skip current step / continue when prompted
    Q     = abort everything (nothing is saved)
"""

import argparse
import io
import logging
import sys
import time

import cv2
import numpy as np

import guard
import security

WINDOW = "SentinelFace enrollment"
STEPS = [
    ("FACE FORWARD", "look straight into the camera"),
    ("LOOK LEFT", "turn your head to the left"),
    ("LOOK RIGHT", "turn your head to the right"),
    ("LOOK UP", "tilt your head up"),
    ("LOOK DOWN", "look down toward your keyboard"),
    ("TILT LEFT", "tilt your left ear toward your shoulder"),
    ("TILT RIGHT", "tilt your right ear toward your shoulder"),
    ("SMILE", "big natural smile, teeth visible"),
    ("SURPRISED", "raise eyebrows, open your mouth a little"),
    ("SERIOUS", "flat expression, slight frown"),
    ("HAND ON CHIN", "rest hand on chin (partial occlusion)"),
    ("HAND ON CHEEK", "rest hand on cheek (partial occlusion)"),
]
SAMPLES_PER_STEP = 6        # more samples per pose for robustness
MIN_STEP_SAMPLES = 2        # require at least 2 per step
STEP_TIMEOUT = 8.0          # seconds per step before moving on
CAPTURE_INTERVAL = 0.35     # seconds between accepted captures
MIN_PERSON_SAMPLES = 20     # below this, the person redoes their turn
NEAR_DUPLICATE = 0.98       # slightly more tolerant deduplication
MAX_FACES = 50              # hard ceiling supported by the enrollment store


def _embed(frame, row):
    aligned = guard.FACE_REC.alignCrop(frame, row)
    feat = np.asarray(guard.FACE_REC.feature(aligned), dtype="float32").ravel()
    n = np.linalg.norm(feat)
    return feat / n if n else feat


def _draw(frame, lines):
    """lines: list of (text, y, scale, color, thickness)."""
    for text, y, scale, color, thick in lines:
        cv2.putText(frame, text, (20, y), cv2.FONT_HERSHEY_SIMPLEX, scale,
                    color, thick, cv2.LINE_AA)
    return frame


def _wait_ready(cap, person_no, total):
    """Live preview + 'press SPACE' prompt. Returns False if the user aborts."""
    while True:
        ok, frame = cap.read()
        if not ok:
            time.sleep(0.1)
            continue
        frame = (frame.astype("float32") * 0.4).astype("uint8")
        _draw(frame, [
            (f"PERSON {person_no} OF {total}", 90, 1.1, (0, 255, 255), 3),
            ("get ready to face the camera", 150, 0.7, (255, 255, 255), 2),
            ("follow the on-screen pose instructions,", 210, 0.6, (200, 200, 200), 1),
            ("hold each pose until the bar fills", 245, 0.6, (200, 200, 200), 1),
            ("", 300, 0.6, (200, 200, 200), 1),
            ("SPACE = start     Q = abort", 340, 0.75, (0, 255, 0), 2),
        ])
        cv2.imshow(WINDOW, frame)
        key = cv2.waitKey(30) & 0xFF
        if key == ord(" "):
            return True
        if key in (ord("q"), 27):
            return False


def _collect_person(cap, person_no, total):
    """Run all pose/expression steps for one person. Returns feats or None (abort)."""
    feats = []

    for step_idx, (title, hint) in enumerate(STEPS):
        step_count = 0
        t0 = time.time()
        last_capture = 0.0
        advanced = False

        while not advanced:
            ok, frame = cap.read()
            if not ok:
                time.sleep(0.1)
                continue
            now = time.time()
            elapsed = now - t0

            # --- capture samples for this step ---
            if (now - last_capture >= CAPTURE_INTERVAL
                    and step_count < SAMPLES_PER_STEP):
                guard.FACE_DET.setInputSize((frame.shape[1], frame.shape[0]))
                _score, faces = guard.FACE_DET.detect(frame)
                if faces is not None and len(faces):
                    row = max(faces, key=lambda r: float(r[-1]))
                    feat = _embed(frame, row)
                    if not feats or max(float(feat @ f) for f in feats) < NEAR_DUPLICATE:
                        feats.append(feat)
                        step_count += 1
                    last_capture = now
                    x, y, w, h = [int(v) for v in row[:4]]
                    cv2.rectangle(frame, (x, y), (x + w, y + h), (0, 255, 0), 2)

            # --- advance conditions ---
            if step_count >= SAMPLES_PER_STEP or elapsed > STEP_TIMEOUT:
                advanced = True
                guard.beep()

            # --- overlay ---
            bar_x, bar_y, bar_w, bar_h = 20, 150, 600, 26
            frac = min(1.0, max(step_count / SAMPLES_PER_STEP,
                                elapsed / STEP_TIMEOUT))
            cv2.rectangle(frame, (bar_x, bar_y), (bar_x + bar_w, bar_y + bar_h),
                          (60, 60, 60), -1)
            cv2.rectangle(frame, (bar_x, bar_y),
                          (bar_x + int(bar_w * frac), bar_y + bar_h),
                          (0, 200, 0), -1)
            _draw(frame, [
                (f"PERSON {person_no}/{total}    STEP {step_idx + 1}/{len(STEPS)}",
                 50, 0.8, (0, 255, 255), 2),
                (title, 120, 1.0, (255, 255, 255), 3),
                (hint, 215, 0.65, (200, 200, 200), 2),
                (f"step samples: {step_count}/{SAMPLES_PER_STEP}    "
                 f"total: {len(feats)}    {max(0.0, STEP_TIMEOUT - elapsed):.0f}s",
                 275, 0.6, (255, 255, 255), 2),
                ("hold the pose... SPACE = skip step    Q = abort",
                 330, 0.6, (150, 150, 150), 2),
            ])
            cv2.imshow(WINDOW, frame)

            key = cv2.waitKey(1) & 0xFF
            if key in (ord("q"), 27):
                return None
            if key == ord(" "):
                advanced = True

    return feats


def _compute_threshold(unit, people):
    """Per-person-calibrated match threshold (lenient)."""
    group_mins = []
    for pid in np.unique(people):
        g = unit[people == pid]
        if len(g) < 2:
            continue
        sims = g @ g.T
        off = sims[~np.eye(len(g), dtype=bool)]
        group_mins.append(float(off.min()))
    base = min(group_mins) if group_mins else 1.0
    # More lenient: lower floor (0.25), smaller margin (0.03), lower ceiling (0.42)
    return float(np.clip(base - 0.03, 0.25, 0.42))


def _write_owner(emb, people, names=None, threshold=None):
    """Persist embeddings + threshold to guard.OWNER_PATH.

    The payload is DPAPI-sealed at rest (biometric PII is never written
    as plaintext) and the file ACL is restricted to the current user.

    names (optional): per-sample display names, parallel to people.
    threshold (optional): explicit match threshold; when None it is
    calibrated per person via _compute_threshold().
    """
    emb = np.asarray(emb, dtype="float32")
    people = np.asarray(people, dtype=np.int16)
    if emb.ndim != 2 or emb.shape[0] != people.shape[0]:
        raise ValueError("embeddings and people must be parallel arrays")
    if len(np.unique(people)) > MAX_FACES:
        raise ValueError(f"at most {MAX_FACES} faces may be enrolled")
    norms = np.linalg.norm(emb, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    if threshold is None:
        threshold = _compute_threshold(emb / norms, people)
    else:
        threshold = float(np.clip(threshold, 0.25, 0.42))
    save = {
        "embeddings": emb,
        "threshold": np.float32(threshold),
        "people": people,
        "created": np.str_(time.strftime("%Y-%m-%dT%H:%M:%S")),
    }
    if names is not None:
        # unicode (never object/pickle) so loading needs no allow_pickle
        save["names"] = np.asarray([str(n) for n in names])
    buf = io.BytesIO()
    np.savez(buf, **save)
    # fail closed: a sealing error aborts the save instead of writing
    # unencrypted biometric data to disk
    security.write_payload(guard.OWNER_PATH, buf.getvalue())
    return {
        "people": int(len(np.unique(people))),
        "samples": int(len(emb)),
        "threshold": threshold,
        "path": str(guard.OWNER_PATH),
    }


def load_owner():
    """Load the persisted enrollment, or None when absent/unreadable.

    Fail closed: undecryptable/corrupt data returns None (the app then
    treats every face as unknown rather than trusting damaged PII).
    """
    if not guard.OWNER_PATH.exists():
        return None
    try:
        raw = security.read_payload(guard.OWNER_PATH)
        data = np.load(io.BytesIO(raw), allow_pickle=False)
        result = {
            "embeddings": np.asarray(data["embeddings"], dtype="float32"),
            "people": np.asarray(data["people"]),
            "threshold": float(data["threshold"]),
        }
        if "names" in data.files:
            try:
                result["names"] = np.asarray(data["names"])
            except Exception:
                # legacy object-array names require pickle: refuse to
                # unpickle (code-execution risk) and drop the labels
                logging.warning("owner labels dropped (legacy pickle "
                                "format refused)")
        if not security.is_sealed(guard.OWNER_PATH.read_bytes()):
            security.migrate_legacy(guard.OWNER_PATH)
        return result
    except Exception as e:
        logging.error("failed to load owner data: %s", e)
        security.audit("owner_load_failed")
        return None


def set_threshold(threshold):
    """Rewrite owner.npz with a new match threshold (e.g. from settings).

    Returns the updated summary dict, or None when nothing is enrolled.
    """
    data = load_owner()
    if data is None:
        return None
    summary = _write_owner(
        data["embeddings"],
        data["people"],
        names=data.get("names"),
        threshold=threshold,
    )
    logging.info("owner threshold updated to %.3f", summary["threshold"])
    return summary


def _save(feats, people):
    """Persist a freshly collected set of embeddings."""
    return _write_owner(np.stack(feats), np.asarray(people))


def add_face(feats, name=None, existing=None):
    """Add EXACTLY ONE face to the enrolled set, preserving all others.

    This is the only supported enrollment path: every wizard run calls it
    once. ``existing`` may be a dict from load_owner(); when omitted the
    current on-disk enrollment is loaded. Returns the written summary.
    """
    feats = np.asarray(feats, dtype="float32")
    if feats.ndim != 2 or len(feats) == 0:
        raise ValueError("at least one embedding is required")
    data = load_owner() if existing is None else existing
    if data is not None:
        emb = np.concatenate([data["embeddings"], feats], axis=0)
        people = np.concatenate([
            np.asarray(data["people"], dtype=np.int16),
            np.full(len(feats), int(np.max(data["people"])) + 1
                    if len(data["people"]) else 0, dtype=np.int16)])
        names = list(data.get("names", [])) + [str(name or "Person")] * len(feats)
    else:
        emb = feats
        people = np.zeros(len(feats), dtype=np.int16)
        names = [str(name or "Person")] * len(feats)
    summary = _write_owner(emb, people, names=names)
    summary["added_face"] = str(name or "Person")
    security.audit("face_added", samples=len(feats))
    return summary


def run_wizard(camera_index=0, merge_with=None, name=None):
    """Enroll ONE face and append it to the existing owner.npz.

    The old ``num_people`` stepper is intentionally gone: each run adds one
    face, and subsequent runs accumulate (up to MAX_FACES). ``merge_with``
    is kept for callers that already loaded the enrollment.
    """
    if guard.FACE_DET is None or guard.FACE_REC is None:
        print("face models missing - run setup first")
        logging.error("enrollment aborted: face models missing")
        return None

    cap, idx = guard.open_camera(camera_index)
    print(f"camera {idx} open - enrolling one face")
    feats, aborted = None, False

    try:
        while True:
            if not _wait_ready(cap, 1, 1):
                aborted = True
                break
            feats = _collect_person(cap, 1, 1)
            if feats is None:
                aborted = True
                break
            if len(feats) >= MIN_PERSON_SAMPLES:
                break
            # too few samples - retry this single face
            ok, frame = cap.read()
            if ok:
                frame = (frame.astype("float32") * 0.4).astype("uint8")
                _draw(frame, [
                    (f"only {len(feats)} samples (need {MIN_PERSON_SAMPLES})",
                     150, 0.8, (0, 0, 255), 2),
                    ("SPACE = try again", 230, 0.7, (0, 255, 0), 2),
                    ("Q = abort", 280, 0.7, (150, 150, 150), 2),
                ])
                cv2.imshow(WINDOW, frame)
            key = cv2.waitKey(0) & 0xFF
            if key in (ord("q"), 27):
                aborted = True
                break
    finally:
        cap.release()
        cv2.destroyAllWindows()

    if aborted or not feats:
        print("enrollment aborted - nothing saved")
        logging.warning("enrollment aborted by user")
        return None

    # Always accumulate: one wizard run == one added face.
    summary = add_face(feats, name=name, existing=merge_with)
    print(f"saved {summary['samples']} samples for {summary['people']} "
          f"face(s) -> {summary['path']} "
          f"(threshold {summary['threshold']:.3f})")
    logging.info("enrollment saved: %d faces, %d samples, threshold %.3f",
                 summary["people"], summary["samples"], summary["threshold"])
    return summary


def main():
    ap = argparse.ArgumentParser(description="Enroll faces for SentinelFace")
    ap.add_argument("--camera", type=int, default=0)
    ap.add_argument("--name", default=None,
                    help="display name for the single face being enrolled")
    args = ap.parse_args()
    # Each invocation enrolls exactly one face and always appends.
    summary = run_wizard(args.camera, merge_with=load_owner(), name=args.name)
    return 0 if summary else 1


if __name__ == "__main__":
    sys.exit(main())
