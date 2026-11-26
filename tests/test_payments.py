"""Tests for payment webhook verification and entitlement mapping."""

from __future__ import annotations

import os
import time
import unittest
from unittest.mock import patch

import license_server
import licensing
import payments
from tests.licensing_support import (MutableClock, TestCryptoProvider,
                                     TestNetwork, signed_webhook)

SECRET = "webhook-test-secret"
NOW = 1_700_000_000


def stripe_event(event_type="checkout.session.completed", **metadata):
    return {"id": "evt_test", "type": event_type,
            "data": {"object": {"id": "cs_test",
                                "client_reference_id": metadata.pop(
                                    "client_reference_id", "LICENSE-1"),
                                "metadata": metadata}}}


class WebhookVerificationTests(unittest.TestCase):
    def setUp(self):
        self.provider = payments.StripeProvider(
            SECRET, clock=MutableClock(NOW))

    def test_valid_signature_is_accepted(self):
        raw, header = signed_webhook(stripe_event(tier="monthly"), SECRET, NOW)
        event = self.provider.verify_webhook(raw, header)
        self.assertEqual(event["type"], "checkout.session.completed")

    def test_bad_and_stale_signatures_are_rejected(self):
        raw, header = signed_webhook(stripe_event(tier="monthly"), SECRET, NOW)
        with self.assertRaises(payments.WebhookVerificationError):
            self.provider.verify_webhook(raw, header.replace("v1=", "v1=0"))
        with self.assertRaises(payments.WebhookVerificationError):
            self.provider.verify_webhook(raw, "")
        _, stale = signed_webhook(stripe_event(), SECRET, NOW - 10_000)
        with self.assertRaises(payments.WebhookVerificationError):
            self.provider.verify_webhook(raw, stale)

    def test_missing_secret_fails_closed(self):
        with self.assertRaises(payments.PaymentConfigError):
            payments.StripeProvider("")

    def test_tampered_payload_is_rejected(self):
        raw, header = signed_webhook(stripe_event(tier="monthly"), SECRET, NOW)
        with self.assertRaises(payments.WebhookVerificationError):
            self.provider.verify_webhook(raw + b" ", header)


class EntitlementMappingTests(unittest.TestCase):
    def setUp(self):
        self.provider = payments.StripeProvider(
            SECRET, clock=MutableClock(NOW))

    def test_checkout_maps_to_grant(self):
        change = self.provider.map_webhook_event(
            stripe_event(tier="annual", license_id="LICENSE-2"))
        self.assertEqual(change.action, "grant")
        self.assertEqual(change.tier, "annual")
        self.assertEqual(change.license_id, "LICENSE-2")
        self.assertEqual(change.expires_at, NOW + 365 * 86400)

    def test_lifetime_grant_has_no_expiry(self):
        change = self.provider.map_webhook_event(
            stripe_event(plan="lifetime"))
        self.assertEqual(change.action, "grant")
        self.assertEqual(change.tier, "lifetime")
        self.assertIsNone(change.expires_at)

    def test_subscription_deletion_maps_to_revoke(self):
        change = self.provider.map_webhook_event(
            stripe_event("customer.subscription.deleted",
                         license_id="LICENSE-3"))
        self.assertEqual(change.action, "revoke")
        self.assertEqual(change.license_id, "LICENSE-3")

    def test_unknown_event_and_unknown_tier_are_ignored(self):
        self.assertEqual(self.provider.map_webhook_event(
            stripe_event("payment.intent.created")).action, "ignore")
        self.assertEqual(self.provider.map_webhook_event(
            stripe_event(tier="trial")).action, "ignore")

    def test_regional_provider_maps_own_event_shape(self):
        provider = payments.RegionalProvider(SECRET, clock=MutableClock(NOW))
        change = provider.map_webhook_event({
            "type": "payment.succeeded", "license_id": "REG-1",
            "plan": "monthly", "expires_at": NOW + 10_000})
        self.assertEqual(change.action, "grant")
        self.assertEqual(change.tier, "monthly")
        self.assertEqual(change.expires_at, NOW + 10_000)
        change = provider.map_webhook_event({
            "type": "subscription.cancelled", "license_id": "REG-1"})
        self.assertEqual(change.action, "revoke")

    def test_provider_from_env_is_configurable(self):
        env = {"PAYMENT_PROVIDER": "regional",
               "REGIONAL_WEBHOOK_SECRET": SECRET}
        self.assertIsInstance(payments.provider_from_env(env),
                              payments.RegionalProvider)
        with self.assertRaises(payments.PaymentConfigError):
            payments.provider_from_env({"PAYMENT_PROVIDER": "bogus"})


class WebhookServerIntegrationTests(unittest.TestCase):
    def test_signed_webhook_updates_registry(self):
        import tempfile
        import threading
        from pathlib import Path

        with tempfile.TemporaryDirectory() as tmp:
            public_b64, private_b64 = license_server.generate_keypair()
            key = license_server.load_signing_key(private_b64)
            registry = license_server.LicenseRegistry(Path(tmp) / "registry.json")
            stamp = int(time.time())
            provider = payments.StripeProvider(SECRET,
                                               clock=MutableClock(stamp))
            server = license_server.build_server(
                "127.0.0.1", 0, private_key=key, registry=registry,
                payment_provider=provider)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                from urllib import request, error
                url = f"http://127.0.0.1:{server.server_address[1]}/webhooks/stripe"
                raw, header = signed_webhook(
                    stripe_event(tier="monthly", license_id="L-WEBHOOK"),
                    SECRET, stamp)
                req = request.Request(url, data=raw, headers={
                    "Content-Type": "application/json",
                    "Stripe-Signature": header}, method="POST")
                with request.urlopen(req, timeout=5) as response:
                    self.assertEqual(response.status, 200)
                self.assertEqual(registry.get("L-WEBHOOK")["tier"], "monthly")
                raw, header = signed_webhook(
                    stripe_event("customer.subscription.deleted",
                                 license_id="L-WEBHOOK"), SECRET, stamp + 1)
                req = request.Request(url, data=raw, headers={
                    "Content-Type": "application/json",
                    "Stripe-Signature": header}, method="POST")
                with request.urlopen(req, timeout=5) as response:
                    self.assertEqual(response.status, 200)
                self.assertEqual(registry.get("L-WEBHOOK")["status"], "revoked")
                bad = request.Request(url, data=raw, headers={
                    "Stripe-Signature": "t=1,v1=deadbeef"}, method="POST")
                with self.assertRaises(error.HTTPError):
                    request.urlopen(bad, timeout=5)
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=5)


class CheckoutTests(unittest.TestCase):
    def test_unknown_plan_and_missing_backend_are_rejected(self):
        provider = payments.StripeProvider(SECRET)
        with self.assertRaises(payments.PaymentConfigError):
            provider.create_checkout_session("nope", "L-1", success_url="https://x",
                                             cancel_url="https://x")
        with self.assertRaises(payments.PaymentConfigError):
            provider.create_checkout_session("monthly", "L-1",
                                             success_url="https://x",
                                             cancel_url="https://x")


if __name__ == "__main__":
    unittest.main()
