"""Scan code + git history for committed secrets (gitleaks-style gate).

Uses detect-secrets' high-entropy plugins over `git log -p` output. Known,
published model SHA-256 pins are excluded (they are integrity data, not
credentials). Exits 1 on any other candidate so CI fails on a real leak.

Production equivalent: `gitleaks detect --source . --log-opts=--all`
"""

import json
import subprocess
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from detect_secrets.plugins.high_entropy_strings import (
    Base64HighEntropyString, HexHighEntropyString,
)


def _known_pins():
    """Published model hashes + their baselined fingerprints (not secrets)."""
    try:
        import config
        known = set(v.lower() for v in config.MODEL_SHA256.values())
    except Exception:
        known = set()
    baseline = _ROOT / ".secrets.baseline"
    try:
        if baseline.exists():
            data = json.loads(baseline.read_text(encoding="utf-8"))
            for items in data.get("results", {}).values():
                for item in items:
                    digest = item.get("hashed_secret")
                    if digest:
                        known.add(str(digest).lower())
    except Exception:
        pass
    return known


def scan_history(all_branches=True):
    cmd = ["git", "log", "-p"]
    if all_branches:
        cmd.append("--all")
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    text = proc.stdout or ""
    plugins = [Base64HighEntropyString(), HexHighEntropyString()]
    known = _known_pins()
    findings = []
    for lineno, line in enumerate(text.splitlines(), 1):
        if any(pin in line.lower() for pin in known):
            continue
        for plugin in plugins:
            try:
                secrets = plugin.analyze_line("git-history", line, lineno)
            except Exception:
                continue
            for secret in secrets:
                value = getattr(secret, "secret_hash", "") or ""
                value = str(getattr(secret, "secret", value))
                if any(pin in value or value in pin for pin in known):
                    continue
                findings.append((lineno, plugin.__class__.__name__,
                                 value[:16]))
    return findings


def main():
    findings = scan_history()
    print(f"[secret-history] candidates: {len(findings)}")
    for item in findings[:20]:
        print("  ", item)
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())
