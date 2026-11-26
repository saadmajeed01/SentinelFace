> Historical v2.0 report. Current behavior, validation and release gates are
> documented in [AUDIT.md](AUDIT.md), [README.md](README.md) and [GONOGO.md](GONOGO.md).

# REPORT_06 — Test Coverage, Scanners & CI Pipeline

**Scope:** `tests/`, `.github/workflows/ci.yml` · **Verdict:** PASS

## 1. Requirement

Security behavior must be regression-tested; SAST/SCA/secret scans and
tests must run in CI on every push/PR; everything must run offline
against temp paths with mocked hardware.

## 2. Test suite (70 tests, all passing)

| Suite | File | Tests | Covers |
|---|---|---|---|
| Existing functional | `tests/test_sentinelface.py` | 29 | config, owner roundtrip/threshold/merge, monitor thread, settings, GUI import/behavior, themes, model find/download, service class, autostart/permissions |
| **New security** | `tests/test_security.py` | 41 | see below |

New suite breakdown:

- **`FailClosedAnalysisTests` (8)** — crashing detector/recognizer
  never yields owner boxes; garbage frames never raise; `owner_score`
  = -1.0 without recognizer; corrupt owner payload → fail closed;
  `detection_ready()` is a bool.
- **`OwnerEncryptionAtRestTests` (6)** — sealed-not-plaintext on disk,
  roundtrip, ciphertext-tamper refusal, legacy migration to sealed,
  one-shot erase (owner/snapshots/recordings gone, models kept).
- **`ModelPinningTests` (7)** — missing/unpinned/wrong-size/wrong-hash
  all refused; correct bytes pass; pins are 64-hex; `guard._verified_find`
  refuses a tampered model file.
- **`TamperResistantPidTests` (6)** — sealed PID roundtrip, plaintext
  forgery detected **and discarded**, garbage → None, missing → None,
  `clear_pid` ownership check.
- **`AuditLogHygieneTests` (4)** — JSON-line format, basename-only
  paths (no home dir in log), 120-char truncation, state heartbeat.
- **`AclHardeningTests` (3)** — user+SYSTEM only, no Users/Everyone,
  idempotency, missing path → False (MSIX-virtualized paths skip with
  a reason).
- **`CameraFailClosedTests` (4)** — no camera / no frames →
  `RuntimeError`; `verify_face.py` exits non-zero for missing args and
  bad images (subprocess).
- **`ServiceHardeningTests` (2)** — SDDL is SY+BA only, never
  IU/AU/BU/WD; `is_elevated()` bool (skips cleanly if pywin32 absent).
- **`GuiSecuritySurfaceTests` (3)** — consent step, Erase All Data,
  start/stop audit calls present in source.

### Execution

```
QT_QPA_PLATFORM=offscreen python -m unittest discover -s tests -v
→ Ran 70 tests in ~11 s — OK (exit 0)
```

**Dry-run discipline:** tests write only to `tempfile.mkdtemp()`
sandboxes (patched `guard.*`/`security.*` paths); no camera, microphone
or ffmpeg is opened; no `%LOCALAPPDATA%` app state or Program Files is
modified. Expected ERROR/WARNING log lines during the run are the
fail-closed branches being exercised.

## 3. CI (`.github/workflows/ci.yml`, `windows-latest`)

Job **test-and-scan**:
1. `pip install -r requirements.txt` + bandit/pip-audit/detect-secrets/pyinstaller
2. `python -m unittest discover -s tests -v` (fail → red)
3. bandit → JSON report; **fails the build on any HIGH/CRITICAL**
4. pip-audit against `requirements.txt` (any vuln → red)
5. detect-secrets against `.secrets.baseline` (new secret → red)
6. uploads `bandit_report.json` + `pip_audit_report.json` as artifacts

Job **build** (after tests pass): PyInstaller `SentinelFace.spec` →
uploads `dist/` artifact.

## 4. Result

**PASS** — 70/70 tests green locally; CI enforces the same tests plus
zero-HIGH/CRITICAL SAST, clean SCA and clean secret scan on every
push/PR.

---

## Addendum — final dry-run iteration

- **110/110 tests** green (`tests/test_sentinelface.py`,
  `tests/test_security.py`, `tests/test_launch_qa.py`), all offline with
  mocked camera/audio/service and temp paths.
- **Phase 0 defects 0.1–0.7** each have failing-test-first regression
  coverage in `tests/test_launch_qa.py`.
- **Build resilience (0.7)**: `SentinelFace.spec` bundles `models/` only
  when present; `installer/fetch_models.py` fetches + SHA-256 verifies the
  official models in CI/build.ps1. Dry-runs:
  - build **with** models: PyInstaller GUI + service exit **0**, bundled 2
    pinned ONNX files, no missing-models error;
  - build **without** `models/`: exit **0** (resilient);
  - no sounddevice "module, not a package" warning (submodules + PortAudio
    DLLs collected explicitly);
  - frozen `SentinelFace.exe` launched offscreen and stayed alive.
- CI (`windows-latest`) runs tests, bandit, semgrep, pip-audit, detect-secrets
  + git-history scan, then pinned model fetch, GUI + service builds.
- Scanner results and gates: see `REPORT_03`.

## Addendum — final dry-run and release rebuild

- **126/126 tests** pass (110 earlier + 16 new `tests/test_reported_defects.py`),
  all mocked/offline.
- Reproduced `Erase incomplete: guard.log` with a live root `FileHandler`;
  after the fix the same scenario erases cleanly (`failed == []`).
- Rebuilt and dry-ran the **published installer** from the fixed source:
  silent install exit 0, all files/models/shortcuts/registry present, frozen
  app launched offscreen and stayed alive, silent uninstall exit 0 with
  **no** remaining files, registry keys or shortcuts.
- Discovered and fixed an unattended-install hang: the Inno `InitializeSetup`
  prerequisite MsgBox now uses `WizardSilent` (no custom dialogs in silent
  mode); camera privacy is a warning, not a blocker.
- New release asset SHA-256:
  `48a6855d4d283d1742e0af5d4932f07e03955c86ab45242f523185069c427585`
  (release notes updated). Screenshots from older builds do not reflect
  these fixes — reinstall from the current release.
