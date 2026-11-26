"""Payment-provider adapters: checkout links + signed webhook -> entitlement.

The desktop app never handles card data.  It asks the owner's backend for a
checkout URL via :meth:`PaymentProvider.create_checkout_session`, and the
backend/activation server receives a signed webhook which this module maps
to an entitlement change.  Webhook signatures are verified with HMAC-SHA256
and a timestamp tolerance, so forged or replayed events are rejected.

This module is import-safe without the ``stripe`` SDK installed: webhook
verification uses only the standard library.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time
import uuid
from dataclasses import dataclass
from typing import Any, Callable

import licensing

WEBHOOK_TOLERANCE_SECONDS = 300


class PaymentConfigError(RuntimeError):
    """Missing or invalid payment configuration."""


class WebhookVerificationError(RuntimeError):
    """Signature missing, stale, or invalid - event must be ignored."""


@dataclass(frozen=True)
class Plan:
    key: str
    tier: str
    label: str
    duration_days: int | None          # None = lifetime
    price_id_env: str                  # env var holding the provider price id


PLANS = {
    "monthly": Plan("monthly", "monthly", "SentinelFace Monthly", 30,
                    "STRIPE_PRICE_MONTHLY"),
    "annual": Plan("annual", "annual", "SentinelFace Annual", 365,
                   "STRIPE_PRICE_ANNUAL"),
    "lifetime": Plan("lifetime", "lifetime", "SentinelFace Lifetime", None,
                     "STRIPE_PRICE_LIFETIME"),
}


@dataclass(frozen=True)
class EntitlementChange:
    """Result of mapping a verified webhook event."""

    action: str                        # grant|revoke|ignore
    license_id: str | None = None
    tier: str | None = None
    expires_at: int | None = None
    max_devices: int = licensing.MAX_ACTIVATIONS


def plan_for(plan_key: str | None) -> Plan | None:
    if not isinstance(plan_key, str):
        return None
    return PLANS.get(plan_key.strip().lower())


class PaymentProvider:
    """Base class with HMAC webhook verification and checkout plumbing."""

    name = "generic"
    webhook_header = "X-Payment-Signature"

    def __init__(self, webhook_secret: str, *, checkout_url: str | None = None,
                 api_key: str | None = None,
                 tolerance_seconds: int = WEBHOOK_TOLERANCE_SECONDS,
                 clock: Callable[[], float] | None = None):
        if not isinstance(webhook_secret, str) or not webhook_secret:
            raise PaymentConfigError(f"{self.name}: webhook secret is required")
        self.webhook_secret = webhook_secret
        self.checkout_url = checkout_url
        self.api_key = api_key
        self.tolerance_seconds = int(tolerance_seconds)
        self.clock = clock or time.time

    def verify_webhook(self, payload: bytes, signature_header: str) -> dict:
        """Verify ``t=<unix>,v1=<hex>`` signatures; return the event object."""
        if isinstance(payload, str):
            payload = payload.encode("utf-8")
        if not isinstance(payload, bytes) or not payload:
            raise WebhookVerificationError("empty webhook payload")
        timestamp = None
        signatures: list[str] = []
        for part in str(signature_header or "").split(","):
            key, sep, value = part.strip().partition("=")
            if not sep:
                continue
            if key == "t":
                timestamp = value
            elif key == "v1":
                signatures.append(value)
        if not timestamp or not timestamp.isdigit() or not signatures:
            raise WebhookVerificationError("missing webhook signature header")
        age = abs(self.clock() - int(timestamp))
        if age > self.tolerance_seconds:
            raise WebhookVerificationError("webhook timestamp is outside tolerance")
        signed = timestamp.encode("ascii") + b"." + payload
        expected = hmac.new(self.webhook_secret.encode("utf-8"), signed,
                            hashlib.sha256).hexdigest()
        if not any(hmac.compare_digest(expected, value) for value in signatures):
            raise WebhookVerificationError("webhook signature does not verify")
        try:
            event = json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise WebhookVerificationError("webhook payload is not JSON") from exc
        if not isinstance(event, dict):
            raise WebhookVerificationError("webhook payload must be an object")
        return event

    def map_webhook_event(self, event: dict) -> EntitlementChange:
        raise NotImplementedError

    def create_checkout_session(self, plan_key: str, license_id: str, *,
                                success_url: str, cancel_url: str) -> str:
        """Ask the backend for a hosted checkout URL (never handles cards)."""
        plan = plan_for(plan_key)
        if plan is None:
            raise PaymentConfigError(f"unknown plan: {plan_key}")
        if not isinstance(license_id, str) or not license_id.strip():
            raise PaymentConfigError("license_id is required for checkout")
        if not self.checkout_url:
            raise PaymentConfigError(
                "checkout backend is not configured; set PAYMENTS_CHECKOUT_URL")
        from urllib import request, error
        body = {"provider": self.name, "plan": plan.key,
                "license_id": license_id.strip(), "success_url": success_url,
                "cancel_url": cancel_url, "idempotency_key": uuid.uuid4().hex}
        headers = {"Content-Type": "application/json",
                   "Accept": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        req = request.Request(self.checkout_url, data=json.dumps(body).encode(),
                              headers=headers, method="POST")
        try:
            with request.urlopen(req, timeout=15) as response:
                result = json.loads(response.read(65536).decode("utf-8"))
        except (error.URLError, OSError, ValueError, UnicodeDecodeError) as exc:
            raise PaymentConfigError(f"checkout request failed: {exc}") from exc
        url = result.get("url") if isinstance(result, dict) else None
        if not isinstance(url, str) or not url.startswith("https://"):
            raise PaymentConfigError("checkout backend returned no HTTPS URL")
        return url


def _metadata(obj: dict) -> dict:
    value = obj.get("metadata")
    return value if isinstance(value, dict) else {}


def _license_id(obj: dict) -> str | None:
    metadata = _metadata(obj)
    for key in ("license_id", "licenseId"):
        value = metadata.get(key) or obj.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    value = metadata.get("client_reference_id") or obj.get("client_reference_id")
    return value.strip() if isinstance(value, str) and value.strip() else None


def _plan_key(obj: dict) -> str | None:
    metadata = _metadata(obj)
    for key in ("plan", "plan_key", "planKey"):
        value = metadata.get(key) or obj.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip().lower()
    return None


def _tier_for(obj: dict) -> str | None:
    metadata = _metadata(obj)
    tier = metadata.get("tier")
    if isinstance(tier, str) and tier.strip().lower() in licensing.TIERS \
            and tier.strip().lower() != "trial":
        return tier.strip().lower()
    plan = plan_for(_plan_key(obj))
    if plan is not None:
        return plan.tier
    price_id = metadata.get("price_id") or obj.get("price_id")
    if isinstance(price_id, str):
        for candidate in PLANS.values():
            configured = os.environ.get(candidate.price_id_env)
            if configured and configured == price_id:
                return candidate.tier
    return None


def _expires_at(obj: dict, tier: str | None, now: int) -> int | None:
    metadata = _metadata(obj)
    raw = metadata.get("expires_at", obj.get("expires_at"))
    if isinstance(raw, int) and not isinstance(raw, bool):
        return raw
    if isinstance(raw, str) and raw.isdigit():
        return int(raw)
    plan = plan_for(_plan_key(obj))
    if plan is None and tier is not None:
        for candidate in PLANS.values():
            if candidate.tier == tier:
                plan = candidate               # lifetime -> no expiry
                break
    if plan is not None and plan.duration_days is not None:
        return now + plan.duration_days * 86400
    return None


class StripeProvider(PaymentProvider):
    """Stripe-style signed webhooks and hosted checkout links."""

    name = "stripe"
    webhook_header = "Stripe-Signature"

    def _now(self) -> int:
        return licensing.as_timestamp(self.clock())

    def _grant(self, obj: dict) -> EntitlementChange:
        license_id = _license_id(obj)
        tier = _tier_for(obj)
        if not license_id or tier is None:
            return EntitlementChange("ignore")
        return EntitlementChange("grant", license_id=license_id, tier=tier,
                                 expires_at=_expires_at(obj, tier, self._now()))

    def map_webhook_event(self, event: dict) -> EntitlementChange:
        event_type = str(event.get("type", ""))
        data = event.get("data")
        obj = data.get("object", {}) if isinstance(data, dict) else {}
        if not isinstance(obj, dict):
            obj = {}
        if event_type in ("checkout.session.completed",
                          "invoice.payment_succeeded"):
            return self._grant(obj)
        if event_type in ("customer.subscription.deleted",
                          "checkout.session.expired",
                          "invoice.payment_failed"):
            license_id = _license_id(obj)
            return EntitlementChange("revoke" if license_id else "ignore",
                                     license_id=license_id)
        return EntitlementChange("ignore")


class RegionalProvider(PaymentProvider):
    """Regional processor with the same signed-envelope format."""

    name = "regional"
    webhook_header = "X-Regional-Signature"

    def _now(self) -> int:
        return licensing.as_timestamp(self.clock())

    def map_webhook_event(self, event: dict) -> EntitlementChange:
        event_type = str(event.get("type", ""))
        if event_type in ("payment.succeeded", "subscription.created"):
            license_id = _license_id(event)
            tier = _tier_for(event)
            if not license_id or tier is None:
                return EntitlementChange("ignore")
            return EntitlementChange(
                "grant", license_id=license_id, tier=tier,
                expires_at=_expires_at(event, tier, self._now()))
        if event_type in ("subscription.cancelled", "payment.failed",
                          "subscription.deleted"):
            license_id = _license_id(event)
            return EntitlementChange("revoke" if license_id else "ignore",
                                     license_id=license_id)
        return EntitlementChange("ignore")


def provider_from_env(env: dict | None = None):
    """Build the configured provider, failing closed on bad configuration."""
    env = env if env is not None else os.environ
    name = str(env.get("PAYMENT_PROVIDER", "stripe")).strip().lower()
    secret = (env.get(f"{name.upper()}_WEBHOOK_SECRET")
              or env.get("PAYMENTS_WEBHOOK_SECRET") or "")
    kwargs = dict(webhook_secret=secret,
                  checkout_url=env.get("PAYMENTS_CHECKOUT_URL"),
                  api_key=env.get("PAYMENTS_API_KEY"))
    if name == "stripe":
        return StripeProvider(**kwargs)
    if name == "regional":
        return RegionalProvider(**kwargs)
    raise PaymentConfigError(f"unknown payment provider: {name}")


__all__ = [
    "PLANS", "Plan", "EntitlementChange", "PaymentProvider", "StripeProvider",
    "RegionalProvider", "provider_from_env", "plan_for",
    "PaymentConfigError", "WebhookVerificationError",
]
