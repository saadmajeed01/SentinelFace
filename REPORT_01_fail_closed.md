> Historical v2.0 report. Current behavior, validation and release gates are
> documented in [AUDIT.md](AUDIT.md), [README.md](README.md) and [GONOGO.md](GONOGO.md).

# REPORT_01 — Fail-Closed Error Handling

**Scope:** `guard.py`, `verify_face.py` · **Date:** pre-launch QA · **Verdict:** PASS

## 1. Requirement

Any error in camera access, model loading or face matching must never
cause a frame to be treated as *enrolled* or *known*. The system fails
**closed**: on uncertainty, record/report rather than ignore.

## 2. Changes

| Area | Change |
|---|---|
| `guard.analyze()` | Detector exceptions are caught per-stage; the frame falls back to body/Haar detection and can never be classified as owner-matched. Owner match requires a *positive* recognizer success (`_match_owner` → `False` on any exception). |
| `guard._init_detectors()` | Wrapped: any init failure leaves `FACE_DET/FACE_REC/OWNER_EMB = None` (body-only detection, no owner treated as enrolled) and is audited (`detector_init_failed`). |
| `guard._load_owner_embeds()` | Any read/decrypt/validation error → `(None, 0.0)`: no face is ever treated as enrolled; audited (`owner_load_failed`). Validates shape, threshold finiteness, embedding finiteness. |
| `guard.owner_score()` | Returns `-1.0` (never ≥ threshold) when owner data or recognizer is missing. |
| `guard.open_camera()` | Raises `RuntimeError` when no camera on indexes 0–3 delivers frames — never returns `None` silently. |
| `guard.main()` | Camera error → logged, audited, retried on the next cycle instead of crashing or proceeding. |
| `verify_face.py` | Every failure path (missing args, no models, unreadable image, no face, camera failure, scoring exception) exits **non-zero** (1 or 2). A check can only pass when both comparisons genuinely succeeded. |

## 3. Verification

`tests/test_security.py` → `FailClosedAnalysisTests`, `CameraFailClosedTests`:

- crashing detector → zero owner boxes (never "known")
- crashing recognizer with a detected face → face lands in **triggers**
  (recorded), never in owners (ignored)
- garbage frames (`None`, empty, wrong dims) → `analyze` never raises
- corrupt `owner.npz` → `(None, 0.0)` / `load_owner() → None`
- `owner_score` without recognizer → `-1.0`
- no camera / open-but-no-frames → `RuntimeError`
- `verify_face.py` with missing args or a non-image → non-zero exit

All tests offline with mocked camera; no hardware touched.

## 4. Result

**PASS** — no error path exists that classifies a frame as enrolled or
known; verified by unit tests (exit code 0, 70/70 passing).

---

## Addendum — final QA iteration (110 tests)

- **Mid-sample camera/model fault** (`test_camera_mid_sample_disconnect_is_fail_closed`):
  a detector raising mid-sample yields **zero owner boxes** — the frame is
  never classified as known.
- **Crashing detector/recognizer** (`FailClosedAnalysisTests`, 8 tests) and
  **camera-missing / no-frames** (`CameraFailClosedTests`) still fail closed.
- **Download URL hardening**: `config.validate_download_url()` allows only
  HTTPS from `media.githubusercontent.com` / `aka.ms`; an unapproved URL
  returns `False` and audits `model_url_refused`.
- Final suite: **110/110 tests passing**, `QT_QPA_PLATFORM=offscreen`.

## Addendum — reported monitoring defects (final)

- Restored/verified the **duty cycle** end-to-end: camera opens for a
  bounded 8-frame sample, then `cap.release()` and an explicit
  `security.write_state("camera_off")` keep the LED dark between samples
  (`guard.main` and `gui.monitor_thread`).
- Recording decisions come exclusively from `guard.analyze()` triggers:
  a positively matched **trained/owner** face is placed in `owners`, never
  `triggers`, so it can never start or sustain a recording. Unknown faces
  (`triggers`) start a session that stops `STALE_SECONDS` (~10 s) after the
  last unknown face.
- New tests: `test_trained_face_never_records`,
  `test_unknown_face_records_and_stops_after_stale`,
  `test_camera_closed_between_samples`, `test_stop_after_stale_seconds`,
  plus `test_low_light_no_face_and_multiple_faces`.
- Final suite: **126/126 tests passing**.
