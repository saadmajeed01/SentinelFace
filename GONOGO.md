# SentinelFace v2.0 — GO / NO-GO (final)

**Decision:** ✅ **GO** (with the accepted, owned residual risks in
`RESIDUAL_RISKS.md`). All automated dry-run gates are green.

## Evidence trail

| # | Gate | Evidence | Status |
|---|---|---|---|
| 0.1 | "Enable Now" really enables desktop camera access | `gui/permissions.py` writes + re-reads Consent Store, opens Settings on failure; `EnableNowTests` (4) | PASS |
| 0.2 | One face per wizard run, accumulating 1–50 | `enroll.add_face()`, wizard count stepper removed; `SingleFaceEnrollmentTests` (5) | PASS |
| 0.3 | Service visible/controllable, settable startup type | `service.install_service()`, `SERVICE_START_TYPES`, Inno optional task; `ServiceRegistrationTests` (4), manual steps in README | PASS |
| 0.4 | Window close hides to tray, only Quit stops | `SentinelFaceApp.closeEvent`, `setQuitOnLastWindowClosed(False)`; `CloseToTrayTests` (3) | PASS |
| 0.5 | Installer prerequisite detection + hash-verified auto-download | `installer/prereqs.py`, `.iss InitializeSetup`; `InstallerPrerequisiteTests` (5) | PASS |
| 0.6 | Face-only crops + auto-angle enrollment; UX | `crop_face`, `synthesize_pose`, auto-advance; `FaceCropAndAutoAngleTests` (3) | PASS |
| 0.7 | CI build no longer fails on missing models; sounddevice fixed | conditional spec, `fetch_models.py`, `--collect-submodules`; dry-runs with and without models both exit 0 | PASS |
| 1 | Fail-closed on every error path | `REPORT_01`; 110 tests incl. mid-sample fault injection | PASS |
| 2 | Biometric PII encrypted at rest + ACLs | `REPORT_02`; disk-not-plaintext, tamper-refusal tests | PASS |
| 3 | Model SHA-256 pinning + supply chain | `REPORT_03`; 7 pinning tests, URL allowlist | PASS |
| 4 | Service least privilege / tamper resistance | `REPORT_04`; SDDL SY+BA only, sealed PID | PASS |
| 5 | Logging hygiene / consent / erasure | `REPORT_05`; audit sanitization tests | PASS |
| 6 | SAST (bandit + semgrep): 0 HIGH/CRITICAL, 0 MEDIUM | `REPORT_03` (35 LOW triaged, 0 semgrep findings) | PASS |
| 7 | SCA (pip-audit): 0 CVEs ≥ MEDIUM | 11 dependencies, 0 vulnerabilities | PASS |
| 8 | Secret scan code + git history | detect-secrets baseline + `scan_history.py`: 0 candidates | PASS |
| 9 | Performance budget (sample <1 s, no leak, 2:1 fps) | `PerformanceBudgetTests` (3) | PASS |
| 10 | Full suite green, offline/dry-run | **110/110 tests, exit 0** | PASS |
| 11 | Frozen exe launches; build reproducible | GUI + service PyInstaller exit 0; offscreen smoke test alive | PASS |
| 12 | Reports + privacy docs + residual risks | `REPORT_01..06`, `PRIVACY.md`, `RESIDUAL_RISKS.md` | PASS |

## Conditions / owned acceptances

1. `CODE_SIGNING` — the binary remains **unsigned**; obtaining an
   Authenticode certificate is out of scope for this environment. Remediation
   plan: sign with Azure Trusted Signing or a purchased EV cert and publish
   the SHA-256 in release notes (owner: release engineering, due: v2.1).
2. `PHYSICAL_CAMERA_QA` — no camera on the QA host; enrollment/recording on
   real hardware must be smoke-tested on one laptop before tagging release
   (owner: QA, due: release day).
3. `LIVENESS` — presented-face/spoof limits remain; document as a known
   limitation, not a blocker (owner: product, due: v2.1 roadmap).
4. `FIRST_RUN_DOWNLOAD` — if models are absent at runtime they are fetched
   only from the allowlisted HTTPS host and SHA-256 verified; offline users
   should install with bundled models (default installer path).

## Stop conditions (would flip to NO-GO)

- Any fail-closed regression (a frame classified known on an error path)
- Any HIGH/CRITICAL SAST finding, semgrep ERROR, or CVE ≥ MEDIUM
- Any unbaselined secret in code/history
- Build failure with or without `models/`; frozen exe crash on launch
- Evidence that `owner.npz` can be written unencrypted

## Final re-check after user-reported defects

All five reported issues were reproduced (where reproducible) or verified
against code, fixed, and covered by new tests:

| Report | Fix | Evidence |
|---|---|---|
| Enable Now does nothing | Settings URI via `os.startfile`, polling, retry state; no registry writes | `EnableNowSettingsTests` (4) |
| Face-count stepper | Removed in source; single-face append | `NoFaceCountStepperTests` (2), repo scan |
| Erase/Remove error | Log handlers closed, real traceback logged, validation + friendly UI | `EraseAndRemoveTests` (4), reproduced `guard.log` failure |
| Camera on / records owner | Explicit LED-off state, owner boxes never trigger | `DutyCycleAndOwnershipTests` (4) |
| Overlapping enrollment UI | Scroll area + group boxes, no absolute geometry | `EnrollmentLayoutTests` (2) |

- **126/126 tests**, bandit 0 HIGH/MEDIUM, semgrep 0, pip-audit 0 CVEs,
  detect-secrets + history 0 — all green.
- Installer rebuilt from fixed source, full install/launch/uninstall dry-run
  green; release asset SHA-256
  `48a6855d4d283d1742e0af5d4932f07e03955c86ab45242f523185069c427585`.
- **Verdict unchanged: GO.** Users must install the current release asset —
  older installs still show the old UI/bugs.
