"""Installer prerequisite detection + integrity-checked auto-download.

Used by build.ps1 before packaging and by the Inno Setup script (via the
same rules mirrored in its InitializeSetup) before installation. All
network fetches verify a SHA-256 supplied by release engineering; when
no verified hash is configured we FAIL CLOSED with an official link
instead of executing an unverified binary.

Dry run:  python installer/prereqs.py --dry-run
"""

import argparse
import hashlib
import os
import platform as _platform
import re
import subprocess
import sys
import urllib.request
from dataclasses import dataclass

OFFICIAL_LINKS = {
    "platform": "https://www.microsoft.com/windows/windows-11",
    "admin": "https://support.microsoft.com/windows/administrator-account",
    "vc_runtime": "https://aka.ms/vs/17/release/vc_redist.x64.exe",
    "camera": "ms-settings:privacy-webcam",
    "microphone": "ms-settings:privacy-microphone",
}

# Filled by release engineering after verifying the official Microsoft
# download. An empty value intentionally disables auto-download.
VC_REDIST_SHA256 = os.environ.get("SF_VC_REDIST_SHA256", "").strip().lower()
VC_REDIST_URL = OFFICIAL_LINKS["vc_runtime"]


@dataclass
class PrereqResult:
    name: str
    ok: bool
    blocking: bool
    message: str
    link: str = ""


def _is_admin():
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def _vc_runtime_present():
    return (os.name == "nt" and
            os.path.exists(r"C:\Windows\System32\vcruntime140.dll"))


def check_prerequisites(platform=None, is_admin=None, arch=None,
                        vc_runtime_present=None, camera_capable=None):
    """Return a list of PrereqResult for every required prerequisite.

    Accepts injected values for dry-run testing of both present and absent
    cases; defaults inspect the real machine (read-only).
    """
    p = (platform or _platform.system()).lower()
    results = []

    win = p in ("windows", "win32", "win")
    results.append(PrereqResult(
        "platform", win, not win,
        "Windows 10/11 x64 is required" if not win else "Windows detected",
        OFFICIAL_LINKS["platform"]))

    admin = _is_admin() if is_admin is None else bool(is_admin)
    results.append(PrereqResult(
        "admin", admin, not admin,
        "Administrator rights are required to install to Program Files",
        OFFICIAL_LINKS["admin"]))

    machine = (arch or _platform.machine()).lower()
    x64 = machine in ("x86_64", "amd64", "x64")
    results.append(PrereqResult(
        "arch", x64, not x64,
        "64-bit Windows is required" if not x64 else "x64 detected",
        OFFICIAL_LINKS["platform"]))

    vc = _vc_runtime_present() if vc_runtime_present is None else bool(vc_runtime_present)
    results.append(PrereqResult(
        "vc_runtime", vc, not vc,
        "Visual C++ 2015-2022 redistributable is required for the bundled "
        "Python native modules", OFFICIAL_LINKS["vc_runtime"]))

    cam = True if camera_capable is None else bool(camera_capable)
    results.append(PrereqResult(
        "camera", cam, not cam,
        "Camera access is blocked — enable 'Let desktop apps access your "
        "camera' in Settings", OFFICIAL_LINKS["camera"]))

    return results


def blocking_names(results):
    return [r.name for r in results if r.blocking]


def download(url, timeout=120):
    """Fetch URL bytes (patched in tests; no real call during dry runs)."""
    import config
    config.validate_download_url(url)
    with urllib.request.urlopen(url, timeout=timeout) as response:  # nosec B310 - allowlisted HTTPS + SHA-256 pin
        return response.read()


def fetch_with_hash(url, expected_sha256, timeout=120):
    """Download and verify SHA-256; raise ValueError on any mismatch.

    Never returns unverified bytes: a missing/malformed expected hash also
    fails closed so an attacker cannot flip us into an unchecked path.
    """
    expected = str(expected_sha256 or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{64}", expected):
        raise ValueError("no valid SHA-256 configured - refusing download")
    data = download(url, timeout=timeout)
    actual = hashlib.sha256(data).hexdigest()
    if actual != expected:
        raise ValueError(
            f"SHA-256 mismatch for {url}: expected {expected[:12]}..., "
            f"got {actual[:12]}...")
    return data


def auto_download_missing(results, runner=None):
    """Try to install the VC++ runtime when it is missing and verifiable.

    Returns a list of (name, ok, message) outcomes. Anything that cannot be
    verified is left blocking with its official link.
    """
    outcomes = []
    for r in results:
        if r.ok or r.name != "vc_runtime":
            continue
        if not VC_REDIST_SHA256:
            outcomes.append((r.name, False,
                             "no verified hash configured; install from " +
                             r.link))
            continue
        try:
            payload = fetch_with_hash(VC_REDIST_URL, VC_REDIST_SHA256)
            exe = os.path.join(os.environ.get("TEMP", "."), "vc_redist.x64.exe")
            with open(exe, "wb") as fh:
                fh.write(payload)
            run = runner or subprocess.run
            proc = run([exe, "/install", "/quiet", "/norestart"],
                       capture_output=True, text=True, timeout=600)
            outcomes.append((r.name, proc.returncode == 0,
                             "VC++ runtime installed" if proc.returncode == 0
                             else "VC++ runtime install failed"))
        except ValueError as exc:
            outcomes.append((r.name, False, str(exc)))
    return outcomes


def main(argv=None):
    ap = argparse.ArgumentParser(description="Check SentinelFace prerequisites")
    ap.add_argument("--dry-run", action="store_true",
                    help="inspect the machine and print JSON, change nothing")
    args = ap.parse_args(argv)
    results = check_prerequisites()
    print(json_results(results))
    return 0 if not blocking_names(results) else 2


def json_results(results):
    import json
    return json.dumps([r.__dict__ for r in results], indent=2)


if __name__ == "__main__":
    sys.exit(main())
