"""
One-off verification for SentinelFace's owner-exclusion.

Scores two faces against the enrolled owner data:
  1. a stranger photo file (passed as argv[1])  - must score BELOW threshold (would record)
  2. a live camera frame of the owner           - must score AT/ABOVE threshold (would be ignored)

Exit code 0 = both PASS, 1 = at least one FAIL, 2 = could not complete a check.

Fail closed: every error path (missing models, unreadable owner data,
detector/scoring exception, camera failure) exits non-zero - a check can
only pass when both comparisons genuinely succeeded.
"""

import sys
import time

import cv2

import guard

_FAIL_SCORE = "FAIL: scoring error ({err}) - cannot verify (fail closed)"


def face_row(img):
    if guard.FACE_DET is None:
        return None
    guard.FACE_DET.setInputSize((img.shape[1], img.shape[0]))
    _score, faces = guard.FACE_DET.detect(img)
    if faces is None or not len(faces):
        return None
    return max(faces, key=lambda r: float(r[-1]))


def score_image(img):
    """Owner similarity of the most prominent face, or None (fail closed:
    no face / no recognizer / scoring error all mean 'cannot verify')."""
    if guard.FACE_REC is None or guard.OWNER_EMB is None:
        return None
    try:
        row = face_row(img)
        if row is None:
            return None
        aligned = guard.FACE_REC.alignCrop(img, row)
        return guard.owner_score(aligned)
    except Exception as exc:          # never report a score we could not compute
        print(_FAIL_SCORE.format(err=exc))
        return None


def main():
    try:
        return _run()
    except Exception as exc:          # fail closed: no exception = no PASS
        print(f"FAIL: verification aborted ({exc})")
        return 2


def _run():
    if len(sys.argv) < 2:
        print("usage: python verify_face.py <stranger_image>")
        return 2
    if cv2.imread(sys.argv[1]) is None:
        print("FAIL: cannot read stranger image")
        return 2
    guard.initialize_models()
    if guard.OWNER_EMB is None or guard.FACE_REC is None:
        print("FAIL: owner face or models not loaded")
        return 2

    thr = guard.OWNER_THRESHOLD
    print(f"enrolled threshold: {thr:.3f} "
          f"({len(guard.OWNER_EMB)} owner samples)\n")
    ok = True

    # --- check 1: stranger image ---
    stranger = cv2.imread(sys.argv[1])
    if stranger is None:
        print(f"FAIL: cannot read stranger image {sys.argv[1]}")
        ok = False
    else:
        s = score_image(stranger)
        if s is None:
            print("FAIL: no face found in stranger image")
            ok = False
        else:
            verdict = "RECORD (correct)" if s < thr else "IGNORED (WRONG - would miss intruder)"
            passed = s < thr
            ok = ok and passed
            print(f"stranger image : score {s:.3f} -> {verdict}")

    # --- check 2: live owner frame ---
    try:
        cap, idx = guard.open_camera(0)
    except RuntimeError as e:
        print(f"FAIL: cannot open camera ({e})")
        return 2
    time.sleep(0.6)
    got, frame = cap.read()
    cap.release()
    if not got:
        print("FAIL: camera delivered no frame")
        return 2

    s = score_image(frame)
    if s is None:
        print("FAIL: no face detected on the live camera - sit in front of the laptop")
        return 2
    verdict = "IGNORED (correct)" if s >= thr else "WOULD RECORD (WRONG - records the owner)"
    passed = s >= thr
    ok = ok and passed
    print(f"owner live frame: score {s:.3f} -> {verdict}")

    print("\nRESULT:", "ALL CHECKS PASSED" if ok else "CHECK FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
