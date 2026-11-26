"""Fetch the official ONNX models for reproducible, pinned builds.

Every file is verified against the SHA-256 pin in config.py BEFORE it is
accepted; a mismatch aborts the build. Safe to run repeatedly.

Usage: python installer/fetch_models.py [destination-dir]
"""

import hashlib
import os
import sys
import urllib.request
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import config  # pinned URLs + SHA-256 values


def _fetch(url):
    config.validate_download_url(url)
    req = urllib.request.Request(url, headers={"User-Agent": "SentinelFace-build"})
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(req, timeout=300) as response:  # nosec B310 - allowlisted HTTPS + SHA-256 pin
        return response.read()


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def fetch_all(dest):
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    for name, url in config.MODEL_URLS.items():
        expected = config.MODEL_SHA256[name]
        path = dest / name
        if path.exists() and sha256(path.read_bytes()) == expected:
            print(f"[models] verified existing {name}")
            continue
        data = _fetch(url)
        actual = sha256(data)
        if actual != expected:
            raise ValueError(f"model {name} failed SHA-256 pin: "
                             f"expected {expected}, got {actual}")
        path.write_bytes(data)
        print(f"[models] downloaded + verified {name} ({len(data)} bytes)")
    return True


def main(argv=None):
    argv = argv if argv is not None else sys.argv[1:]
    dest = Path(argv[0]) if argv else _ROOT / "models"
    try:
        fetch_all(dest)
    except Exception as exc:
        print(f"[models] FAILED: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
