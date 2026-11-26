"""Reference SentinelFace activation / licensing server (NOT shipped to users).

Only the *public* verifying key goes into the desktop app (``licensing.py``).
This server loads its Ed25519 private signing key from the environment at
startup::

    LICENSE_SIGNING_KEY_B64=<base64 private key> python license_server.py serve

If that variable is missing the server refuses to start (fail closed).  Keys
are generated with ``python license_server.py generate-keys``; that command
prints them to stdout only and writes nothing to disk.

Endpoints (all JSON):
    POST /activate    - activate a key on a device (or start a server trial)
    POST /renew       - issue a fresh token for an already active device
    POST /deactivate  - release a device
    POST /transfer    - move a license from one device to another
    POST /webhooks/stripe - payment webhook -> entitlement grant/revocation
    GET  /health      - liveness + public key fingerprint (never the key)

Run locally for tests with ``allow_http=True`` in the handler factory; the CLI
binds to 127.0.0.1 only.  Production deployments must terminate HTTPS in a
reverse proxy (the desktop client requires https:// by default).
"""

from __future__ import annotations

import argparse
import base64
import binascii
import functools
import hashlib
import json
import logging
import os
import tempfile
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

import licensing

PRIVATE_KEY_ENV = "LICENSE_SIGNING_KEY_B64"
REGISTRY_ENV = "LICENSE_REGISTRY_PATH"
SERVER_DATA_ENV = "LICENSE_SERVER_DATA"
MAX_BODY_BYTES = 65536


class ServerConfigError(RuntimeError):
    """Missing or invalid server-side configuration."""


class RegistryError(RuntimeError):
    """Corrupt or unwritable license registry."""


# ---------------------------------------------------------------- key handling
def generate_keypair() -> tuple[str, str]:
    """Return (public_b64, private_b64); the private half is never stored."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    private = Ed25519PrivateKey.generate()
    public_der = private.public_key().public_bytes(
        serialization.Encoding.DER,
        serialization.PublicFormat.SubjectPublicKeyInfo)
    private_bytes = private.private_bytes(
        serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
        serialization.NoEncryption())
    return (base64.b64encode(public_der).decode("ascii"),
            base64.b64encode(private_bytes).decode("ascii"))


def load_signing_key(encoded: str | None = None,
                     env_var: str = PRIVATE_KEY_ENV):
    """Load the Ed25519 private key from env (raw 32 bytes or PEM base64)."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    if encoded is None:
        encoded = os.environ.get(env_var)
    if not encoded or not str(encoded).strip():
        raise ServerConfigError(
            f"{env_var} is required; generate a keypair with "
            "'python license_server.py generate-keys'")
    try:
        raw = base64.b64decode("".join(str(encoded).split()), validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ServerConfigError("signing key is not valid base64") from exc
    try:
        if len(raw) == 32:
            key = Ed25519PrivateKey.from_private_bytes(raw)
        else:
            key = serialization.load_pem_private_key(raw, password=None)
    except Exception as exc:
        raise ServerConfigError("signing key is not a valid Ed25519 key") from exc
    if not isinstance(key, Ed25519PrivateKey):
        raise ServerConfigError("signing key must be Ed25519")
    return key


def sign_token(payload: dict, private_key) -> str:
    """Sign a canonical payload with the server's Ed25519 private key."""
    body = dict(payload)
    body["v"] = licensing.TOKEN_VERSION
    part = licensing.token_signing_input(body)
    # The client verifies over the decoded canonical bytes, so sign exactly
    # those bytes (not their base64url representation).
    signature = private_key.sign(licensing.b64url_decode(part))
    return licensing.join_token(part, signature)


def _issuer_payload(license_id: str, tier: str, device_id: str,
                    issued_at: int, expires_at: int | None) -> dict:
    if tier not in licensing.TIERS:
        raise RegistryError(f"unknown tier: {tier}")
    return {"license_id": license_id, "tier": tier, "device_id": device_id,
            "issued_at": int(issued_at), "expires_at": (
                None if expires_at is None else int(expires_at)),
            "nonce": uuid.uuid4().hex}


# ------------------------------------------------------------------- registry
class LicenseRegistry:
    """Thread-safe JSON registry of licenses, devices and used trials.

    This is a reference implementation: a real deployment should back it
    with a transactional database.  All mutations are atomic and validated;
    corrupt state makes the server fail closed.
    """

    def __init__(self, path: str | os.PathLike):
        self.path = Path(path)
        self._lock = threading.RLock()
        self.data = self._load()

    def _load(self) -> dict:
        if not self.path.exists():
            return {"schema": 1, "licenses": {}, "trials": {}}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if data.get("schema") != 1:
                raise RegistryError("unsupported registry schema")
            for key in ("licenses", "trials"):
                if not isinstance(data.get(key), dict):
                    raise RegistryError(f"registry field '{key}' must be an object")
            return data
        except (ValueError, UnicodeDecodeError, OSError) as exc:
            raise RegistryError(f"cannot read license registry: {exc}") from exc

    def _write(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        raw = json.dumps(self.data, sort_keys=True, separators=(",", ":"),
                         ensure_ascii=True).encode("utf-8")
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
            try:
                os.chmod(self.path, 0o600)     # POSIX best effort
            except OSError:
                pass
        except OSError as exc:
            raise RegistryError(f"cannot write license registry: {exc}") from exc
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    @staticmethod
    def _now_ts(now) -> int:
        return licensing.as_timestamp(now)

    # -- provisioning (called by owner / payments webhook) ------------------
    def grant(self, license_id: str, tier: str, expires_at: int | None = None,
              max_devices: int = licensing.MAX_ACTIVATIONS) -> dict:
        if not isinstance(license_id, str) or not license_id.strip():
            raise RegistryError("license_id is required")
        if tier not in licensing.TIERS or tier == "trial":
            raise RegistryError(f"cannot provision tier: {tier}")
        with self._lock:
            record = self.data["licenses"].setdefault(
                license_id, {"devices": [], "status": "active"})
            record.update(tier=tier, expires_at=(
                None if expires_at is None else int(expires_at)),
                max_devices=int(max_devices), status="active")
            self._write()
            return dict(record)

    def revoke(self, license_id: str) -> None:
        with self._lock:
            record = self.data["licenses"].get(license_id)
            if record is None:
                raise licensing.InvalidLicenseError("unknown license")
            record["status"] = "revoked"
            self._write()

    def get(self, license_id: str) -> dict | None:
        with self._lock:
            record = self.data["licenses"].get(license_id)
            return None if record is None else dict(record)

    # -- device operations ---------------------------------------------------
    def activate(self, license_key: str, device_id: str,
                 tier: str | None = None, now=None) -> dict:
        now_ts = self._now_ts(now)
        if not isinstance(device_id, str) or not device_id:
            raise RegistryError("device_id is required")
        with self._lock:
            if str(license_key).strip().upper() == "TRIAL" or tier == "trial":
                existing = self.data["trials"].get(device_id)
                if existing is not None:
                    raise licensing.TrialAlreadyUsedError(
                        "trial already used on this device identity")
                trial_id = "TRIAL-" + hashlib.sha256(
                    device_id.encode("utf-8")).hexdigest()[:12].upper()
                self.data["trials"][device_id] = {
                    "license_id": trial_id, "started_at": now_ts,
                    "expires_at": now_ts + licensing.TRIAL_DAYS * 86400}
                self._write()
                return _issuer_payload(trial_id, "trial", device_id, now_ts,
                                       now_ts + licensing.TRIAL_DAYS * 86400)

            record = self.data["licenses"].get(license_key)
            if record is None:
                raise licensing.InvalidLicenseError("unknown license key")
            if record.get("status") != "active":
                raise licensing.LicenseInactiveError("license is not active")
            expires_at = record.get("expires_at")
            if isinstance(expires_at, int) and now_ts >= expires_at:
                raise licensing.LicenseExpiredError("license has expired")
            devices = record.setdefault("devices", [])
            if device_id not in devices:
                limit = int(record.get("max_devices", licensing.MAX_ACTIVATIONS))
                if len(devices) >= limit:
                    raise licensing.ActivationLimitError(
                        f"activation limit reached ({limit} devices)")
                devices.append(device_id)
                self._write()
            return _issuer_payload(license_key, record["tier"], device_id,
                                   now_ts, expires_at)

    def renew(self, license_id: str, device_id: str, now=None) -> dict:
        now_ts = self._now_ts(now)
        with self._lock:
            record = self.data["licenses"].get(license_id)
            if record is None:
                raise licensing.InvalidLicenseError("unknown license key")
            if record.get("status") != "active":
                raise licensing.LicenseInactiveError("license is not active")
            if device_id not in record.get("devices", []):
                raise licensing.LicenseInactiveError("device is not activated")
            expires_at = record.get("expires_at")
            if isinstance(expires_at, int) and now_ts >= expires_at:
                raise licensing.LicenseExpiredError("license has expired")
            return _issuer_payload(license_id, record["tier"], device_id,
                                   now_ts, expires_at)

    def deactivate(self, license_id: str, device_id: str) -> None:
        with self._lock:
            record = self.data["licenses"].get(license_id)
            if record is None:
                raise licensing.InvalidLicenseError("unknown license key")
            devices = record.get("devices", [])
            if device_id in devices:
                devices.remove(device_id)
                self._write()

    def transfer(self, license_id: str, from_device_id: str,
                 to_device_id: str, now=None) -> dict:
        now_ts = self._now_ts(now)
        if from_device_id == to_device_id:
            raise RegistryError("source and destination devices must differ")
        with self._lock:
            record = self.data["licenses"].get(license_id)
            if record is None:
                raise licensing.InvalidLicenseError("unknown license key")
            if record.get("status") != "active":
                raise licensing.LicenseInactiveError("license is not active")
            devices = record.get("devices", [])
            if from_device_id not in devices:
                raise licensing.LicenseInactiveError("source device is not active")
            expires_at = record.get("expires_at")
            if isinstance(expires_at, int) and now_ts >= expires_at:
                raise licensing.LicenseExpiredError("license has expired")
            other = [d for d in devices if d != from_device_id]
            if to_device_id in other:
                raise licensing.ActivationLimitError("device is already activated")
            limit = int(record.get("max_devices", licensing.MAX_ACTIVATIONS))
            if len(other) >= limit:
                raise licensing.ActivationLimitError(
                    f"activation limit reached ({limit} devices)")
            devices.remove(from_device_id)
            devices.append(to_device_id)
            self._write()
            return _issuer_payload(license_id, record["tier"], to_device_id,
                                   now_ts, expires_at)


# ---------------------------------------------------------------- HTTP layer
_STATUS_CODES = {
    "activation_limit": 409, "invalid_license": 403, "license_inactive": 403,
    "license_expired": 403, "trial_used": 403, "wrong_device": 403,
    "invalid_token": 401, "replay": 401, "clock_skew": 401,
    "network_unavailable": 503, "network": 503, "storage": 500,
}


class LicenseRequestHandler(BaseHTTPRequestHandler):
    """Small JSON API; all state lives in the injected registry."""

    registry: LicenseRegistry
    private_key: object
    payment_provider: object = None

    def log_message(self, fmt: str, *args) -> None:
        logging.info("%s %s", self.command, urlparse(self.path).path)

    def _read_body(self) -> bytes:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError as exc:
            raise RegistryError("invalid Content-Length") from exc
        if length <= 0 or length > MAX_BODY_BYTES:
            raise RegistryError("invalid request body size")
        raw = self.rfile.read(length)
        if len(raw) != length:
            raise RegistryError("truncated request body")
        return raw

    def _json(self, status: int, payload: dict) -> None:
        raw = json.dumps(payload, separators=(",", ":"),
                         ensure_ascii=True).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _field(self, body: dict, name: str) -> str:
        value = body.get(name)
        if not isinstance(value, str) or not value.strip():
            raise RegistryError(f"'{name}' must be a non-empty string")
        return value.strip()

    def do_POST(self) -> None:                     # noqa: N802 (stdlib API)
        path = urlparse(self.path).path
        try:
            raw = self._read_body()
            if path == "/webhooks/stripe":
                self._handle_webhook(raw)
                return
            try:
                body = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, ValueError) as exc:
                raise RegistryError("request body is not valid JSON") from exc
            if not isinstance(body, dict):
                raise RegistryError("request body must be an object")

            if path == "/activate":
                payload = self.registry.activate(
                    self._field(body, "license_key"),
                    self._field(body, "device_id"),
                    tier=body.get("tier"), now=time.time())
                self._json(200, self._token_response(
                    sign_token(payload, self.private_key)))
            elif path == "/renew":
                payload = self.registry.renew(
                    self._field(body, "license_id"),
                    self._field(body, "device_id"), now=time.time())
                self._json(200, self._token_response(
                    sign_token(payload, self.private_key)))
            elif path == "/deactivate":
                self.registry.deactivate(self._field(body, "license_id"),
                                         self._field(body, "device_id"))
                self._json(200, {"ok": True})
            elif path == "/transfer":
                payload = self.registry.transfer(
                    self._field(body, "license_id"),
                    self._field(body, "from_device_id"),
                    self._field(body, "device_id"), now=time.time())
                self._json(200, self._token_response(
                    sign_token(payload, self.private_key)))
            else:
                self._json(404, {"ok": False, "error": "not_found",
                                 "message": "unknown endpoint"})
        except licensing.LicensingError as exc:
            status = _STATUS_CODES.get(exc.code, 400)
            self._json(status, {"ok": False, "error": exc.code,
                                "message": str(exc)})
        except RegistryError as exc:
            self._json(400, {"ok": False, "error": "bad_request",
                             "message": str(exc)})
        except Exception as exc:                  # never leak a stack trace
            logging.exception("license server request failed")
            self._json(500, {"ok": False, "error": "server_error",
                             "message": str(exc)})

    def _token_response(self, token: str) -> dict:
        payload_bytes = licensing.parse_token(token)[1]
        payload = json.loads(payload_bytes.decode("utf-8"))
        return {"ok": True, "token": token,
                "license_id": payload["license_id"], "tier": payload["tier"],
                "expires_at": payload["expires_at"]}

    def _handle_webhook(self, raw: bytes) -> None:
        if self.payment_provider is None:
            self._json(404, {"ok": False, "error": "not_found",
                             "message": "payment webhooks are not configured"})
            return
        event = self.payment_provider.verify_webhook(
            raw, self.headers.get("Stripe-Signature", ""))
        entitlement = self.payment_provider.map_webhook_event(event)
        action = getattr(entitlement, "action", "ignore")
        if action == "grant":
            self.registry.grant(entitlement.license_id, entitlement.tier,
                                entitlement.expires_at,
                                entitlement.max_devices)
        elif action == "revoke":
            self.registry.revoke(entitlement.license_id)
        self._json(200, {"ok": True, "action": action,
                         "license_id": getattr(entitlement, "license_id", None)})

    def do_GET(self) -> None:                      # noqa: N802 (stdlib API)
        path = urlparse(self.path).path
        if path == "/health":
            from cryptography.hazmat.primitives import serialization
            public_der = self.private_key.public_key().public_bytes(
                serialization.Encoding.DER,
                serialization.PublicFormat.SubjectPublicKeyInfo)
            self._json(200, {"ok": True, "service": "sentinelface-license",
                             "public_key_b64": base64.b64encode(
                                 public_der).decode("ascii"),
                             "public_key_fingerprint": hashlib.sha256(
                                 public_der).hexdigest(),
                             "webhooks_enabled": self.payment_provider is not None})
        else:
            self._json(404, {"ok": False, "error": "not_found"})


def default_registry_path() -> Path:
    override = os.environ.get(REGISTRY_ENV)
    if override:
        return Path(override)
    root = Path(os.environ.get(SERVER_DATA_ENV,
                               str(Path.home() / ".sentinelface-license-server")))
    return root / "registry.json"


def build_server(host: str = "127.0.0.1", port: int = 8765, *,
                 private_key=None, registry: LicenseRegistry | None = None,
                 payment_provider=None) -> ThreadingHTTPServer:
    instance_registry = registry or LicenseRegistry(default_registry_path())
    instance_key = private_key
    instance_provider = payment_provider

    class ConfiguredHandler(LicenseRequestHandler):
        registry = instance_registry
        private_key = instance_key
        payment_provider = instance_provider

    return ThreadingHTTPServer((host, int(port)), ConfiguredHandler)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("generate-keys",
                        help="print a NEW Ed25519 keypair (writes nothing)")
    serve = commands.add_parser("serve", help="run the activation server")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8765)
    serve.add_argument("--registry", default=None,
                       help="registry JSON path (env LICENSE_REGISTRY_PATH)")
    serve.add_argument("--no-webhooks", action="store_true",
                       help="disable payment webhook endpoint")
    args = parser.parse_args(argv)

    if args.command == "generate-keys":
        public_b64, private_b64 = generate_keypair()
        print("Generated a NEW Ed25519 keypair. The private key is printed "
              "ONCE below:", file=__import__("sys").stderr)
        print("Store it in your server's secret store as "
              f"{PRIVATE_KEY_ENV}; never commit it.", file=__import__("sys").stderr)
        print(f"PUBLIC_KEY_B64={public_b64}")
        print(f"{PRIVATE_KEY_ENV}={private_b64}")
        return 0

    try:
        private_key = load_signing_key()
        registry = LicenseRegistry(args.registry or default_registry_path())
    except (ServerConfigError, RegistryError) as exc:
        print(f"license server configuration error: {exc}", file=__import__("sys").stderr)
        return 2

    provider = None
    if not args.no_webhooks:
        try:
            import payments
            provider = payments.provider_from_env()
        except Exception as exc:
            logging.warning("payment webhooks disabled: %s", exc)
    server = build_server(args.host, args.port, private_key=private_key,
                          registry=registry, payment_provider=provider)
    print(f"license server on http://{args.host}:{args.port} "
          "(put HTTPS in front of it in production)", file=__import__("sys").stderr)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
