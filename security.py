"""
SentinelFace security primitives.

Fail-closed by design: every helper here raises (or returns a
conservative value) instead of silently degrading to an insecure path.

* DPAPI at-rest encryption for biometric PII (owner.npz embeddings)
* NTFS ACL hardening for user data directories (Recordings/snapshots/faces)
* SHA-256 pinning for the bundled ONNX models - mismatched models are refused
* Append-only, ACL-protected audit log for security-relevant events
* Tamper-resistant PID file (sealed with DPAPI - a plain-text edit fails)
* One-shot erase of all personal data (privacy / data-subject deletion)

Logging hygiene: this module never writes file paths, secrets, images or
audio into logs - only file *names* and short reason codes.
"""

import ctypes
import hashlib
import json
import logging
import os
import subprocess
import time
import tempfile
from datetime import datetime, timezone
from pathlib import Path

APP_DIR = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "SentinelFace"
AUDIT_LOG = APP_DIR / "audit.log"
STATE_FILE = APP_DIR / "state.json"

# SentinelFace Data, Protected, Owner payload, format v1
_MAGIC = b"SFDPOW1\x00"
_UI_FORBIDDEN = 0x1          # never show a DPAPI UI prompt (services/CI)
_CHUNK = 1 << 20

# Files/dirs inside APP_DIR that hold personal data
DATA_DIRS = ("Recordings", "snapshots", "faces")
DATA_FILES = ("owner.npz", "guard.log", "sentinel.log", "audit.log",
              "state.json", "guard.pid", "sentinel.pid")


class CryptoError(RuntimeError):
    """Raised when a payload cannot be protected/unprotected (fail closed)."""


# --------------------------------------------------------------------- DPAPI
class _DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", ctypes.c_ulong),
                ("pbData", ctypes.POINTER(ctypes.c_ubyte))]


def _blob(data: bytes):
    buf = ctypes.create_string_buffer(data, len(data))
    return (_DATA_BLOB(len(data),
                       ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte))),
            buf)


def _crypt32():
    if os.name != "nt":
        raise CryptoError("DPAPI is only available on Windows")
    return ctypes.windll.crypt32


def _protect(data: bytes) -> bytes:
    crypt32 = _crypt32()
    crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB), ctypes.c_wchar_p,
        ctypes.POINTER(_DATA_BLOB), ctypes.c_void_p, ctypes.c_void_p,
        ctypes.c_ulong, ctypes.POINTER(_DATA_BLOB)]
    crypt32.CryptProtectData.restype = ctypes.c_int
    in_buf, keep = _blob(data)          # keep alive across the call
    out = _DATA_BLOB()
    ok = crypt32.CryptProtectData(
        ctypes.byref(in_buf), "SentinelFace", None, None, None,
        _UI_FORBIDDEN, ctypes.byref(out))
    if not ok:
        raise CryptoError(f"CryptProtectData failed (error {ctypes.GetLastError()})")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(
            ctypes.cast(out.pbData, ctypes.c_void_p))


def _unprotect(data: bytes) -> bytes:
    crypt32 = _crypt32()
    crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB), ctypes.POINTER(ctypes.c_wchar_p),
        ctypes.POINTER(_DATA_BLOB), ctypes.c_void_p, ctypes.c_void_p,
        ctypes.c_ulong, ctypes.POINTER(_DATA_BLOB)]
    crypt32.CryptUnprotectData.restype = ctypes.c_int
    in_buf, keep = _blob(data)
    out = _DATA_BLOB()
    desc = ctypes.c_wchar_p()
    ok = crypt32.CryptUnprotectData(
        ctypes.byref(in_buf), ctypes.byref(desc), None, None, None,
        _UI_FORBIDDEN, ctypes.byref(out))
    if not ok:
        raise CryptoError(
            f"CryptUnprotectData failed (error {ctypes.GetLastError()})")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(
            ctypes.cast(out.pbData, ctypes.c_void_p))


def seal(plaintext: bytes) -> bytes:
    """Encrypt bytes for the current Windows user (DPAPI). Never falls back
    to writing plaintext: any failure raises CryptoError."""
    if not isinstance(plaintext, (bytes, bytearray)):
        raise CryptoError("seal() expects bytes")
    return _MAGIC + _protect(bytes(plaintext))


def is_sealed(blob: bytes) -> bool:
    return bytes(blob[:len(_MAGIC)]) == _MAGIC


def unseal(blob: bytes) -> bytes:
    if not is_sealed(blob):
        raise CryptoError("payload is not sealed")
    return _unprotect(bytes(blob[len(_MAGIC):]))


def open_payload(data: bytes) -> bytes:
    """Plaintext bytes for a sealed payload; legacy (pre-encryption)
    payloads are returned as-is so they can be migrated. Decrypt failures
    raise CryptoError - callers must treat that as 'no data' (fail closed)."""
    if is_sealed(data):
        return unseal(data)
    return bytes(data)


def read_payload(path) -> bytes:
    p = Path(path)
    try:
        data = p.read_bytes()
    except OSError as exc:
        raise CryptoError(f"cannot read {p.name}: {exc}") from exc
    return open_payload(data)


def atomic_write(path, data: bytes) -> None:
    """Replace a local file with a unique, flushed temporary file.

    This helper does NOT encrypt. Biometric callers must use write_payload.
    Unique siblings prevent simultaneous writers from sharing a .tmp file.
    """
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=p.parent, prefix=f".{p.name}.",
                                         suffix=".tmp", delete=False) as output:
            temporary = Path(output.name)
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
        harden(temporary)
        os.replace(temporary, p)
        harden(p)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def write_payload(path, plaintext: bytes) -> None:
    """Atomically write a DPAPI-sealed payload and harden its ACL."""
    atomic_write(path, seal(plaintext))


def migrate_legacy(path) -> bool:
    """Re-seal a legacy plaintext payload (best effort).

    Returns True when the file ends up sealed.
    """
    p = Path(path)
    try:
        data = p.read_bytes()
    except OSError:
        return False
    if is_sealed(data):
        return True
    try:
        write_payload(p, data)
        logging.info("migrated %s to sealed format", p.name)
        return True
    except Exception as exc:
        logging.warning("could not seal %s: %s", p.name, exc)
        return False


# ---------------------------------------------------------------------- ACL
_HARDENED = set()
_SKIPPED = set()


def _current_user() -> str:
    try:
        out = subprocess.run(["whoami"], capture_output=True, text=True,
                             timeout=15)
        who = (out.stdout or "").strip()
        if who:
            return who
    except Exception:
        pass
    user = os.environ.get("USERNAME")
    if not user:
        raise CryptoError("cannot determine current user for ACL hardening")
    return user


def _system_sees(path) -> bool:
    """True when system tools (cmd/icacls) can see the path.

    Microsoft Store (MSIX) Python virtualizes %LOCALAPPDATA% writes into a
    package overlay: Python sees the file, system tools do not. ACLs are a
    no-op there (the overlay is per-user by construction), so we detect it
    and skip instead of logging warnings forever.
    """
    try:
        r = subprocess.run(
            ["cmd", "/c", "if", "exist", f'"{path}"', "echo", "YES"],
            capture_output=True, text=True, timeout=15)
        return "YES" in (r.stdout or "")
    except Exception:
        return False


def harden(path, recursive: bool = False) -> bool:
    """Restrict a file/dir to the current user + SYSTEM (inheritance off).

    Returns True when the ACL is in place (or already was). Failures are
    logged and reported as False - encryption remains the primary
    protection for biometric PII.
    """
    if os.name != "nt":
        return False
    p = Path(path)
    if not p.exists():
        return False
    key = str(p.resolve()).lower()
    if key in _HARDENED:
        return True
    if key in _SKIPPED:
        return False
    try:
        user = _current_user()
    except Exception as exc:
        logging.warning("acl hardening skipped for %s: %s", p.name, exc)
        return False
    is_dir = p.is_dir()
    rights = ":(OI)(CI)F" if is_dir else ":F"
    cmd = ["icacls", str(p), "/inheritance:r",
           "/grant:r", f"{user}{rights}",
           "/grant:r", f"SYSTEM{rights}"]
    if recursive and is_dir:
        cmd.append("/T")
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    except Exception as exc:
        logging.warning("acl hardening skipped for %s: %s", p.name, exc)
        return False
    if r.returncode != 0:
        err = (r.stderr or r.stdout or "").strip()[:160]
        if "cannot find" in err.lower() and not _system_sees(p):
            _SKIPPED.add(key)
            logging.info("acl hardening skipped for %s: path is virtualized "
                         "(app-container overlay)", p.name)
            return False
        logging.warning("acl hardening failed for %s: %s", p.name, err)
        return False
    _HARDENED.add(key)
    return True


def harden_app_dirs() -> bool:
    """Harden every personal-data location under APP_DIR. Idempotent."""
    if os.name != "nt":
        return False
    ok = True
    targets = [APP_DIR] + [APP_DIR / d for d in DATA_DIRS]
    targets += [APP_DIR / f for f in DATA_FILES if (APP_DIR / f).exists()]
    for t in targets:
        if t.exists():
            ok = harden(t) and ok
    return ok


def acl_summary(path) -> str:
    """icacls output for ``path`` (used by tests / diagnostics)."""
    r = subprocess.run(["icacls", str(path)], capture_output=True,
                       text=True, timeout=60)
    return (r.stdout or "") + (r.stderr or "")


# ----------------------------------------------------------- model integrity
_HASH_CACHE = {}


def sha256_file(path) -> str:
    p = Path(path)
    st = p.stat()
    cached = _HASH_CACHE.get(str(p).lower())
    if cached and cached[0] == st.st_size and cached[1] == st.st_mtime_ns:
        return cached[2]
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for block in iter(lambda: f.read(_CHUNK), b""):
            h.update(block)
    digest = h.hexdigest()
    _HASH_CACHE[str(p).lower()] = (st.st_size, st.st_mtime_ns, digest)
    return digest


def verify_model(path, name) -> tuple:
    """(ok, reason) for a model file against the pinned SHA-256.

    Fail closed: an unknown (unpinned) model name never verifies, so a
    file dropped next to the real models can never be loaded.
    """
    from config import MODEL_SHA256, MODEL_SIZES
    p = Path(path)
    if not p.exists():
        return False, "missing"
    expected = MODEL_SHA256.get(name)
    if not expected:
        return False, "unpinned model (no SHA-256 registered)"
    expected_size = MODEL_SIZES.get(name)
    actual_size = p.stat().st_size
    if expected_size is not None and actual_size != expected_size:
        return False, f"size mismatch (expected {expected_size}, got {actual_size})"
    actual = sha256_file(p)
    if actual.lower() != expected.lower():
        return False, f"sha256 mismatch (expected {expected[:12]}..., got {actual[:12]}...)"
    return True, "ok"


# -------------------------------------------------------------------- audit
def _sanitized(value):
    if isinstance(value, bool) or isinstance(value, (int, float)):
        return value
    if isinstance(value, str):
        return value[:120]
    if isinstance(value, Path):
        return value.name[:120]
    return str(value)[:120]


def audit(event: str, **details) -> None:
    """Append one JSON line to the ACL-protected audit log.

    Logging hygiene: only short event codes and sanitized scalars - no
    paths, secrets, images or audio.
    """
    entry = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
             "event": str(event)[:64]}
    for key, value in details.items():
        entry[str(key)[:32]] = _sanitized(value)
    try:
        APP_DIR.mkdir(parents=True, exist_ok=True)
        with open(AUDIT_LOG, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, separators=(",", ":")) + "\n")
        harden(AUDIT_LOG)
    except Exception as exc:
        logging.warning("audit write failed: %s", exc)


# ----------------------------------------------------- tamper-resistant PID
def write_pid(path, pid=None) -> bool:
    """Persist the monitor PID as a DPAPI-sealed payload.

    A plain-text edit (or a file written by another user) fails to unseal
    and is discarded on the next read - tampering cannot forge a valid
    PID file without the user's DPAPI key.
    """
    payload = json.dumps({"pid": int(pid if pid is not None else os.getpid()),
                          "ts": int(time.time())}).encode("utf-8")
    try:
        write_payload(path, payload)
        return True
    except Exception as exc:
        logging.warning("pid write failed: %s", exc)
        return False


def read_pid(path) -> int:
    """Sealed PID, or None when absent/tampered (fail closed)."""
    p = Path(path)
    if not p.exists():
        return None
    try:
        data = json.loads(read_payload(p).decode("utf-8"))
        return int(data["pid"])
    except Exception:
        logging.warning("guard.pid failed integrity check - discarding "
                        "(tampered or legacy plain-text)")
        try:
            p.unlink()
        except OSError:
            pass
        return None


def clear_pid(path, pid=None) -> None:
    """Remove our PID file; never remove another instance's."""
    p = Path(path)
    if not p.exists():
        return
    if pid is not None:
        current = read_pid(path)
        if current is not None and current != int(pid):
            return
    try:
        p.unlink()
    except OSError:
        pass


# ------------------------------------------------------------------ state
def write_state(status: str, **extra) -> None:
    """Publish monitor state (heartbeat) for the GUI and audit trail."""
    entry = {"status": str(status)[:32], "pid": os.getpid(),
             "updated": int(time.time())}
    for key, value in extra.items():
        entry[str(key)[:32]] = _sanitized(value)
    try:
        APP_DIR.mkdir(parents=True, exist_ok=True)
        tmp = STATE_FILE.with_name(STATE_FILE.name + ".tmp")
        tmp.write_text(json.dumps(entry, separators=(",", ":")),
                       encoding="utf-8")
        os.replace(tmp, STATE_FILE)
        harden(STATE_FILE)
    except Exception as exc:
        logging.warning("state write failed: %s", exc)


def read_state():
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return None


# ------------------------------------------------------------------ erasure
def _close_app_log_handlers(root: Path) -> None:
    """Close FileHandlers that keep our own log files open.

    On Windows an open log file cannot be unlinked; guard.py installs a
    root FileHandler at import, which is why 'guard.log' was the one item
    that always failed to erase.
    """
    root = Path(root).resolve()
    loggers = [logging.getLogger()]
    loggers += [logging.getLogger(name)
                for name in list(logging.Logger.manager.loggerDict)]
    for logger in loggers:
        for handler in list(logger.handlers):
            if not isinstance(handler, logging.FileHandler):
                continue
            try:
                base = Path(handler.baseFilename).resolve()
                if base == root or root in base.parents:
                    handler.flush()
                    handler.close()
                    logger.removeHandler(handler)
            except Exception:
                logging.exception("could not close a log handler before erasure")


def erase_user_data(app_dir=None, keep_models: bool = True) -> dict:
    """Delete every piece of personal data (privacy reset).

    Anything that cannot be deleted is reported in the result instead of
    being silently kept (fail closed). ``keep_models`` retains the
    non-personal ONNX model files.
    """
    root = Path(app_dir or APP_DIR)
    deleted, failed, sanitized = [], [], []
    _close_app_log_handlers(root)      # release guard.log / sentinel.log first

    def _drop(target: Path, label: str):
        try:
            if target.is_dir():
                import shutil
                shutil.rmtree(target)
            elif target.exists():
                target.unlink()
            deleted.append(label)
        except Exception as exc:
            # Log the REAL failure (with traceback) instead of silently
            # reporting an incomplete erase to the user.
            logging.exception("erase failed for %s: %s", label, exc)
            audit("erase_item_failed", item=label[:32],
                  reason=type(exc).__name__)
            # A file locked by another process can still be sanitised in
            # place: empty it so no personal data remains on disk.
            try:
                if target.is_file() and target.exists():
                    with open(target, "wb"):
                        pass
                    sanitized.append(label)
                    return
            except Exception:
                pass
            failed.append(label)

    for name in DATA_DIRS:
        _drop(root / name, name)
    for name in DATA_FILES:
        if name == "audit.log":
            continue                        # re-created below for the record
        _drop(root / name, name)
    if not keep_models:
        _drop(root / "models", "models")
    # owner.npz may sit at legacy locations too
    _drop(Path.home() / "SecurityCam" / "owner.npz", "legacy_owner.npz")
    _drop(root / "owner.npz.tmp", "owner.npz.tmp")

    root.mkdir(parents=True, exist_ok=True)
    audit("erase_user_data", deleted=len(deleted), failed=len(failed),
          sanitized=len(sanitized), ok=not failed)
    return {"deleted": deleted, "failed": failed, "sanitized": sanitized}
