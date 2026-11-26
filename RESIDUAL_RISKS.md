# SentinelFace v2.0 — Residual Risks (accepted)

These are the risks that remain after the pre-launch QA program. None
is a launch blocker; each has a mitigation and an owner action.

| # | Risk | Severity | Likelihood | Mitigation in place | Residual / follow-up |
|---|---|---|---|---|---|
| R1 | **Installer is unsigned** (no code-signing cert) → SmartScreen warning, and no cryptographic binding of the binary to this repo | Medium | High (every install) | Release asset served only from the GitHub Releases page; README documents the exact `/releases/download/…` URL and warns about 404 `/blob/…` links | **Pre-2.1:** obtain an Authenticode cert (or sign with Azure Trusted Signing) and publish SHA-256 of `SentinelFace_Setup.exe` in the release notes |
| R2 | **First-run model download (HTTPS) before pin verification** — an attacker who can MITM the first fetch can only cause a *failed* download (bytes are checked against the pinned SHA-256 and discarded), never code execution | Low | Low | Compile-time URLs; size + SHA-256 verified before load; tampered file deleted and re-fetched; body-only fallback if unavailable | Optional: ship models inside the installer (already ~292 MB) to eliminate first-run fetch entirely |
| R3 | **Local attacker with same Windows account** can read recordings/snapshots (ACL-protected but not encrypted) and could stop the GUI monitor | Medium | Low (requires existing access to the account) | DPAPI protects the *biometric* PII; media files are ACL'd to owner+SYSTEM; service stop requires Administrators; audit log records start/stop | Pre-2.1 option: encrypt `Recordings\`/`snapshots\` with DPAPI-wrapped keys (performance cost on video writes) |
| R4 | **MSIX (Store Python) virtualization** prevents ACL verification on `%LOCALAPPDATA%` in this dev environment | Low | Certain in dev only | Detected and skipped explicitly (`_system_sees`); encryption remains primary protection; ACL tests self-skip with a reason | Re-run `AclHardeningTests` on a non-Store Python (CI `windows-latest` uses python.org build → ACL assertions execute for real) |
| R5 | **Biometric data breach = irrevocable** (faces cannot be reissued) | Medium | Low | DPAPI per-user seal; no pickle; no network egress; one-shot erase; consent gate | Documented in `PRIVACY.md`; user education in README |
| R6 | **Audit log is local and append-only but not hash-chained** — a same-account attacker could truncate it | Low | Low | ACL-hardened file; tamper-evident events for lifecycle/model/erase actions | Pre-2.1: hash-chain audit lines (prev-hash field) for stronger tamper evidence |
| R7 | **Dependency supply chain** — pins exist for opencv/numpy but not a full lockfile/hashes | Low | Low | `requirements.txt` upper-bound pins; pip-audit clean in CI on every push | Adopt `pip-compile --generate-hashes` or `uv.lock` before 2.1 |
| R8 | **Bandit LOW findings** (subprocess, try/except/pass) — 26 accepted | Low | Low | Each triaged in `REPORT_03`: fixed argv lists, no `shell=True`, silent paths fail *closed* | Re-triage on each bandit upgrade |
| R9 | **No runtime EDR/antivirus validation** on the packaged exe (heuristics may flag PyInstaller binaries) | Low | Medium | N/A in this environment | Submit to VirusTotal / Microsoft prior to release; consider a PyInstaller build with a signed bootloader |
| R10 | **Camera absence in QA env** — real-device enrollment/recording paths validated only via mocks | Low | N/A | Mocked/dry-run coverage of error paths (70 tests); no hardware touched by design | Run the manual test plan in `README` on one physical laptop before tagging the release |

**Accepted-by:** pre-launch QA review · **Review date:** re-evaluate at
v2.1 (R1, R2, R6, R7 are the scheduled follow-ups).

## Addendum (final iteration)

| # | Risk | Severity | Owner / due | Mitigation / next step |
|---|---|---|---|---|
| R11 | **Code signing** — release binary is unsigned (SmartScreen warning); no certificate available in this environment | Medium | Release engineering / v2.1 | Sign with Authenticode (Azure Trusted Signing or EV cert), publish SHA-256 in release notes; signed-release checklist documented in `REPORT_03` |
| R12 | **No physical camera in QA host** — enrollment/recording verified with mocks only | Low | QA / release day | Run README manual test plan on one Windows laptop with a real webcam/mic; no code blocker |
| R13 | **Face liveness / photo spoof** — SFace embeddings cannot distinguish a printed photo from a live face | Medium | Product / v2.1 roadmap | Document limitation; consider depth/PAD checks in a future release |
| R14 | **Installer auto-download of VC++ runtime** only activates when release engineering supplies a verified `SF_VC_REDIST_SHA256`; otherwise installation is blocked with the official link (fail closed, never executes unverified binaries) | Low | Release engineering / v2.1 | Configure and verify the hash in CI before enabling auto-download |
| R15 | **MSIX-virtualized `%LOCALAPPDATA%`** hides ACL verification from `icacls` in the Store Python dev environment | Low | QA / ongoing | CI uses python.org build on windows-latest where ACL assertions execute; encryption remains primary protection |
| R16 | **Two-party-consent jurisdictions** — recording other people may require their consent | Medium (legal) | Product / documentation | Prominent privacy notice in README and consent gate at enrollment; users must know local law |
| R17 | **Stale installed builds** — screenshots from older installers show UI/bugs already fixed in source (face-count stepper, registry-write Enable Now, erase failure) | Medium | QA / release | Reinstall from the current release asset (SHA-256 `48a6855d4d283d1742e0af5d4932f07e03955c86ab45242f523185069c427585`); CI builds are the only supported source of release binaries |
