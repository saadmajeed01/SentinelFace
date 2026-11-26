# REPORT_04 — Service & Process Hardening (Least Privilege, Tamper Resistance)

**Scope:** `service.py`, `security.py`, `guard.py` · **Verdict:** PASS

## 1. Requirement

The LocalSystem service must run with least privilege, expose a
tamper-resistant `guard.pid`, require elevation to stop, and audit every
start/stop.

## 2. Changes

- **Locked-down service DACL** — `SERVICE_SDDL` grants full control to
  **SYSTEM (`SY`) and Administrators (`BA`) only**. Nothing is granted
  to Interactive Users, Authenticated Users, Builtin Users or World:
  a standard user cannot query, start, stop or reconfigure the service
  — disabling monitoring requires elevation. `lock_service_dacl()`
  applies it at install (`sc sdset`) and audits any failure
  (`service_dacl_failed`).
- **Elevation check** — `service.is_elevated()` (IsUserAnAdmin) is
  available for install-time gating.
- **Audit on lifecycle** — service start, stop and stop-failure events
  are appended to the ACL-protected audit log: monitoring cannot be
  switched off silently (tamper evidence).
- **Tamper-resistant `guard.pid`** — `security.write_pid()` stores the
  PID as a DPAPI-sealed JSON payload. A plain-text rewrite or a
  foreign-user write cannot produce a valid seal; `read_pid()` fails
  closed: unparseable/foreign content is **discarded (file deleted)**
  and `None` returned. `clear_pid()` never removes another instance's
  file. The monitor heartbeats via `security.write_state()` so staleness
  is observable.
- **Guard audits** — monitor start/stop requested from the GUI,
  consent given, model refusals, detector init failures and owner-load
  failures are all audited.

## 3. Verification

`tests/test_security.py` → `ServiceHardeningTests`,
`TamperResistantPidTests`:

- SDDL contains `;;;SY` and `;;;BA`, and does **not** contain
  `;;;IU`, `;;;AU`, `;;;BU`, `;;;WD`
- `is_elevated()` returns a bool
- PID roundtrip (write → read = same pid); PID file is sealed
- plaintext forgery → `read_pid() → None` **and** the file is deleted
- garbage bytes → `None`; missing file → `None`
- `clear_pid` with a foreign pid leaves the file; with our pid removes it
- state heartbeat roundtrip (`write_state`/`read_state`)

## 4. Result

**PASS** — the service is stoppable only by Administrators/SYSTEM, the
PID file cannot be forged without the account's DPAPI key, and all
lifecycle events are tamper-evidenced in the audit log.
