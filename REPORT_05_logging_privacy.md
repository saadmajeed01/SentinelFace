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
