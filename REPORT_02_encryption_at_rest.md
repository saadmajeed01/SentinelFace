> Historical v2.0 report. Current behavior, validation and release gates are
> documented in [AUDIT.md](AUDIT.md), [README.md](README.md) and [GONOGO.md](GONOGO.md).

# REPORT_02 — Biometric PII Encryption at Rest & ACL Hardening

**Scope:** `security.py`, `enroll.py`, `guard.py`, `config.py` · **Verdict:** PASS

## 1. Requirement

Face embeddings and labels (owner.npz) must be encrypted at rest; data
directories (Recordings/snapshots/faces) must be restricted to the
owner account; no plaintext biometric write may ever occur.

## 2. Changes

- **DPAPI sealing (`security.py`)** — `seal()/unseal()` wrap
  `CryptProtectData`/`CryptUnprotectData` (per-user, machine-local,
  `CRYPTPROTECT_UI_FORBIDDEN` so services/CI never show a UI prompt).
  Payloads carry an `SFDPOW1` magic header for format detection.
  Failures raise `CryptoError` — there is **no plaintext fallback**.
- **Atomic hardened writes** — `write_payload()` seals → writes temp →
  `os.replace` → ACL-harden. Used for `owner.npz` and `guard.pid`.
- **Legacy migration** — pre-encryption plaintext `owner.npz` is
  re-sealed on first successful load (`migrate_legacy`).
- **No pickle** — names are stored as a unicode numpy array; loading
  uses `allow_pickle=False`, removing the code-execution surface of
  legacy object arrays (legacy labels are dropped, not unpickled).
- **ACL hardening (`security.harden`)** — `icacls /inheritance:r
  /grant:r <user> /grant:r SYSTEM` on data dirs and files. MSIX
  virtualization is detected (`_system_sees`) and skipped loudly
  instead of warning forever; encryption remains primary protection.
- **Fail-closed write** — `enroll._write_owner()` aborts the save if
  sealing fails; a crash can never leave unencrypted embeddings behind.

## 3. Verification

`tests/test_security.py` → `OwnerEncryptionAtRestTests`,
`AclHardeningTests`:

- written `owner.npz` starts with the seal magic, is not a zip, and
  does **not** contain the enrolled name in raw bytes
- roundtrip load returns the original names/embeddings
- flipping one ciphertext byte → `load_owner() → None` (refused)
- legacy plaintext npz → re-sealed on load, name absent afterwards
- erase removes owner file, snapshots, recordings; models survive
- ACL output excludes `BUILTIN\Users` and `Everyone`, grants only the
  current user + `SYSTEM` (skipped with a clear reason under MSIX
  virtualization)

## 4. Result

**PASS** — biometric PII is DPAPI-sealed at rest, directory ACLs are
locked to owner+SYSTEM (where the filesystem permits), and every
tamper/failure path fails closed.

---

## Addendum — final QA iteration

- `enroll.add_face()` is now the **only** enrollment write path: it appends
  one face to the sealed `owner.npz` (DPAPI), preserving existing embeddings
  and unicode names, and audits `face_added`.
- **Face-only crops**: enrollment saves cropped face regions (padded YuNet
  box) into `faces\`, never the full background frame
  (`gui.enrollment_wizard.crop_face`, tested).
- `settings.json` is validated/clamped on load and save (threshold
  0.25–0.42, cycle 1–60 s, stale 3–120 s, theme allowlist) and ACL-hardened.
- Disk-not-plaintext and tamper-refusal tests remain green (110/110).
