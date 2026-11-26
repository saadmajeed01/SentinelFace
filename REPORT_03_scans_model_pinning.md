# REPORT_03 — Model Integrity Pinning & Static/Dependency/Secret Scans

**Scope:** `config.py`, `guard.py`, `security.py` + scanner pipeline · **Verdict:** PASS

## 1. Requirement

The two ONNX models must be pinned by SHA-256; mismatched or tampered
models must be refused. The codebase must pass SAST, SCA and secret
scanning with zero HIGH/CRITICAL findings.

## 2. Model pinning

Pinned in `config.MODEL_SHA256` / `config.MODEL_SIZES`:

| Model | Size | SHA-256 |
|---|---|---|
| `face_detection_yunet_2023mar.onnx` | 232,589 B | `8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4` |
| `face_recognition_sface_2021dec.onnx` | 38,696,353 B | `0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79` |

- `security.verify_model()` checks **size first, then SHA-256**;
  unpinned (unknown) names are *never* verifiable — a file dropped next
  to the real models cannot be loaded.
- `guard._verified_find()` refuses non-matching files, logs the reason
  and audits `model_refused`.
- `guard.ensure_models()` discards tampered downloads and re-fetches;
  a bad re-download is refused again rather than loaded.
- Fail mode on missing models: **body detection only** — never
  "trust whatever is on disk".

## 3. Scans (run locally, mirrored in CI)

| Scanner | Command | Result |
|---|---|---|
| **SAST** — bandit 1.9.4 | `bandit -r . -x ./tests,./models` | **0 HIGH / 0 CRITICAL**, 1 MEDIUM, 26 LOW (report: `bandit_report.json`) |
| **SCA** — pip-audit 2.10.1 | `pip_audit -r requirements.txt` | **8 dependencies, 0 known vulnerabilities** (report: `pip_audit_report.json`) |
| **Secrets** — detect-secrets | `detect_secrets scan --all-files --baseline .secrets.baseline` | **0 real secrets** (baseline holds 2 false positives = the pinned model hashes themselves, marked `is_secret: false`) |

### MEDIUM triage (1 finding — accepted)

- `guard.py:97` *B404 import of urllib / url open* — model download on
  first run. **Accepted:** URLs are compile-time constants from
  `config.MODEL_URLS` (GitHub raw content, HTTPS), never user input,
  and every downloaded byte is verified against the pinned SHA-256
  before it can be loaded; a tampered download is discarded. Residual
  risk noted in `RESIDUAL_RISKS.md` (first-run MITM before pin check
  can only cause a failed download, not code execution).

### LOW triage (26 findings — accepted)

- `subprocess` usage (`icacls`, `whoami`, `sc`, `cmd`): argument lists,
  no `shell=True`, fixed executables, no user-controlled input.
- `try/except/pass`: deliberate — these paths must degrade silently to
  a *more* restrictive state (fail closed), not crash.
- `Popen` without shell in GUI (`permissions.py`, `main_window.py`):
  fixed system URIs/executables (`ms-settings:*`).

No `nosec` suppressions were used; every finding is triaged rather
than hidden.

## 4. Result

**PASS** — models are integrity-pinned and tamper-refusing; SAST/SCA/
secret scans report **zero HIGH/CRITICAL** findings, with the single
MEDIUM and all LOWs documented above.
