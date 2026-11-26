> Historical v2.0 report. Current behavior, validation and release gates are
> documented in [AUDIT.md](AUDIT.md), [README.md](README.md) and [GONOGO.md](GONOGO.md).

# REPORT_05 — Logging Hygiene, Consent & Privacy Controls

**Scope:** `security.py`, GUI (`enrollment_wizard`, `face_manager`,
`main_window`), `PRIVACY.md` · **Verdict:** PASS

## 1. Requirement

No secrets, absolute paths, images or voice may appear in logs;
enrollment must be consent-gated; personal data must be erasable.

## 2. Changes

- **Sanitized audit log** — `security.audit()` writes one JSON line per
  event: UTC timestamp, event code (≤64 chars) and sanitized scalars
  only. `Path` values are reduced to the **file name** (an absolute
  user path can never be logged), strings are truncated to 120 chars.
  The log itself is ACL-hardened on every append.
- **Logging hygiene elsewhere** — logs reference file *names* and short
  reason codes only; no frame, snapshot, recording, embedding or audio
  data is ever written to a log. Model-download errors log the file
  name, not the full local path.
- **Consent gate** — the enrollment wizard opens on a GDPR-style
  consent screen ("Biometric data — your consent") with a required
  checkbox; navigation is blocked until it is checked (fail closed)
  and the grant is audited (`enrollment_consent_given`).
- **Erasure UI** — Face Manager offers **Erase All Data…** calling
  `security.erase_user_data()` (see `REPORT_02` §3 / `PRIVACY.md` §4);
  the result (including any failed deletion) is surfaced and audited.
- **Start/stop auditing** — the main window audits
  `monitor_start_requested` / `monitor_stop_requested`.
- **`PRIVACY.md`** — full data inventory, retention table, protection
  at rest, network activity and local data-subject rights.

## 3. Verification

`tests/test_security.py` → `AuditLogHygieneTests`,
`GuiSecuritySurfaceTests`:

- audit line parses as JSON with `ts` + `event`
- passing `Path.home()/SuperSecret/biometric.npy` logs only
  `biometric.npy` — neither the home directory nor the folder name
  appears in the file
- long values truncated to ≤120 chars
- source assertions: consent step + "I consent to capturing…" in the
  wizard; "Erase All Data" + `erase_user_data` in Face Manager;
  both audit calls in the main window

## 4. Result

**PASS** — logs carry event codes and file names only (no secrets, no
absolute paths, no media), enrollment is consent-gated, and one-shot
erasure of all personal data is available and audited.

---

## Addendum — UX / privacy defect fixes

- **0.1 Enable Now**: `permissions.enable_camera_access()` writes the
  Consent Store value, **re-reads it**, and only reports success when
  verified; otherwise it opens `ms-settings:privacy-webcam` with a clear
  message. The dashboard's *Fix Camera Access* button uses the same path
  via `camera_dialog`. Tests simulate disabled state → enable → camera-open
  success in the mock.
- **0.2 One face at a time**: the count stepper is removed; every wizard run
  enrolls exactly one face and appends it to the existing `owner.npz`
  (1–50 supported). Manage Faces add/remove still works.
- **0.4 Close-to-tray**: window close (X) hides to the tray and **keeps the
  monitor running**; only explicit Quit stops it. `setQuitOnLastWindowClosed
  (False)` prevents Qt from ending the process. Tested with mocks.
- **0.6 Auto-angle**: the wizard walks all pose/expression checkpoints
  automatically, synthesizing pose variance from a face-only crop so the
  user can sit still; thumbnails are crops, never full frames.
- Privacy notice/consent retained; two-party-consent jurisdictions are
  called out in `README.md`.

## Addendum — final user-reported defects

1. **Enable Now** no longer writes the privacy registry (Windows ignores
   such writes). It calls `os.startfile("ms-settings:privacy-webcam")`,
   returns a persistent "turn it on, then Retry" state
   (`awaiting`/`settings` action), and `wait_for_camera_access()` polls the
   state until the user flips the toggle. Mic uses
   `ms-settings:privacy-microphone`. Tests assert the exact URI, no registry
   writes, polling, and a successful mocked camera-open afterwards.
2. **No face-count stepper anywhere**: removed from wizard; a repo-wide
   scan finds only the unrelated timing spinboxes in Settings.
3. **Erase/Remove errors fixed**: `security.erase_user_data()` now closes
   its own `FileHandler`s before deleting (root cause of the reproduced
   `Erase incomplete: guard.log`), logs the real exception with traceback
   via `logging.exception`, audits the reason, and sanitises locked files
   in place. `FaceManager.remove_selected()` validates the selection and
   owner data, tolerates missing thumbnails, removes the last face safely,
   and shows friendly messages instead of crashing.
5. **Enrollment UI redesigned**: one `QScrollArea`, `QGroupBox`/`QGridLayout`
   sections, no absolute geometry or fixed preview size; an offscreen smoke
   test verifies all key widgets are visible, inside the window and
   non-overlapping.
