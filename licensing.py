"""SentinelFace commercial licensing (client side).

Design goals
------------
* Pure, injectable API: no GUI, no process exit, no global state except an
  optional sealed file. ``LicensingManager(public_key_b64, state_path,
  clock=..., network=...)`` is all a caller needs.
* Offline-safe: ``status()`` is a *description* of capabilities, never a hard
  lock.  An offline or expired installation degrades to read-only/warning
  flags that the caller may act on.  This module never calls ``sys.exit``.
* Tamper-evident: entitlement tokens are Ed25519-signed by the activation
  server.  Only the *public* verifying key lives in this file (or is supplied
  via a vendor key file / environment variable); the private signing key is
  never shipped to customers.  Tokens are bound to a device id, an issue time,
  an expiry and a random nonce; replayed nonces/tokens are rejected using
  sealed local state.  Local state is written with
  :func:`security.write_payload` (DPAPI on Windows); the legacy plaintext
  fallback applies only to the state file on non-Windows developer machines,
  never to the signing secret.
* Subscription tiers are ``free`` (trial / unlicensed) and ``pro`` (paid).
  The server's legacy tier names (``monthly``, ``annual``, ``lifetime``) are
  accepted and mapped to ``pro``; ``trial`` maps to ``free``.
* The cached entitlement is additionally sealed with an HMAC-SHA256 token
  bound to the local device id.  Its secret is generated locally and stored
  with the same DPAPI-backed helpers, never in plaintext.  A tampered local
  token fails closed; no license is ever synthesized locally.
* A time-limited free trial is created locally, but it is *not* a license:
  a paid entitlement only comes from an Ed25519-signed server token.

The matching private signing key is NEVER shipped here.  The built-in public
key is a real generated key whose private half was discarded; replace it with
your own keypair before selling licenses.  See LICENSING.md,
docs/OFFLINE_INSTALL.md and ``license_server.py`` for key provisioning.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import logging
import os
import platform
import re
import tempfile
import threading
import time
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

try:  # config.py is part of the application; keep the module importable alone
    import config
except ImportError:  # pragma: no cover - only for isolated module use
    config = None  # type: ignore[assignment]

# Ed25519 public key (raw 32 bytes, base64) for the bundled reference build.
# It is a real generated key, but the private half was discarded on creation:
# no license can be signed with it.  Replace this constant (or set
# SENTINELFACE_LICENSE_PUBLIC_KEY_B64 / _FILE) with the public half of YOUR
# keypair before issuing paid licenses.  See LICENSING.md and
# ``python license_server.py generate-keys``.
PUBLIC_KEY_B64 = (
    "2TaIRdALKRPYnLVhwNeblyggbQBxVKo9HkioulRDES4="
)

SCHEMA_VERSION = 1
TOKEN_VERSION = 1
TRIAL_DAYS = 14
OFFLINE_GRACE_DAYS = 7
MAX_ACTIVATIONS = 2                # reference server default, mirrored here
CLOCK_SKEW_SECONDS = 300
TIERS = ("trial", "free", "monthly", "annual", "lifetime", "pro",
         "enterprise")
DEFAULT_STATE_FILENAME = "license_state.json"
DEFAULT_USAGE_FILENAME = "license_usage.json"

# Subscription vocabulary used by callers (the UI/CLI should display these).
# ``plan`` is the product level (free/pro); ``license_tier`` is the exact
# signed tier (trial/monthly/annual/lifetime/pro/enterprise).
TIER_FREE = "free"
TIER_PRO = "pro"
PAID_TIERS = frozenset({"monthly", "annual", "lifetime", "pro", "enterprise"})

# Local HMAC token format: <base64url(canonical-json)>.<base64url(hmac)>
LOCAL_TOKEN_VERSION = 1
LOCAL_SECRET_BYTES = 32
DEFAULT_SECRET_FILENAME = "license_device.key"

# Guardrails for the optional external key file (see read_external_key()).
MAX_KEY_FILE_BYTES = 4096
_KEY_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{3,2048}$")


def _config_attr(name: str, default: Any) -> Any:
    """Read an optional config constant without ever mutating config."""
    return getattr(config, name, default) if config is not None else default


def _config_int(name: str, default: int, *, minimum: int = 1) -> int:
    value = _config_attr(name, default)
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise StorageError(f"config.{name} must be an integer >= {minimum}")
    return value


def trial_duration_days() -> int:
    """Trial length in days, overridable via ``config.TRIAL_DURATION_DAYS``."""
    return _config_int("TRIAL_DURATION_DAYS", TRIAL_DAYS)


def grace_period_days() -> int:
    """Offline grace window, overridable via ``config.GRACE_PERIOD_DAYS``."""
    return _config_int("GRACE_PERIOD_DAYS", OFFLINE_GRACE_DAYS)


def activation_limit() -> int:
    """Maximum devices per license, overridable via ``config.MAX_ACTIVATIONS``."""
    return _config_int("MAX_ACTIVATIONS", MAX_ACTIVATIONS)


def daily_capture_limit() -> int:
    """Free-tier capture quota, overridable via ``config.FREE_DAILY_CAPTURE_LIMIT``."""
    return _config_int("FREE_DAILY_CAPTURE_LIMIT", 20)


def daily_export_limit() -> int:
    """Free-tier export quota, overridable via ``config.FREE_DAILY_EXPORT_LIMIT``."""
    return _config_int("FREE_DAILY_EXPORT_LIMIT", 5)


def entitlement_check_url() -> str | None:
    """Optional external entitlement service URL (None = check disabled).

    Configure via ``config.ENTITLEMENT_CHECK_URL`` or, for deployments that
    cannot edit code, the ``SENTINELFACE_ENTITLEMENT_URL`` environment
    variable.  There is deliberately no hard-coded default service.
    """
    value = _config_attr("ENTITLEMENT_CHECK_URL", None)
    if isinstance(value, str) and value.strip():
        return value.strip()
    env_value = os.environ.get("SENTINELFACE_ENTITLEMENT_URL", "")
    return env_value.strip() or None


def license_key_path() -> Path | None:
    """Optional path to a vendor-supplied key file (no file is created)."""
    value = _config_attr("LICENSE_KEY_PATH", None)
    if value is None:
        return None
    if isinstance(value, (str, os.PathLike)):
        return Path(value)
    raise ValueError("config.LICENSE_KEY_PATH must be a path")


def plan_for_tier(tier: str | None) -> str:
    """Map a server tier to the public ``free`` / ``pro`` subscription plan."""
    if tier in PAID_TIERS:
        return TIER_PRO
    return TIER_FREE


# ------------------------------------------------------------------ errors
class LicensingError(RuntimeError):
    """Base class for every licensing failure (never exits the process)."""

    code = "licensing_error"

    def __init__(self, message: str = "", *, code: str | None = None):
        super().__init__(message)
        if code is not None:
            self.code = code


class InvalidTokenError(LicensingError):
    code = "invalid_token"


class WrongDeviceError(InvalidTokenError):
    code = "wrong_device"


class ReplayError(InvalidTokenError):
    code = "replay"


class ClockSkewError(InvalidTokenError):
    code = "clock_skew"


class LicenseExpiredError(LicensingError):
    code = "license_expired"


class TrialAlreadyUsedError(LicensingError):
    code = "trial_used"


class ActivationLimitError(LicensingError):
    code = "activation_limit"


class InvalidLicenseError(LicensingError):
    code = "invalid_license"


class LicenseInactiveError(LicensingError):
    code = "license_inactive"


class NetworkError(LicensingError):
    code = "network"


class NetworkUnavailableError(NetworkError):
    code = "network_unavailable"


class StorageError(LicensingError):
    code = "storage"


ERROR_TYPES = {
    cls.code: cls for cls in (
        InvalidTokenError, WrongDeviceError, ReplayError, ClockSkewError,
        LicenseExpiredError, TrialAlreadyUsedError, ActivationLimitError,
        InvalidLicenseError, LicenseInactiveError, NetworkError,
        NetworkUnavailableError, StorageError,
    )
}


def error_from_code(code: str, message: str = "") -> LicensingError:
    """Map a server ``error`` code to a typed client exception."""
    return ERROR_TYPES.get(str(code), LicensingError)(message or str(code),
                                                       code=str(code))


# ------------------------------------------------------------ token format
def b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def b64url_decode(text: str) -> bytes:
    if not isinstance(text, str) or not text:
        raise InvalidTokenError("empty base64url component")
    try:
        raw = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (binascii.Error, ValueError) as exc:
        raise InvalidTokenError("malformed base64url component") from exc
    if b64url_encode(raw) != text:      # reject non-canonical encodings
        raise InvalidTokenError("non-canonical base64url component")
    return raw


def canonical_bytes(payload: dict) -> bytes:
    """Deterministic signing input (the server signs exactly these bytes)."""
    return json.dumps(payload, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True).encode("utf-8")


def token_signing_input(payload: dict) -> str:
    """Base64url payload part of a token (shared with the server signer)."""
    return b64url_encode(canonical_bytes(payload))


def join_token(payload_part: str, signature: bytes) -> str:
    return f"{payload_part}.{b64url_encode(signature)}"


def parse_token(token: str) -> tuple[str, bytes, bytes]:
    """Split a token into (signing input, payload bytes, signature bytes)."""
    if not isinstance(token, str) or token.count(".") != 1:
        raise InvalidTokenError("token must have exactly two dot-separated parts")
    payload_part, signature_part = token.split(".")
    payload_bytes = b64url_decode(payload_part)
    signature = b64url_decode(signature_part)
    if len(signature) != 64:
        raise InvalidTokenError("invalid Ed25519 signature length")
    return payload_part, payload_bytes, signature


def _public_key(public_key_b64: str):
    from cryptography.exceptions import InvalidSignature  # noqa: F401
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    try:
        raw = base64.b64decode("".join(str(public_key_b64).split()), validate=True)
    except (binascii.Error, ValueError) as exc:
        raise InvalidTokenError("public key is not valid base64") from exc
    try:
        if len(raw) == 32:
            return Ed25519PublicKey.from_public_bytes(raw)
        return serialization.load_der_public_key(raw)
    except Exception as exc:
        raise InvalidTokenError("public key is not a valid Ed25519 key") from exc


@dataclass(frozen=True)
class TokenClaims:
    """Verified contents of a signed entitlement token."""

    token: str
    license_id: str
    tier: str
    device_id: str
    issued_at: int
    expires_at: Optional[int]
    nonce: str

    @property
    def nonce_hash(self) -> str:
        return hashlib.sha256(self.nonce.encode("utf-8")).hexdigest()

    @property
    def token_hash(self) -> str:
        return hashlib.sha256(self.token.encode("utf-8")).hexdigest()


def as_timestamp(value: Any) -> int:
    """Accept an injected clock returning a datetime, int or float."""
    if value is None:
        value = datetime.now(timezone.utc)
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return int(value.timestamp())
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return int(value)
    raise TypeError("clock must return a datetime, int or float")


def verify_token(token: str, public_key_b64: str = PUBLIC_KEY_B64,
                 device_id: str | None = None, now: Any = None,
                 skew: int = CLOCK_SKEW_SECONDS,
                 check_expiry: bool = True) -> TokenClaims:
    """Verify signature, structure, device binding, time bounds and version.

    Expiry checking can be disabled so the caller can still evaluate an
    offline grace window from an otherwise trustworthy (expired) token.
    """
    from cryptography.exceptions import InvalidSignature

    _, payload_bytes, signature = parse_token(token)
    try:
        _public_key(public_key_b64).verify(signature, payload_bytes)
    except InvalidSignature as exc:
        raise InvalidTokenError("entitlement signature does not verify") from exc
    try:
        payload = json.loads(payload_bytes.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise InvalidTokenError("token payload is not JSON") from exc
    if not isinstance(payload, dict):
        raise InvalidTokenError("token payload must be an object")
    if payload.get("v") != TOKEN_VERSION:
        raise InvalidTokenError("unsupported token version")
    for field in ("license_id", "tier", "device_id", "nonce"):
        if not isinstance(payload.get(field), str) or not payload[field]:
            raise InvalidTokenError(f"missing or invalid token field: {field}")
    if payload["tier"] not in TIERS:
        raise InvalidTokenError("unknown license tier")
    issued_at, expires_at = payload.get("issued_at"), payload.get("expires_at")
    if not isinstance(issued_at, int) or isinstance(issued_at, bool):
        raise InvalidTokenError("invalid issued_at")
    if expires_at is not None and (
            not isinstance(expires_at, int) or isinstance(expires_at, bool)):
        raise InvalidTokenError("invalid expires_at")
    now_ts = as_timestamp(now)
    if issued_at > now_ts + skew:
        raise ClockSkewError("token is dated in the future")
    if expires_at is not None and expires_at < issued_at:
        raise InvalidTokenError("expires_at precedes issued_at")
    if device_id is not None and payload["device_id"] != device_id:
        raise WrongDeviceError("token is bound to a different device")
    if check_expiry and expires_at is not None and now_ts >= expires_at:
        raise LicenseExpiredError("entitlement has expired")
    return TokenClaims(token=token, license_id=payload["license_id"],
                       tier=payload["tier"], device_id=payload["device_id"],
                       issued_at=issued_at, expires_at=expires_at,
                       nonce=payload["nonce"])


# ------------------------------------------------------- local HMAC tokens
@dataclass(frozen=True)
class LocalTokenClaims:
    """Contents of a locally sealed, machine-bound entitlement token."""

    token: str
    plan: str
    license_tier: str
    license_id: str
    device_id: str
    issued_at: int
    expires_at: Optional[int]
    proof: str

    @property
    def tier(self) -> str:
        return self.plan


def make_local_payload(*, claims: TokenClaims | None = None,
                       plan: str | None = None, license_tier: str | None = None,
                       license_id: str | None = None, device_id: str,
                       issued_at: int, expires_at: int | None,
                       proof: str) -> dict:
    """Build the canonical payload for a local token (pure function)."""
    if claims is not None:
        plan = plan or plan_for_tier(claims.tier)
        license_tier = license_tier or claims.tier
        license_id = license_id or claims.license_id
        expires_at = claims.expires_at if expires_at is None else expires_at
        issued_at = claims.issued_at
        proof = proof or hashlib.sha256(claims.token.encode("utf-8")).hexdigest()
    if plan not in (TIER_FREE, TIER_PRO):
        raise ValueError("plan must be free or pro")
    return {
        "v": LOCAL_TOKEN_VERSION,
        "k": "local",
        "plan": plan,
        "license_tier": str(license_tier or "trial"),
        "license_id": str(license_id or ""),
        "device_id": str(device_id),
        "issued_at": int(issued_at),
        "expires_at": None if expires_at is None else int(expires_at),
        "proof": str(proof),
    }


def sign_local_token(payload: dict, secret: bytes) -> str:
    """HMAC-sign a canonical local payload with the machine secret."""
    if not isinstance(secret, (bytes, bytearray)) or len(secret) < 16:
        raise StorageError("local signing secret is missing or too short")
    part = b64url_encode(canonical_bytes(payload))
    signature = hmac.new(bytes(secret), part.encode("ascii"),
                         hashlib.sha256).digest()
    return f"{part}.{b64url_encode(signature)}"


def verify_local_token(token: str, secret: bytes,
                       device_id: str | None = None, now: Any = None,
                       check_expiry: bool = True) -> LocalTokenClaims:
    """Verify a local HMAC token. Fail closed on any malformed input."""
    if not isinstance(secret, (bytes, bytearray)) or len(secret) < 16:
        raise StorageError("local signing secret is missing or too short")
    if not isinstance(token, str) or token.count(".") != 1:
        raise InvalidTokenError("local token must have two dot-separated parts")
    part, signature_part = token.split(".")
    expected = hmac.new(bytes(secret), part.encode("ascii"),
                        hashlib.sha256).digest()
    try:
        signature = b64url_decode(signature_part)
    except InvalidTokenError as exc:
        raise InvalidTokenError("malformed local token signature") from exc
    if len(signature) != len(expected) or not hmac.compare_digest(
            signature, expected):
        raise InvalidTokenError("local token signature does not verify")
    try:
        payload = json.loads(b64url_decode(part).decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise InvalidTokenError("local token payload is not JSON") from exc
    if not isinstance(payload, dict):
        raise InvalidTokenError("local token payload must be an object")
    if payload.get("v") != LOCAL_TOKEN_VERSION or payload.get("k") != "local":
        raise InvalidTokenError("unsupported local token version")
    if payload.get("plan") not in (TIER_FREE, TIER_PRO):
        raise InvalidTokenError("unknown subscription plan in local token")
    for field in ("license_tier", "license_id", "device_id", "proof"):
        if not isinstance(payload.get(field), str) or not payload[field]:
            raise InvalidTokenError(f"missing local token field: {field}")
    issued_at, expires_at = payload.get("issued_at"), payload.get("expires_at")
    if not isinstance(issued_at, int) or isinstance(issued_at, bool):
        raise InvalidTokenError("invalid local token issued_at")
    if expires_at is not None and (
            not isinstance(expires_at, int) or isinstance(expires_at, bool)):
        raise InvalidTokenError("invalid local token expires_at")
    if device_id is not None and payload["device_id"] != device_id:
        raise WrongDeviceError("local token is bound to a different device")
    if check_expiry and expires_at is not None and as_timestamp(now) >= expires_at:
        raise LicenseExpiredError("local entitlement has expired")
    return LocalTokenClaims(
        token=token, plan=payload["plan"], license_tier=payload["license_tier"],
        license_id=payload["license_id"], device_id=payload["device_id"],
        issued_at=issued_at, expires_at=expires_at, proof=payload["proof"])


def read_external_key(path: str | os.PathLike | None = None) -> str | None:
    """Safely read a vendor-supplied license key file.

    Pure with respect to application state: it performs no writes, no logging
    of key material and never creates the file.  Missing, unreadable,
    oversized, non-ASCII or oddly shaped inputs return ``None``.  When no
    path is given, ``config.LICENSE_KEY_PATH`` is used if configured.
    """
    candidate = path if path is not None else license_key_path()
    if candidate is None:
        return None
    if isinstance(candidate, (bytes, bytearray)) or not isinstance(
            candidate, (str, os.PathLike)):
        return None
    try:
        source = Path(candidate)
        if not source.is_file():
            return None
        with source.open("rb") as handle:
            raw = handle.read(MAX_KEY_FILE_BYTES + 1)
    except (OSError, ValueError, TypeError):
        return None
    if len(raw) > MAX_KEY_FILE_BYTES:
        return None
    try:
        text = raw.decode("ascii").strip()
    except UnicodeDecodeError:
        return None
    if not _KEY_PATTERN.fullmatch(text):
        return None
    return text


def configured_public_key_b64() -> str:
    """Return the verifying key chosen by env/config, validated (fail closed).

    Order: ``SENTINELFACE_LICENSE_PUBLIC_KEY_B64``,
    ``SENTINELFACE_LICENSE_PUBLIC_KEY_FILE``, then the bundled key.  A file may
    contain raw/base64 DER or a PEM ``PUBLIC KEY`` block.  Invalid material
    raises :class:`StorageError` so the app never runs with a fake verifier.
    """
    value = os.environ.get("SENTINELFACE_LICENSE_PUBLIC_KEY_B64") \
        or _config_attr("LICENSE_PUBLIC_KEY_B64", None)
    if isinstance(value, str) and value.strip():
        key = "".join(value.split())
        try:
            _public_key(key)
        except InvalidTokenError as exc:
            raise StorageError(f"configured license public key is invalid: {exc}") \
                from exc
        return key
    path = os.environ.get("SENTINELFACE_LICENSE_PUBLIC_KEY_FILE") \
        or _config_attr("LICENSE_PUBLIC_KEY_FILE", None)
    if isinstance(path, (str, os.PathLike)) and str(path).strip():
        try:
            raw = Path(path).read_bytes()
        except OSError as exc:
            raise StorageError(f"cannot read license public key file: {exc}") \
                from exc
        if len(raw) > MAX_KEY_FILE_BYTES:
            raise StorageError("license public key file is too large")
        try:
            text = raw.decode("ascii").strip()
        except UnicodeDecodeError as exc:
            raise StorageError("license public key file is not ASCII") from exc
        text = text.replace("-----BEGIN PUBLIC KEY-----", "")
        text = text.replace("-----END PUBLIC KEY-----", "")
        key = "".join(text.split())
        try:
            _public_key(key)
        except InvalidTokenError as exc:
            raise StorageError(f"license public key file is invalid: {exc}") \
                from exc
        return key
    return PUBLIC_KEY_B64


def configured_network():
    """Build the HTTPS client for the configured activation server, if any."""
    url = os.environ.get("SENTINELFACE_LICENSE_SERVER") \
        or _config_attr("LICENSE_SERVER_URL", None)
    if not isinstance(url, str) or not url.strip():
        return None
    url = url.strip()
    if not url.startswith("https://"):
        raise StorageError("license server URL must use HTTPS")
    return HttpNetwork(url)


# ------------------------------------------------------------------- status
@dataclass(frozen=True)
class LicenseStatus:
    """Description of what the installation may do - never an instruction.

    Callers (GUI/guard) decide how to react; this library never exits.  In
    ``grace`` the app keeps monitoring but switches to read-only mode and
    sets ``requires_attention`` so the UI can warn the owner.
    """

    state: str                       # unlicensed|trial|valid|grace|expired|invalid
    tier: Optional[str] = None       # subscription plan: free|pro
    license_tier: Optional[str] = None  # server tier: monthly|annual|...
    plan: Optional[str] = None       # alias of tier for UI/CLI callers
    entitlement_verified: bool = False  # True only after an external check
    valid: bool = False
    grace: bool = False
    expired: bool = False
    trial: bool = False
    trial_available: bool = False
    can_monitor: bool = False
    can_record: bool = False
    can_export: bool = False
    can_transfer: bool = False
    read_only: bool = True
    requires_attention: bool = False
    days_remaining: Optional[int] = None
    expires_at: Optional[int] = None
    license_id: Optional[str] = None
    device_id: str = ""
    reason: str = "none"
    message: str = ""
    network_error: Optional[str] = None

    @property
    def can_start(self) -> bool:
        """Whether monitoring (which always records) may be started."""
        return bool(self.can_monitor and self.can_record)

    def to_dict(self) -> dict:
        return asdict(self)


def _status(state: str, device_id: str, **fields) -> LicenseStatus:
    base = dict(state=state, device_id=device_id)
    base.update(fields)
    return LicenseStatus(**base)


# ------------------------------------------------------------------ storage
try:                                 # tests/support.py installs a test adapter
    import security
except Exception:                    # pragma: no cover - only broken installs
    security = None


class StateStore:
    """Sealed JSON state with a plain fallback only when DPAPI is absent."""

    def __init__(self, path: str | os.PathLike):
        self.path = Path(path)

    def security_usable(self) -> bool:
        if security is None:
            return False
        try:
            security.seal(b"")
            return True
        except Exception:
            return False

    def read(self) -> dict | None:
        if not self.path.exists():
            return None
        data = self.path.read_bytes()
        if security is not None and security.is_sealed(data):
            try:
                raw = security.read_payload(self.path)
            except Exception as exc:
                raise StorageError("license state failed integrity check") from exc
        elif security is not None:
            raw = security.open_payload(data)   # legacy plain state
        else:
            raw = data
        try:
            value = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise StorageError("license state is not valid JSON") from exc
        if not isinstance(value, dict):
            raise StorageError("license state must be an object")
        return value

    def write(self, state: dict) -> None:
        raw = json.dumps(state, sort_keys=True, separators=(",", ":"),
                         ensure_ascii=True).encode("utf-8")
        if self.security_usable():
            try:
                security.write_payload(self.path, raw)
                return
            except Exception as exc:
                raise StorageError(f"cannot persist license state: {exc}") from exc
        # DPAPI genuinely unavailable (e.g. non-Windows dev machine): the
        # requirement is to degrade, not to lose the licence.  Never write
        # plaintext when sealing is available but merely failed.
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(dir=self.path.parent,
                                             prefix=f".{self.path.name}.",
                                             suffix=".tmp", delete=False) as out:
                temporary = Path(out.name)
                out.write(raw)
                out.flush()
                os.fsync(out.fileno())
            os.replace(temporary, self.path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)


class LocalSecret:
    """32-byte machine secret, sealed with DPAPI, for local HMAC tokens.

    Creation is atomic from the caller's perspective: a missing secret is
    generated once, an existing *corrupt* secret is never overwritten (the
    caller fails closed instead of silently weakening integrity).
    """

    def __init__(self, path: str | os.PathLike | None = None):
        if path is None:
            try:
                from config import APP_DIR
                root = Path(APP_DIR)
            except Exception:
                root = Path(os.environ.get("LOCALAPPDATA",
                                           str(Path.home()))) / "SentinelFace"
            path = root / str(_config_attr("LICENSE_SECRET_FILENAME",
                                           DEFAULT_SECRET_FILENAME))
        self.path = Path(path)

    def usable(self) -> bool:
        if security is None:
            return False
        try:
            security.seal(b"")
            return True
        except Exception:
            return False

    def load(self) -> bytes:
        if not self.usable():
            raise StorageError("DPAPI sealing is unavailable for local tokens")
        if not self.path.exists():
            raise StorageError("local signing secret is missing")
        try:
            raw = self.path.read_bytes()
            if not security.is_sealed(raw):
                raise StorageError("local signing secret is not sealed")
            secret = security.read_payload(self.path)
        except StorageError:
            raise
        except Exception as exc:
            raise StorageError("local signing secret failed integrity check") \
                from exc
        if not isinstance(secret, (bytes, bytearray)) or len(secret) \
                != LOCAL_SECRET_BYTES:
            raise StorageError("local signing secret has an invalid length")
        return bytes(secret)

    def load_or_create(self) -> bytes:
        try:
            return self.load()
        except StorageError:
            if self.path.exists() or not self.usable():
                raise
        secret = os.urandom(LOCAL_SECRET_BYTES)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            security.write_payload(self.path, secret)
        except OSError as exc:
            if self.path.exists():
                return self.load()       # another process won the race
            raise StorageError(f"cannot persist local signing secret: {exc}") \
                from exc
        try:
            security.harden(self.path)
        except Exception:                # ACL is defence in depth; seal is key
            pass
        return secret


def _machine_fingerprint() -> str:
    """Stable, non-reversible device identity (no personal data in logs)."""
    pieces = []
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"SOFTWARE\Microsoft\Cryptography") as key:
            pieces.append(str(winreg.QueryValueEx(key, "MachineGuid")[0]))
    except Exception:
        pass
    pieces += [platform.node(), platform.machine()]
    digest = hashlib.sha256("|".join(p for p in pieces if p).encode("utf-8"))
    return digest.hexdigest()[:32]


# ------------------------------------------------------------------ network
class CallbackNetwork:
    """Injectable network double: ``post(path, payload) -> dict``."""

    def __init__(self, callback: Callable[[str, dict], dict]):
        self.callback = callback

    def post(self, path: str, payload: dict) -> dict:
        return self.callback(path, payload)


class HttpNetwork:
    """Minimal stdlib HTTPS client for the reference activation server."""

    def __init__(self, base_url: str, timeout: float = 10.0, *,
                 allow_http: bool = False):
        self.base_url = base_url.rstrip("/")
        self.timeout = float(timeout)
        self.allow_http = bool(allow_http)

    def post(self, path: str, payload: dict) -> dict:
        from urllib import request, error
        url = f"{self.base_url}/{path.lstrip('/')}"
        if not url.startswith("https://") and not (
                self.allow_http and url.startswith("http://")):
            raise NetworkUnavailableError("license server requires HTTPS")
        req = request.Request(
            url, data=json.dumps(payload).encode("utf-8"), method="POST",
            headers={"Content-Type": "application/json",
                     "Accept": "application/json",
                     "X-Idempotency-Key": uuid.uuid4().hex})
        try:
            with request.urlopen(req, timeout=self.timeout) as response:
                raw = response.read(65536)
        except error.HTTPError as exc:
            raw = exc.read(65536)
            try:
                body = json.loads(raw.decode("utf-8"))
                raise error_from_code(body.get("error", "network"),
                                      str(body.get("message", ""))) from exc
            except (UnicodeDecodeError, ValueError) as parse_exc:
                raise NetworkError(f"license server returned HTTP {exc.code}") \
                    from parse_exc
        except (error.URLError, OSError, TimeoutError) as exc:
            raise NetworkUnavailableError("license server is unreachable") from exc
        try:
            body = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise NetworkError("invalid license server response") from exc
        if not isinstance(body, dict):
            raise NetworkError("invalid license server response")
        if not body.get("ok"):
            raise error_from_code(body.get("error", "network"),
                                  str(body.get("message", "")))
        return body


class EntitlementVerifier:
    """Optional external entitlement service (opt-in, fail-closed).

    A configured verifier must explicitly say ``entitled: true``.  Any
    transport error is propagated to the caller and never treated as
    approval.  No fake entitlement can be minted locally.
    """

    def __init__(self, network: Any, path: str | None = None):
        self.network = network
        self.path = path or str(_config_attr("ENTITLEMENT_CHECK_PATH", "/verify"))

    def verify(self, license_key: str | None, device_id: str,
               license_id: str | None = None) -> bool:
        payload = {"device_id": device_id, "client": "sentinelface"}
        if license_key:
            payload["license_key"] = license_key
        if license_id:
            payload["license_id"] = license_id
        response = self.network.post(self.path, payload)
        if not isinstance(response, dict) or response.get("ok") is False:
            return False
        return bool(response.get("entitled"))


# ------------------------------------------------------------------ manager
class LicensingManager:
    """Client-side licensing state machine.

    ``network`` only needs a ``post(path, payload) -> dict`` method, so tests
    can inject a dict/callback double.  ``clock`` may be a callable or a
    fixed value; it is used for token time checks, trial and grace windows.
    """

    def __init__(self, public_key_b64: str | None = None,
                 state_path: str | os.PathLike | None = None,
                 clock: Any = None, network: Any = None, *,
                 device_id: str | None = None,
                 grace_days: int | None = None,
                 trial_days: int | None = None,
                 store: Any = None,
                 secret_path: str | os.PathLike | None = None,
                 entitlement_verifier: Any = None,
                 enforce_entitlement: bool | None = None):
        self.public_key_b64 = (public_key_b64 if public_key_b64 else
                               configured_public_key_b64())
        if state_path is None:
            try:
                from config import APP_DIR
                root = Path(APP_DIR)
            except Exception:
                root = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) \
                    / "SentinelFace"
            state_path = root / DEFAULT_STATE_FILENAME
        self.state_path = Path(state_path)
        self.clock = clock
        self.network = network
        # Limits come from config.py constants (do-not-modify) unless an
        # explicit override is supplied by the caller / tests.
        self.grace_days = (grace_period_days() if grace_days is None
                           else int(grace_days))
        self.trial_days = (trial_duration_days() if trial_days is None
                           else int(trial_days))
        self._fixed_device_id = str(device_id) if device_id else None
        self._store = store if store is not None else StateStore(self.state_path)
        if secret_path is None:
            secret_path = self.state_path.with_name(
                str(_config_attr("LICENSE_SECRET_FILENAME",
                                 DEFAULT_SECRET_FILENAME)))
        self._secret = LocalSecret(secret_path)
        self._secret_cache: bytes | None = None
        self.entitlement_verifier = entitlement_verifier
        self.enforce_entitlement = enforce_entitlement

    # -- local integrity / external entitlement ------------------------------
    def _local_secret(self, *, create: bool = True) -> bytes:
        if self._secret_cache is None:
            self._secret_cache = (self._secret.load_or_create() if create
                                  else self._secret.load())
        return self._secret_cache

    def _effective_verifier(self) -> EntitlementVerifier | None:
        verifier = self.entitlement_verifier
        if verifier is None:
            url = entitlement_check_url()
            if not url:
                return None
            verifier = HttpNetwork(url)
        # Accept either a ready-made verifier or any network-like object.
        return (verifier if isinstance(verifier, EntitlementVerifier)
                else EntitlementVerifier(verifier))

    def _verify_entitlement(self, license_key: str | None, device_id: str,
                            license_id: str | None = None) -> bool | None:
        """Ask the optional service. True/False/None (None = not configured)."""
        verifier = self._effective_verifier()
        if verifier is None:
            return None
        result = bool(verifier.verify(license_key, device_id, license_id))
        enforced = (self.enforce_entitlement if self.enforce_entitlement
                    is not None else True)
        if enforced and not result:
            raise LicenseInactiveError("license key is not entitled to this device")
        return result

    def _mark_entitlement(self, verified: bool | None,
                          source: str = "online") -> None:
        """Record how the entitlement was obtained - never invent approval."""
        state = self._load()
        state["entitlement_verified"] = bool(verified) if verified is not None \
            else False
        state["activation_source"] = source
        self._save(state)

    # -- time / state helpers ------------------------------------------------
    def _now(self) -> int:
        value = self.clock() if callable(self.clock) else self.clock
        return as_timestamp(value)

    def _empty_state(self) -> dict:
        return {"schema": SCHEMA_VERSION, "device_id": self._fixed_device_id or "",
                "trial": None, "entitlement": None, "local_token": None,
                "entitlement_verified": False, "activation_source": None,
                "seen_nonces": {}, "seen_tokens": [], "last_now": self._now(),
                "last_network_check": None}

    def _load(self) -> dict:
        state = self._store.read()
        if state is None:
            return self._empty_state()
        if state.get("schema") != SCHEMA_VERSION:
            raise StorageError("unsupported license state schema")
        for key, value in self._empty_state().items():
            state.setdefault(key, value)
        return state

    def _save(self, state: dict) -> None:
        self._store.write(state)

    def _effective_now(self, state: dict) -> tuple[int, bool]:
        now = self._now()
        last = state.get("last_now")
        if isinstance(last, int) and now < last - CLOCK_SKEW_SECONDS:
            return last, True
        return now, False

    def device_id(self) -> str:
        """Stable device identity; inject ``device_id=`` to override it."""
        if self._fixed_device_id:
            return self._fixed_device_id
        try:
            state = self._load()
            device_id = state.get("device_id")
            if not device_id:
                device_id = _machine_fingerprint() or uuid.uuid4().hex
                state["device_id"] = device_id
                self._save(state)
            return str(device_id)
        except StorageError:
            return _machine_fingerprint() or "unknown-device"

    def _require_network(self):
        if self.network is None:
            raise NetworkUnavailableError("no license server configured")
        return self.network

    def _check_replay(self, claims: TokenClaims, state: dict) -> None:
        if claims.nonce_hash in state.get("seen_nonces", {}):
            raise ReplayError("entitlement nonce was already used")
        if claims.token_hash in state.get("seen_tokens", []):
            raise ReplayError("entitlement token was already used")

    def _accept_token(self, token: str) -> TokenClaims:
        """Verify a freshly issued token and persist it as the entitlement."""
        now = self._now()
        device_id = self.device_id()
        claims = verify_token(token, self.public_key_b64, device_id,
                              now=now, check_expiry=True)
        state = self._load()
        self._check_replay(claims, state)
        state["entitlement"] = {
            "token": claims.token,
            "license_id": claims.license_id,
            "tier": claims.tier,
            "expires_at": claims.expires_at,
            "activated_at": now,
            "nonce_hash": claims.nonce_hash,
            "token_hash": claims.token_hash,
        }
        # Cache an additional HMAC-SHA256 token bound to this device.  The
        # server signature remains the authority; the local token gives the
        # offline checker an integrity-protected copy of the entitlement.
        payload = make_local_payload(
            claims=claims, device_id=device_id, issued_at=now,
            expires_at=claims.expires_at,
            proof=hashlib.sha256(claims.token.encode("utf-8")).hexdigest())
        try:
            state["local_token"] = sign_local_token(payload,
                                                   self._local_secret())
        except StorageError as exc:
            # DPAPI unavailable: no local token is cached, but the Ed25519
            # token is still verified.  status() then uses the legacy path.
            state["local_token"] = None
            logging.warning("local entitlement token unavailable: %s", exc.code)
        if claims.tier == "trial":
            state["trial"] = {"device_id": device_id,
                              "started_at": claims.issued_at,
                              "source": "server"}
        state.setdefault("seen_nonces", {})[claims.nonce_hash] = claims.issued_at
        state.setdefault("seen_tokens", []).append(claims.token_hash)
        state["last_now"] = now
        self._save(state)
        return claims

    # -- public operations ---------------------------------------------------
    def activate(self, license_key: str, tier: str | None = None) -> LicenseStatus:
        """Activate a key online and persist the signed entitlement token."""
        if not isinstance(license_key, str) or not license_key.strip():
            raise ValueError("license_key must be a non-empty string")
        key = license_key.strip()
        device_id = self.device_id()
        verified = self._verify_entitlement(key, device_id)
        payload = {"license_key": key, "device_id": device_id,
                   "client": "sentinelface"}
        if tier:
            if tier not in TIERS:
                raise ValueError(f"unknown tier: {tier}")
            payload["tier"] = tier
        response = self._require_network().post("/activate", payload)
        token = response.get("token") if isinstance(response, dict) else None
        if not isinstance(token, str):
            raise NetworkError("activation response has no entitlement token")
        self._accept_token(token)
        self._mark_entitlement(verified, source="online")
        return self.status()

    def activate_from_key_file(self, tier: str | None = None) -> LicenseStatus:
        """Activate from ``config.LICENSE_KEY_PATH`` (read-only, no writes)."""
        key = read_external_key()
        if key is None:
            raise InvalidLicenseError("no valid license key file is configured")
        return self.activate(key, tier=tier)

    def activate_offline(self, token_path: str | os.PathLike) -> LicenseStatus:
        """Activate from a vendor-signed token file without a network call.

        The token still must carry a valid server signature for this exact
        device; nothing is minted locally.  Because no external entitlement
        service was consulted, ``entitlement_verified`` stays False.
        """
        token = read_external_key(token_path)
        if token is None:
            raise InvalidTokenError("offline entitlement token file is missing "
                                    "or malformed")
        self._accept_token(token)
        self._mark_entitlement(False, source="offline")
        return self.status()

    def start_trial(self, online: bool = False) -> LicenseStatus:
        """Start the 14-day trial once per device identity.

        Default is local (works offline).  ``online=True`` registers the
        trial with the server, which issues a signed trial token; if the
        server is unreachable, the local trial is still started.
        """
        device_id = self.device_id()
        state = self._load()
        trial = state.get("trial")
        if isinstance(trial, dict) and trial.get("device_id") == device_id:
            raise TrialAlreadyUsedError("trial already used on this device")
        if state.get("entitlement"):
            return self.status()
        if online:
            try:
                response = self._require_network().post("/activate", {
                    "license_key": "TRIAL", "device_id": device_id,
                    "tier": "trial", "client": "sentinelface"})
                token = response.get("token") if isinstance(response, dict) else None
                if not isinstance(token, str):
                    raise NetworkError("trial response has no entitlement token")
                self._accept_token(token)
                return self.status()
            except NetworkError as exc:
                logging.info("trial registration unavailable: %s", exc.code)
                state = self._load()
        now = self._now()
        state["trial"] = {"device_id": device_id, "started_at": now,
                          "source": "local"}
        state["last_now"] = now
        self._save(state)
        return self.status()

    def refresh(self) -> LicenseStatus:
        """Ask the server for a renewed token and replace the local one."""
        state = self._load()
        entitlement = state.get("entitlement")
        if not isinstance(entitlement, dict) or not entitlement.get("license_id"):
            raise InvalidLicenseError("no license is activated")
        device_id = self.device_id()
        verified = self._verify_entitlement(None, device_id,
                                            entitlement["license_id"])
        response = self._require_network().post("/renew", {
            "license_id": entitlement["license_id"],
            "device_id": device_id, "client": "sentinelface"})
        token = response.get("token") if isinstance(response, dict) else None
        if not isinstance(token, str):
            raise NetworkError("renewal response has no entitlement token")
        self._accept_token(token)
        self._mark_entitlement(verified, source="online")
        return self.status()

    def renew(self) -> LicenseStatus:
        return self.refresh()

    def deactivate(self, force: bool = False) -> LicenseStatus:
        """Release this device. ``force=True`` clears local state offline."""
        state = self._load()
        entitlement = state.get("entitlement")
        if not isinstance(entitlement, dict):
            return self.status()
        if not force:
            response = self._require_network().post("/deactivate", {
                "license_id": entitlement.get("license_id"),
                "device_id": self.device_id(), "client": "sentinelface"})
            if isinstance(response, dict) and not response.get("ok"):
                raise error_from_code(response.get("error", "network"),
                                      str(response.get("message", "")))
        state["entitlement"] = None
        state["local_token"] = None
        state["entitlement_verified"] = False
        state["activation_source"] = None
        state["last_now"] = self._now()
        self._save(state)
        return self.status()

    def transfer(self, from_device_id: str,
                 license_id: str | None = None) -> LicenseStatus:
        """Claim a license on this device after releasing ``from_device_id``."""
        if not isinstance(from_device_id, str) or not from_device_id:
            raise ValueError("from_device_id is required")
        device_id = self.device_id()
        if device_id == from_device_id:
            raise ValueError("source and destination devices must differ")
        if license_id is None:
            entitlement = self._load().get("entitlement")
            if isinstance(entitlement, dict):
                license_id = entitlement.get("license_id")
        if not license_id:
            raise ValueError("license_id is required for a transfer")
        response = self._require_network().post("/transfer", {
            "license_id": license_id, "from_device_id": from_device_id,
            "device_id": device_id, "client": "sentinelface"})
        token = response.get("token") if isinstance(response, dict) else None
        if not isinstance(token, str):
            raise NetworkError("transfer response has no entitlement token")
        self._accept_token(token)
        return self.status()

    # -- status --------------------------------------------------------------
    def status(self, refresh: bool = False) -> LicenseStatus:
        """Describe current entitlement without ever terminating the app."""
        device_id = self.device_id()
        try:
            state = self._load()
        except StorageError as exc:
            return _status("invalid", device_id, requires_attention=True,
                           reason="state_invalid", message=str(exc))
        now, rolled_back = self._effective_now(state)
        entitlement = state.get("entitlement")
        network_error = None
        if refresh and isinstance(entitlement, dict) and self.network is not None:
            try:
                self.refresh()
                return self.status()
            except LicensingError as exc:
                network_error = exc.code
        result = self._status_from_state(state, device_id, now, rolled_back)
        if network_error:
            object.__setattr__(result, "network_error", network_error)
        return result

    def _status_from_state(self, state: dict, device_id: str, now: int,
                           rolled_back: bool) -> LicenseStatus:
        entitlement = state.get("entitlement")
        trial = state.get("trial")
        trial_on_device = (isinstance(trial, dict)
                           and trial.get("device_id") == device_id)
        trial_available = not trial_on_device
        attention = rolled_back
        reason = "clock_rollback" if rolled_back else "none"

        if isinstance(entitlement, dict) and entitlement.get("token"):
            try:
                claims = verify_token(entitlement["token"], self.public_key_b64,
                                      device_id, now=now, check_expiry=False)
                # Replay is checked when a token is accepted, not when the
                # already-stored entitlement is read back: its nonce is, by
                # design, present in ``seen_nonces``.
            except InvalidTokenError as exc:
                return _status("invalid", device_id, requires_attention=True,
                               reason=exc.code, message=str(exc),
                               license_id=entitlement.get("license_id"),
                               tier=plan_for_tier(entitlement.get("tier")),
                               license_tier=entitlement.get("tier"))
            plan = plan_for_tier(claims.tier)
            local_claims = None
            local_token = state.get("local_token")
            if local_token:
                try:
                    local_claims = verify_local_token(
                        local_token, self._local_secret(create=False),
                        device_id=device_id, now=now, check_expiry=False)
                    expected_proof = hashlib.sha256(
                        claims.token.encode("utf-8")).hexdigest()
                    if (local_claims.plan != plan
                            or local_claims.license_tier != claims.tier
                            or local_claims.license_id != claims.license_id
                            or local_claims.proof != expected_proof):
                        raise InvalidTokenError("local token does not match "
                                                "signed entitlement")
                except (InvalidTokenError, StorageError) as exc:
                    return _status("invalid", device_id,
                                   requires_attention=True, reason=exc.code,
                                   message=f"local entitlement integrity check "
                                           f"failed: {exc}",
                                   license_id=claims.license_id,
                                   tier=plan, license_tier=claims.tier)
            expires_at = claims.expires_at
            days = None
            if expires_at is not None:
                days = max(0, (expires_at - now) // 86400)
            common = dict(tier=plan, plan=plan, license_tier=claims.tier,
                          entitlement_verified=bool(
                              state.get("entitlement_verified")),
                          license_id=claims.license_id,
                          expires_at=expires_at, days_remaining=days,
                          device_id=device_id, trial=claims.tier == "trial")
            if expires_at is None or now < expires_at:
                attention = attention or (
                    expires_at is not None and days is not None and days <= 7)
                return _status("valid", valid=True, can_monitor=True,
                               can_record=True, can_export=True,
                               can_transfer=True, read_only=False,
                               requires_attention=attention,
                               reason=reason if attention else "active",
                               message="license active", **common)
            grace_until = expires_at + self.grace_days * 86400
            if now < grace_until:
                return _status("grace", grace=True, can_monitor=True,
                               can_record=False, can_export=False,
                               can_transfer=False, read_only=True,
                               requires_attention=True,
                               reason="offline_grace",
                               message="license expired; offline grace period "
                                       "active - renew to restore full features",
                               **common)
            return _status("expired", expired=True, requires_attention=True,
                           reason="license_expired", message="license expired",
                           **common)

        if trial_on_device:
            started = trial.get("started_at")
            if isinstance(started, int) and not isinstance(started, bool):
                expires_at = started + self.trial_days * 86400
                if now < expires_at:
                    return _status("trial", trial=True, valid=True,
                                   can_monitor=True, can_record=True,
                                   can_export=True, can_transfer=False,
                                   read_only=False,
                                   requires_attention=attention,
                                   reason=reason if attention else "trial",
                                   message="free trial active",
                                   expires_at=expires_at,
                                   days_remaining=max(0, (expires_at - now) // 86400),
                                   tier=TIER_FREE, plan=TIER_FREE,
                                   license_tier="trial",
                                   entitlement_verified=False,
                                   device_id=device_id)
            return _status("expired", trial=True, expired=True,
                           requires_attention=True, reason="trial_expired",
                           message="free trial has ended",
                           tier=TIER_FREE, plan=TIER_FREE,
                           license_tier="trial", device_id=device_id)
        return _status("unlicensed", trial_available=True,
                       requires_attention=attention,
                       reason=reason if attention else "no_license",
                       message="no license activated",
                       tier=TIER_FREE, plan=TIER_FREE, device_id=device_id)


def check_license(manager: LicensingManager | None = None,
                  **kwargs) -> LicenseStatus:
    """One-shot, non-terminating status check for GUI/CLI/bootstrap code."""
    return (manager if manager is not None
            else LicensingManager(**kwargs)).status()


# --------------------------------------------------------------------------
# Free-tier usage accounting.
#
# Usage is a *product limit*, not a license grant: it never makes an expired or
# invalid entitlement valid. Counters live in a separate, non-secret file next
# to the license state and reset on a new UTC day. Paid plans bypass them.
# --------------------------------------------------------------------------
_USAGE_LOCK = threading.Lock()


def _usage_path(state_path: str | os.PathLike | None = None) -> Path:
    if state_path is not None:
        return Path(state_path).with_name(DEFAULT_USAGE_FILENAME)
    app_dir = getattr(config, "APP_DIR", None) if config is not None else None
    if app_dir:
        return Path(app_dir) / DEFAULT_USAGE_FILENAME
    local_app_data = os.environ.get("LOCALAPPDATA")
    root = Path(local_app_data) if local_app_data else Path.home()
    return root / "SentinelFace" / DEFAULT_USAGE_FILENAME


def _usage_day(timestamp: float | None = None) -> str:
    stamp = time.time() if timestamp is None else timestamp
    return datetime.fromtimestamp(stamp, timezone.utc).strftime("%Y-%m-%d")


def _empty_usage(day: str) -> dict:
    return {"schema": SCHEMA_VERSION, "day": day, "captures": 0, "exports": 0}


def _read_usage(path: Path, day: str) -> dict:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, ValueError, TypeError):
        return _empty_usage(day)
    if not isinstance(payload, dict) or payload.get("day") != day:
        return _empty_usage(day)
    result = _empty_usage(day)
    for key in ("captures", "exports"):
        value = payload.get(key, 0)
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            result[key] = value
    return result


def _write_usage(path: Path, usage: dict) -> None:
    import security  # lazy: licensing stays importable without the app package
    security.atomic_write(
        path, json.dumps(usage, sort_keys=True).encode("utf-8"))


def _status_for_quota(manager: LicensingManager | None,
                      state_path: str | os.PathLike | None) -> LicenseStatus:
    if manager is not None:
        return manager.status()
    if state_path is not None:
        return LicensingManager(state_path=state_path).status()
    return check_license()


def _is_free_status(status: LicenseStatus) -> bool:
    plan = status.plan or status.tier or TIER_FREE
    return plan in (TIER_FREE, "trial")


def usage_counts(state_path: str | os.PathLike | None = None, *,
                 day: str | None = None) -> dict:
    """Return ``{'day', 'captures', 'exports'}`` for today (never raises)."""
    current = day or _usage_day()
    return _read_usage(_usage_path(state_path), current)


def capture_quota(state_path: str | os.PathLike | None = None, *,
                  day: str | None = None) -> tuple[int, int, int]:
    """``(used, daily_limit, remaining)`` captures for the free tier."""
    used = usage_counts(state_path, day=day)["captures"]
    limit = daily_capture_limit()
    return used, limit, max(0, limit - used)


def export_quota(state_path: str | os.PathLike | None = None, *,
                 day: str | None = None) -> tuple[int, int, int]:
    """``(used, daily_limit, remaining)`` exports for the free tier."""
    used = usage_counts(state_path, day=day)["exports"]
    limit = daily_export_limit()
    return used, limit, max(0, limit - used)


def can_capture(manager: LicensingManager | None = None,
                state_path: str | os.PathLike | None = None, *,
                day: str | None = None) -> bool:
    """True when recording is licensed and today's free quota is not spent."""
    try:
        status = _status_for_quota(manager, state_path)
    except Exception:
        return False
    if not getattr(status, "can_record", False):
        return False
    if not _is_free_status(status):
        return True
    return capture_quota(state_path, day=day)[2] > 0


def can_export(manager: LicensingManager | None = None,
               state_path: str | os.PathLike | None = None, *,
               day: str | None = None) -> bool:
    """True when exporting is licensed and today's free quota is not spent."""
    try:
        status = _status_for_quota(manager, state_path)
    except Exception:
        return False
    if not getattr(status, "can_export", False):
        return False
    if not _is_free_status(status):
        return True
    return export_quota(state_path, day=day)[2] > 0


def record_capture(manager: LicensingManager | None = None,
                   state_path: str | os.PathLike | None = None) -> bool:
    """Consume one free capture. Paid plans always succeed when licensed."""
    day = _usage_day()
    with _USAGE_LOCK:
        try:
            status = _status_for_quota(manager, state_path)
        except Exception:
            return False
        if not getattr(status, "can_record", False):
            return False
        if not _is_free_status(status):
            return True
        path = _usage_path(state_path)
        usage = _read_usage(path, day)
        if usage["captures"] >= daily_capture_limit():
            return False
        usage["day"] = day
        usage["captures"] += 1
        try:
            _write_usage(path, usage)
        except (OSError, StorageError):
            return False
        return True


def record_export(manager: LicensingManager | None = None,
                  state_path: str | os.PathLike | None = None) -> bool:
    """Consume one free export. Paid plans always succeed when licensed."""
    day = _usage_day()
    with _USAGE_LOCK:
        try:
            status = _status_for_quota(manager, state_path)
        except Exception:
            return False
        if not getattr(status, "can_export", False):
            return False
        if not _is_free_status(status):
            return True
        path = _usage_path(state_path)
        usage = _read_usage(path, day)
        if usage["exports"] >= daily_export_limit():
            return False
        usage["day"] = day
        usage["exports"] += 1
        try:
            _write_usage(path, usage)
        except (OSError, StorageError):
            return False
        return True


__all__ = [
    "PUBLIC_KEY_B64", "TRIAL_DAYS", "OFFLINE_GRACE_DAYS", "MAX_ACTIVATIONS",
    "TIERS", "TokenClaims", "LicenseStatus", "LicensingManager", "StateStore",
    "HttpNetwork", "CallbackNetwork", "verify_token", "parse_token",
    "join_token", "token_signing_input", "canonical_bytes", "as_timestamp",
    "error_from_code", "LicensingError", "InvalidTokenError",
    "WrongDeviceError", "ReplayError", "ClockSkewError",
    "LicenseExpiredError", "TrialAlreadyUsedError", "ActivationLimitError",
    "InvalidLicenseError", "LicenseInactiveError", "NetworkError",
    "NetworkUnavailableError", "StorageError",
    "TIER_FREE", "TIER_PRO", "LocalSecret", "LocalTokenClaims",
    "EntitlementVerifier", "make_local_payload", "sign_local_token",
    "verify_local_token", "read_external_key", "check_license",
    "configured_public_key_b64", "configured_network",
    "plan_for_tier", "license_key_path", "entitlement_check_url",
    "trial_duration_days", "grace_period_days", "LOCAL_SECRET_BYTES",
    "daily_capture_limit", "daily_export_limit", "DEFAULT_USAGE_FILENAME",
    "usage_counts", "capture_quota", "export_quota", "can_capture",
    "can_export", "record_capture", "record_export",
]
