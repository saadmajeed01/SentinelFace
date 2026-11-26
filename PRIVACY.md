# SentinelFace — Privacy & Data Retention

**Effective:** v2.0 · **Owner:** SentinelFace maintainer · **Scope:** all
personal data collected by SentinelFace on the local Windows machine.

SentinelFace is a *local-only* security monitor. It has no cloud backend,
no telemetry, and no network transmission of personal data. Everything
below stays on the device.

---

## 1. What is collected

| Data | What it is | Where it lives | Encrypted? |
|---|---|---|---|
| **Face embeddings** | Numeric vectors derived from your face photos (128-float per sample) | `%LOCALAPPDATA%\SentinelFace\owner.npz` | **Yes — DPAPI (Windows data protection), sealed per-user** |
| **Face labels** | Display names you type during enrollment | same `owner.npz` | Yes (inside the sealed payload) |
| **Intruder snapshots** | JPEG frames when an unknown person is detected | `%LOCALAPPDATA%\SentinelFace\snapshots\` | File ACL only (images are not encryptable at rest by design — see §5) |
| **Recordings** | MP4 (video + microphone audio) of detection events | `%LOCALAPPDATA%\SentinelFace\Recordings\` | File ACL only |
| **Audit log** | Short event codes (`monitor_start_requested`, `erase_user_data`, …) — **no paths, no secrets, no images, no audio** | `%LOCALAPPDATA%\SentinelFace\audit.log` | File ACL only |

**Never collected:** keystrokes, screen contents (beyond optional
recording the user explicitly starts), contacts, location, identifiers
sent off-device.

## 2. Legal basis / consent

- Enrollment shows a **consent gate** before any capture starts
  ("I consent to capturing and storing face embeddings on this device").
  No frames are captured until the box is checked; consent is audited
  (`enrollment_consent_given`).
- Consent can be withdrawn at any time with **Manage Faces → Erase All
  Data…**, which deletes embeddings, labels, snapshots, recordings and
  the audit trail in one action (§4).

## 3. Retention

| Data | Default retention | How it ends |
|---|---|---|
| Face embeddings / labels | Until the user erases them | Erase All Data, or uninstall (installer removes data only if the user opts in) |
| Recordings & snapshots | Until the user deletes them | Manual delete, Erase All Data, or uninstall with data removal |
| Audit log | Rotated/appended locally; erased by Erase All Data | Erase All Data |
| guard.pid / state.json | Ephemeral (runtime only) | Overwritten each run |

There is **no automatic upload and no off-device copy** — retention is
entirely under the local user's control.

## 4. Data-subject deletion (one-shot erase)

`security.erase_user_data()` removes, in a single audited operation:

- `owner.npz` (embeddings + labels) and any legacy plaintext copy in
  `%USERPROFILE%\SecurityCam\`
- all of `Recordings\`, `snapshots\`, `faces\`
- `guard.log`, `sentinel.log`, `state.json`, `guard.pid`, `sentinel.pid`

Anything that *cannot* be deleted is reported in the result (`failed`
list) rather than silently kept. The models (`*.onnx`, non-personal) are
retained by default. An `erase_user_data` audit event is appended.

## 5. Protection at rest

- **Biometric PII (owner.npz)** is sealed with **Windows DPAPI** —
  ciphertext is unreadable without the same Windows account. A
  plaintext write is impossible: sealing errors abort the save
  (fail closed). Legacy plaintext files are re-sealed on first load.
- **Directories** (`Recordings\`, `snapshots\`, `faces\`) and data files
  get NTFS ACLs restricted to **the current user + SYSTEM** (inheritance
  off), so other local accounts cannot read them.
- On Microsoft Store (MSIX) Python, `%LOCALAPPDATA%` writes are
  virtualized into a per-user package overlay; ACL tooling cannot see
  those paths, so ACL hardening is skipped there (detected, not
  silently failed) — encryption remains the primary protection.

## 6. Logging hygiene

- Audit entries are short JSON lines: UTC timestamp, event code,
  sanitized scalars only. `Path` values are reduced to the file
  **name** (never an absolute user path); strings are truncated to
  120 chars.
- No image, audio, frame or embedding data is ever written to a log.
- The monitor log records state transitions and error reasons, not
  content.

## 7. Network activity

The only network use is **downloading the two OpenCV face models** on
first run, and each download is verified against a **pinned SHA-256**
before it can be loaded; mismatched files are refused and discarded.
No personal data ever leaves the machine.

## 8. Your rights (local exercise)

1. **Access** — `owner.npz` is readable only by your Windows account
   (DPAPI). Use Manage Faces to view enrolled labels.
2. **Rectification** — re-run enrollment to add/correct samples; adjust
   the threshold in Settings.

### Final-iteration note

- Enrollment thumbnails in `faces\` are now **cropped face regions only**,
  never full camera frames with background; each wizard run adds exactly
  one face and all embeddings remain DPAPI-sealed in `owner.npz`.
- `settings.json` holds no personal identifiers and is validated/clamped on
  load and save; it is ACL-hardened like the other local data files.
3. **Erasure** — Manage Faces → *Erase All Data…* (§4).
4. **Objection/withdrawal** — uncheck autostart, stop the monitor, or
   erase data; no further processing occurs.
