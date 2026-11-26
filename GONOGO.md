# SentinelFace v2.0 — GO / NO-GO

**Decision date:** pre-launch QA · **Decision:** ✅ **GO** (with the
residual risks listed in `RESIDUAL_RISKS.md`, all rated low)

## Gate criteria & evidence

| # | Gate | Evidence | Status |
|---|---|---|---|
| 1 | Fail-closed error handling — no error path treats a frame as enrolled/known | `REPORT_01`; `tests/test_security.py::FailClosedAnalysisTests`, `CameraFailClosedTests` | ✅ PASS |
| 2 | Biometric PII encrypted at rest (DPAPI) + ACL-hardened data dirs | `REPORT_02`; `OwnerEncryptionAtRestTests`, `AclHardeningTests` | ✅ PASS |
| 3 | Model SHA-256 pinning; tampered models refused | `REPORT_03`; `ModelPinningTests` (7 cases) | ✅ PASS |
| 4 | Service least-privilege DACL (SY+BA only), elevation required to stop, lifecycle audited | `REPORT_04`; `ServiceHardeningTests` | ✅ PASS |
| 5 | Tamper-resistant `guard.pid` (DPAPI-sealed, forgery discarded) | `REPORT_04`; `TamperResistantPidTests` | ✅ PASS |
| 6 | Logging hygiene — no secrets/paths/images/voice in logs | `REPORT_05`; `AuditLogHygieneTests` | ✅ PASS |
| 7 | Consent-gated enrollment + one-shot data erasure + privacy doc | `REPORT_05`, `PRIVACY.md`; `GuiSecuritySurfaceTests`, erase test | ✅ PASS |
| 8 | SAST: 0 HIGH/CRITICAL | bandit 1.9.4 → 0 HIGH, 1 MEDIUM (triaged), 26 LOW (triaged) — `REPORT_03` | ✅ PASS |
| 9 | SCA: no known vulnerable dependencies | pip-audit 2.10.1 → 8 deps, 0 vulns | ✅ PASS |
| 10 | Secret scan: no committed secrets | detect-secrets → 0 real (2 FP = pinned hashes, baselined) | ✅ PASS |
| 11 | Test suite green | 70/70 passing, exit 0 (`REPORT_06`) | ✅ PASS |
| 12 | CI enforces tests + all three scanners + build | `.github/workflows/ci.yml` (windows-latest) | ✅ PASS |
| 13 | Dry-run only — no real hardware, no Program Files, temp paths only | Test sandboxing in `REPORT_06` §2 | ✅ PASS |

## Conditions of GO

1. **Merge only with green CI** on the release commit (tests + bandit +
   pip-audit + detect-secrets + build).
2. Residual risks in `RESIDUAL_RISKS.md` are accepted by the owner;
   the top two (unsigned installer, first-run model download) are
   tracked as pre-2.1 items.
3. Release artifacts must be built by CI (or an identical pinned
   pipeline), not by an ad-hoc local machine.

## What would flip this to NO-GO

- Any fail-closed test regression (owner box classified on error path)
- Any HIGH/CRITICAL bandit finding or any pip-audit vulnerability
- A committed secret outside the baselined false positives
- Evidence that `owner.npz` can be written unencrypted
- Service DACL granting access beyond SY/BA
