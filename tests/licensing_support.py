"""Deterministic test adapters for SentinelFace licensing/payments.

Nothing here touches real DPAPI, the network, a payment processor, or a
cryptographic signing key.  Import this module from tests and combine the
adapters with ``unittest.mock.patch`` / pytest monkeypatch as needed.

Examples
--------
    clock = mutable_clock(1_700_000_000)
    net = TestNetwork({"/activate": {"ok": True, "token": token}})
    with use_test_security():
        manager = licensing.LicensingManager(
            "fake-verifier", state_path=tmp_path / "license.json",
            clock=clock, network=net, device_id="test-device")
        assert manager.status().state == "unlicensed"
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import os
import threading
import uuid
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path

import licensing

NOW_DEFAULT = 1_700_000_000


# ------------------------------------------------------------- fake security
class TestCryptoProvider:
    """Reversible 'sealing' faker with the security-module API.

    The blob is clearly marked (``SFTESTSEALED:``) so tests can assert that
    sealed state was written instead of plaintext.  Tampering with the blob
    raises, mirroring the real integrity check.
    """

    MAGIC = b"SFTESTSEALED:"
    KEY = b"sentinelface-test-only-sealing-key"

    def seal(self, plaintext: bytes) -> bytes:
        body = bytes(plaintext)
        return self.MAGIC + base64.b64encode(
            hmac.digest(self.KEY, body, hashlib.sha256) + body)

    def unseal(self, blob: bytes) -> bytes:
        raw = bytes(blob)
        if not self.is_sealed(raw):
            raise ValueError("blob is not test-sealed")
        try:
            sealed = base64.b64decode(raw[len(self.MAGIC):], validate=True)
        except binascii.Error as exc:
            raise ValueError("test-sealed blob is corrupt") from exc
        if len(sealed) < 32 or not hmac.compare_digest(
                sealed[:32], hmac.digest(self.KEY, sealed[32:], hashlib.sha256)):
            raise ValueError("test-sealed blob failed integrity check")
        return sealed[32:]

    # security module aliases
    open_payload = unseal

    def is_sealed(self, blob: bytes) -> bool:
        return bytes(blob).startswith(self.MAGIC)

    def write_payload(self, path: str | os.PathLike, plaintext: bytes) -> None:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(self.seal(plaintext))

    def read_payload(self, path: str | os.PathLike) -> bytes:
        return self.unseal(Path(path).read_bytes())


@contextmanager
def use_test_security(provider: TestCryptoProvider | None = None):
    """Patch ``licensing.security`` with the fake provider for a test block."""
    from unittest.mock import patch
    with patch.object(licensing, "security", provider or TestCryptoProvider()):
        yield


class InMemoryStateStore:
    """Drop-in replacement for licensing.StateStore with no disk I/O."""

    def __init__(self, state: dict | None = None):
        self.state = deepcopy(state) if state is not None else None

    def read(self) -> dict | None:
        return deepcopy(self.state) if self.state is not None else None

    def write(self, state: dict) -> None:
        self.state = deepcopy(state)


# ---------------------------------------------------------------- fake clock
def fixed_clock(value):
    """Return a callable that always reports ``value``."""
    stamp = licensing.as_timestamp(value)

    def clock():
        return stamp
    return clock


class MutableClock:
    """Callable clock whose time tests can set or advance explicitly."""

    def __init__(self, value):
        self.value = licensing.as_timestamp(value)

    def __call__(self) -> int:
        return self.value

    def set(self, value) -> None:
        self.value = licensing.as_timestamp(value)

    def advance(self, seconds: int) -> None:
        self.value += int(seconds)


def mutable_clock(value) -> MutableClock:
    return MutableClock(value)


# ------------------------------------------------------------ fake signatures
class FakeSigningKey:
    """Deterministic 64-byte 'signature' (HMAC-SHA512 with a fixed seed)."""

    def __init__(self, seed: str = "sentinelface-test-seed"):
        self.seed = seed

    def sign(self, data: bytes) -> bytes:
        return hmac.new(f"{self.seed}|".encode("utf-8"), bytes(data),
                        hashlib.sha512).digest()

    @property
    def public_key_b64(self) -> str:
        return "fake:" + base64.b64encode(self.seed.encode("utf-8")).decode()


class FakeVerifier:
    """Patched replacement for licensing._public_key (pair of FakeSigningKey).

    When a delegate is supplied (a real key loaded from a base64 public key),
    tokens it verifies are accepted too - handy for tests that exercise a real
    in-process license server alongside fake-signed tokens.
    """

    def __init__(self, seed: str = "sentinelface-test-seed", delegate=None):
        self.key = FakeSigningKey(seed)
        self.delegate = delegate

    def verify(self, signature: bytes, data: bytes) -> None:
        from cryptography.exceptions import InvalidSignature
        if hmac.compare_digest(self.key.sign(data), bytes(signature)):
            return
        if self.delegate is not None:
            return self.delegate.verify(signature, data)
        raise InvalidSignature()


@contextmanager
def use_fake_verifier(seed: str = "sentinelface-test-seed"):
    """Patch token signature verification to the deterministic fake pair."""
    from unittest.mock import patch
    fake = FakeVerifier(seed)
    original = licensing._public_key

    def resolve(key_b64):
        if key_b64 == "fake-verifier" or str(key_b64).startswith("fake:"):
            return fake
        return FakeVerifier(seed, delegate=original(key_b64))

    with patch.object(licensing, "_public_key", new=resolve):
        yield fake


def make_signed_token(license_id: str = "LICENSE-1", tier: str = "monthly",
                      device_id: str = "test-device", issued_at: int = NOW_DEFAULT,
                      expires_at: int | None = None,
                      nonce: str | None = None,
                      signer: FakeSigningKey | None = None,
                      version: int = licensing.TOKEN_VERSION) -> str:
    """Build a token with the fake signer (use with ``use_fake_verifier``)."""
    payload = {"v": version, "license_id": license_id, "tier": tier,
               "device_id": device_id, "issued_at": int(issued_at),
               "expires_at": (None if expires_at is None else int(expires_at)),
               "nonce": nonce or uuid.uuid4().hex}
    part = licensing.token_signing_input(payload)
    key = signer or FakeSigningKey()
    return licensing.join_token(part, key.sign(licensing.b64url_decode(part)))


# --------------------------------------------------------------- fake network
class TestNetwork:
    """Routes ``post(path, payload)`` through a dict, callable or canned error."""

    def __init__(self, routes: dict | None = None):
        self.routes = dict(routes or {})
        self.log: list[tuple[str, dict]] = []
        self._lock = threading.RLock()

    def register(self, path: str, response) -> None:
        self.routes[path] = response

    def post(self, path: str, payload: dict) -> dict:
        with self._lock:
            self.log.append((path, deepcopy(payload)))
            route = self.routes.get(path)
        if isinstance(route, Exception):
            raise route
        if callable(route):
            return route(path, payload)
        if isinstance(route, dict):
            return deepcopy(route)
        raise licensing.NetworkUnavailableError(f"no test route for {path}")

    def calls(self, path: str | None = None) -> list[tuple[str, dict]]:
        if path is None:
            return list(self.log)
        return [(p, body) for p, body in self.log if p == path]


class ScriptedNetwork(TestNetwork):
    """Returns queued responses in order; useful for renew/retry sequences."""

    def __init__(self, responses: list[dict | Exception]):
        super().__init__()
        self.responses = list(responses)

    def post(self, path: str, payload: dict) -> dict:
        with self._lock:
            self.log.append((path, deepcopy(payload)))
            if not self.responses:
                raise AssertionError(f"unexpected network call: {path}")
            response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return deepcopy(response)


# --------------------------------------------------------- webhook test tools
def signed_webhook(event: dict, secret: str = "webhook-test-secret",
                   timestamp: int = 1_700_000_000) -> tuple[bytes, str]:
    """Return (raw_body, header) accepted by PaymentProvider.verify_webhook."""
    raw = json.dumps(event, separators=(",", ":")).encode("utf-8")
    signature = hmac.new(secret.encode("utf-8"),
                         str(timestamp).encode("ascii") + b"." + raw,
                         hashlib.sha256).hexdigest()
    return raw, f"t={timestamp},v1={signature}"


__all__ = [
    "TestCryptoProvider", "use_test_security", "InMemoryStateStore",
    "fixed_clock", "mutable_clock", "MutableClock", "FakeSigningKey",
    "FakeVerifier", "use_fake_verifier", "make_signed_token", "TestNetwork",
    "ScriptedNetwork", "signed_webhook",
]
