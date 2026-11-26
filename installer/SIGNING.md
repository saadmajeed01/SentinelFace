# Authenticode signing for SentinelFace releases

Release builds are produced on `windows-latest` by `.github/workflows/ci.yml`.
Signing is **fully gated**: if no signing secret is configured, CI emits a
notice, builds unsigned artifacts and stays green. No certificate, thumbprint,
password or base64 blob is stored in this repository.

## What is signed

With signing enabled, the `build` job:

1. builds the PyInstaller GUI exe and the Windows service exe;
2. signs each exe with `signtool.exe sign /fd SHA256 /tr <RFC3161 URL> /td SHA256 /sha1 <thumbprint> ...`
   and checks each one with `signtool verify /pa`;
3. compiles the Inno Setup installer with an `SF_SIGN=1` build, passing the
   same sign command to Inno Setup via `/Ssf=...`. This signs Setup, its
   temporary self-copies and the uninstaller in one compile pass (see the
   env-gated `SignTool=sf` line in `SentinelFace.iss`);
4. verifies the installer with `signtool verify /pa`;
5. publishes `SentinelFace_Setup.exe` plus `SHA256SUMS.txt` (SHA-256 hashes of
   the installer and the shipped executables).

Only when that signed artifact was published does the `verify-clean-machine`
job run on a fresh Windows runner: it re-checks the hash and signature of the
downloaded installer, installs it with `/VERYSILENT /NORESTART /NOCANCEL /SP-
/SUPPRESSMSGBOXES /TASKS=`, launches the installed `SentinelFace.exe --monitor`
and fails if the process exits early.

## One-time repository setup

Add these as **GitHub Actions secrets** (Settings → Secrets and variables →
Actions). Use real values only; never commit them to the repo.

| Secret | Purpose |
| --- | --- |
| `SIGNING_CERT_B64` | Code-signing PFX, base64-encoded (single line) |
| `SIGNING_CERT_PASSWORD` | PFX password — a temporary, per-run secret; it exists only in the runner's environment and is never written to a file |
| `SIGNING_THUMBPRINT` | Optional SHA-1 thumbprint pin / cert already in the store |

Optional repository variable:

| Variable | Purpose |
| --- | --- |
| `SIGNING_TIMESTAMP_URL` | RFC 3161 timestamp server. Defaults to `http://timestamp.digicert.com` (any RFC 3161 URL accepted by `signtool /tr`, e.g. your CA's, works). |

Create the base64 value locally (PowerShell):

```powershell
$pfx = 'C:\path\to\your\real-code-signing.pfx'
[Convert]::ToBase64String([IO.File]::ReadAllBytes($pfx))
```

Paste the output into `SIGNING_CERT_B64`. The workflow decodes it into
`$RUNNER_TEMP`, imports it into `Cert:\CurrentUser\My` with the password from
`SIGNING_CERT_PASSWORD`, and deletes the temporary PFX immediately after the
import. If `SIGNING_THUMBPRINT` is also set, it must match the imported
certificate or the build fails (a deliberate mismatch guard, not a fallback).

### Certificate from OIDC / a signing service instead of a PFX

If a signing service or an OIDC-issued, short-lived certificate already places
the certificate in the runner's `CurrentUser\My` store, set only
`SIGNING_THUMBPRINT` (and optionally `SIGNING_TIMESTAMP_URL`). The PFX import
step is skipped and the workflow signs with `/sha1 <that thumbprint>`. This is
the same `/sha1` command form used for hardware-token-backed certificates.

Do **not** paste a sandbox/self-signed certificate into these secrets if you
want Windows to trust the result: the signer must chain to a trusted CA and the
signature must carry an RFC 3161 timestamp so it survives certificate expiry.

## Why the timestamp matters

`/fd SHA256` hashes the file, `/td SHA256 /tr <url>` timestamps with RFC 3161.
Without a timestamp, a signature dies with the certificate and Windows treats
the installer as unsigned. The workflow fails if `signtool verify /pa` fails,
so an unstamped or broken signature cannot be published silently.

## Reproducible release dependencies

The release build installs `requirements-lock.txt` with
`pip install --require-hashes`, which pins the runtime packages, PyInstaller
and its build-time dependencies to PyPI SHA-256 hashes. Regenerate (never
hand-edit or invent hashes) as documented at the top of that file.

## Verifying a downloaded release locally

```powershell
signtool verify /pa SentinelFace_Setup.exe
Get-FileHash -Algorithm SHA256 SentinelFace_Setup.exe
# compare with the line in SHA256SUMS.txt
```
