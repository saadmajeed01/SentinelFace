"""Validated encrypted enrollment storage and compatibility Add Face launcher.

The GUI is the only capture workflow; existing SFace NPZ files remain
compatible. Biometric payloads never fall back to plaintext on save.
"""

import argparse
import io
import logging
import sys
import time

import numpy as np

import guard
import security

MAX_FACES = 50


def _embed(frame, row):
    if guard.FACE_REC is None:
        raise RuntimeError("Face recognition model is unavailable")
    aligned = guard.FACE_REC.alignCrop(frame, row)
    feat = np.asarray(guard.FACE_REC.feature(aligned), dtype="float32").ravel()
    n = np.linalg.norm(feat)
    if not np.isfinite(n) or n <= 0 or not np.all(np.isfinite(feat)):
        raise ValueError("Invalid face embedding")
    return feat / n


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
    return float(np.clip(base - 0.03, 0.25, 0.45))


def _write_owner(emb, people, names=None, threshold=None):
    """Persist embeddings + threshold to guard.OWNER_PATH.

    The payload is DPAPI-sealed at rest (biometric PII is never written
    as plaintext) and the file ACL is restricted to the current user.

    names (optional): per-sample display names, parallel to people.
    threshold (optional): explicit match threshold; when None it is
    calibrated per person via _compute_threshold().
    """
    emb = np.asarray(emb, dtype="float32")
    raw_people = np.asarray(people)
    if raw_people.ndim != 1 or not np.issubdtype(raw_people.dtype, np.number):
        raise ValueError("people must be a one-dimensional numeric array")
    if not np.all(np.isfinite(raw_people)) or np.any(raw_people != np.floor(raw_people)) or np.any(raw_people < 0) or np.any(raw_people > 32767):
        raise ValueError("person ids must be nonnegative int16 values")
    people = raw_people.astype(np.int16)
    if emb.ndim != 2 or people.ndim != 1 or emb.shape[0] != people.shape[0]:
        raise ValueError("embeddings and people must be parallel arrays")
    if not np.all(np.isfinite(emb)) or np.any(people < 0):
        raise ValueError("invalid enrollment values")
    if len(emb) and np.any(np.linalg.norm(emb, axis=1) <= 0):
        raise ValueError("zero face embedding")
    if names is not None and len(names) != len(people):
        raise ValueError("names must be parallel to people")
    if threshold is not None and not np.isfinite(float(threshold)):
        raise ValueError("invalid threshold")
    if len(np.unique(people)) > MAX_FACES:
        raise ValueError(f"at most {MAX_FACES} faces may be enrolled")
    norms = np.linalg.norm(emb.astype(np.float64), axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    if threshold is None:
        threshold = _compute_threshold(emb / norms, people)
    else:
        threshold = float(np.clip(threshold, 0.25, 0.45))
    save = {
        "embeddings": emb,
        "threshold": np.float32(threshold),
        "people": people,
        "embedding_model": np.str_(guard.SFACE_NAME),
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
    with guard.MODEL_LOCK:
        guard.OWNER_EMB = (emb / norms).astype(np.float32)
        guard.OWNER_THRESHOLD = float(threshold)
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
    source = guard.OWNER_PATH
    if not source.exists():
        source = guard.LEGACY_DIR / guard.OWNER_PATH.name
        if not source.exists():
            return None
    try:
        raw = security.read_payload(source)
        data = np.load(io.BytesIO(raw), allow_pickle=False)
        result = {
            "embeddings": np.asarray(data["embeddings"], dtype="float32"),
            "people": np.asarray(data["people"]),
            "threshold": float(data["threshold"]),
        }
        if "embedding_model" in data.files and str(data["embedding_model"]) != guard.SFACE_NAME:
            raise ValueError("incompatible embedding model")
        emb, people = result["embeddings"], result["people"]
        if (emb.ndim != 2 or people.ndim != 1 or len(emb) != len(people)
                or not np.all(np.isfinite(emb)) or np.any(people < 0)
                or np.any(np.linalg.norm(emb, axis=1) <= 0)
                or not np.isfinite(result["threshold"])
                or not 0.25 <= result["threshold"] <= 0.45):
            raise ValueError("invalid enrollment payload")
        if "names" in data.files:
            try:
                labels = np.asarray(data["names"])
                if labels.ndim == 1 and len(labels) == len(people):
                    result["names"] = labels
            except Exception:
                # legacy object-array names require pickle: refuse to
                # unpickle (code-execution risk) and drop the labels
                logging.warning("owner labels dropped (legacy pickle "
                                "format refused)")
        if source != guard.OWNER_PATH:
            security.write_payload(guard.OWNER_PATH, raw)
        elif not security.is_sealed(guard.OWNER_PATH.read_bytes()):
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
    if data is None and (guard.OWNER_PATH.exists() or (guard.LEGACY_DIR / guard.OWNER_PATH.name).exists()):
        raise ValueError("Existing enrollment is unreadable; refusing to overwrite it")
    if data is not None:
        emb = np.concatenate([data["embeddings"], feats], axis=0)
        people = np.concatenate([
            np.asarray(data["people"], dtype=np.int16),
            np.full(len(feats), int(np.max(data["people"])) + 1
                    if len(data["people"]) else 0, dtype=np.int16)])
        names = list(data.get("names", [f"Person {int(p) + 1}" for p in data["people"]])) + [str(name or "Person")] * len(feats)
    else:
        emb = feats
        people = np.zeros(len(feats), dtype=np.int16)
        names = [str(name or "Person")] * len(feats)
    summary = _write_owner(emb, people, names=names)
    summary["added_face"] = str(name or "Person")
    security.audit("face_added", samples=len(feats))
    return summary


def run_wizard(camera_index=0, merge_with=None, name=None):
    """Compatibility CLI delegates to the same consent-based Add Face dialog."""
    from PyQt6.QtWidgets import QApplication
    from gui.enrollment_wizard import EnrollmentWizard
    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName("SentinelFace")
    dialog = EnrollmentWizard(camera_index=camera_index)
    dialog._initial_name = name
    return load_owner() if dialog.exec() else None


def main():
    ap = argparse.ArgumentParser(description="Open SentinelFace Add Face")
    ap.add_argument('--camera', type=int, default=0)
    ap.add_argument('--name', default=None)
    args = ap.parse_args()
    return 0 if run_wizard(args.camera, name=args.name) is not None else 1


if __name__ == '__main__':
    sys.exit(main())
