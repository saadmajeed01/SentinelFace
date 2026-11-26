"""Tests for client-side licensing: storage, tokens, status and server API."""

from __future__ import annotations

import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import config
import licensing
import license_server
from licensing import (ActivationLimitError, InvalidTokenError,
                       LicenseExpiredError, ReplayError, TrialAlreadyUsedError,
                       WrongDeviceError)
from tests.licensing_support import (InMemoryStateStore, MutableClock,
                                     TestCryptoProvider, TestNetwork,
                                     make_signed_token, use_fake_verifier)

NOW = 1_700_000_000
DAY = 86400
VERIFIER_KEY = "fake-verifier"


class LicensingTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        security_patcher = patch.object(licensing, "security",
                                        TestCryptoProvider())
        security_patcher.start()
        self.addCleanup(security_patcher.stop)
        verifier_cm = use_fake_verifier()
        self.verifier = verifier_cm.__enter__()
        self.addCleanup(verifier_cm.__exit__, None, None, None)
        self.state_path = Path(self.tmp.name) / "license.json"

    def make_manager(self, clock=None, network=None, device_id="device-1",
                     state=None, **kwargs):
        store = None
        if state is not None:
            store = InMemoryStateStore(state)
        return licensing.LicensingManager(
            VERIFIER_KEY, state_path=self.state_path,
            clock=clock if clock is not None else MutableClock(NOW),
            network=network, device_id=device_id, store=store, **kwargs)

    def stored_token(self, **claims) -> str:
        options = {"device_id": "device-1", "issued_at": NOW}
        options.update(claims)
        return make_signed_token(**options)


class TokenVerificationTests(LicensingTestBase):
    def test_valid_token_roundtrip(self):
        token = self.stored_token(license_id="L-1", tier="annual",
                                  expires_at=NOW + 10 * DAY)
        claims = licensing.verify_token(token, VERIFIER_KEY, "device-1",
                                        now=NOW + DAY)
        self.assertEqual(claims.license_id, "L-1")
        self.assertEqual(claims.tier, "annual")

    def test_signature_tampering_is_rejected(self):
        token = self.stored_token()
        head, signature = token.split(".")
        flipped = ("A" if signature[0] != "A" else "B") + signature[1:]
        with self.assertRaises(InvalidTokenError) as ctx:
            licensing.verify_token(f"{head}.{flipped}", VERIFIER_KEY,
                                   "device-1", now=NOW)
        self.assertEqual(ctx.exception.code, "invalid_token")

    def test_wrong_device_and_clock_skew_are_rejected(self):
        token = self.stored_token()
        with self.assertRaises(WrongDeviceError):
            licensing.verify_token(token, VERIFIER_KEY, "other-device", now=NOW)
        with self.assertRaises(licensing.ClockSkewError):
            licensing.verify_token(token, VERIFIER_KEY, "device-1",
                                   now=NOW - licensing.CLOCK_SKEW_SECONDS - 1)

    def test_expired_token_can_be_checked_for_grace(self):
        token = self.stored_token(issued_at=NOW - 10 * DAY,
                                  expires_at=NOW - DAY)
        with self.assertRaises(LicenseExpiredError):
            licensing.verify_token(token, VERIFIER_KEY, "device-1", now=NOW)
        claims = licensing.verify_token(token, VERIFIER_KEY, "device-1",
                                        now=NOW, check_expiry=False)
        self.assertEqual(claims.expires_at, NOW - DAY)


class StatusTests(LicensingTestBase):
    def test_unlicensed_then_trial_then_expiry(self):
        clock = MutableClock(NOW)
        manager = self.make_manager(clock)
        status = manager.status()
        self.assertEqual(status.state, "unlicensed")
        self.assertTrue(status.trial_available)
        self.assertFalse(status.can_monitor)

        manager.start_trial()
        status = manager.status()
        self.assertEqual(status.state, "trial")
        self.assertTrue(status.trial and status.valid and status.can_monitor)
        self.assertEqual(status.expires_at, NOW + licensing.TRIAL_DAYS * DAY)
        with self.assertRaises(TrialAlreadyUsedError):
            manager.start_trial()

        clock.advance((licensing.TRIAL_DAYS + 1) * DAY)
        status = manager.status()
        self.assertEqual(status.state, "expired")
        self.assertTrue(status.trial and status.expired)
        self.assertFalse(status.can_monitor)

    def test_trial_is_once_per_device_identity(self):
        manager = self.make_manager()
        manager.start_trial()
        other = self.make_manager(device_id="device-2")
        self.assertTrue(other.status().trial_available)
        other.start_trial()
        self.assertEqual(other.status().state, "trial")

    def test_valid_then_grace_then_expired(self):
        clock = MutableClock(NOW)
        token = self.stored_token(license_id="L-1", tier="monthly",
                                  expires_at=NOW + 10 * DAY)
        network = TestNetwork({"/activate": {"ok": True, "token": token}})
        manager = self.make_manager(clock, network)
        status = manager.activate("KEY-1")
        self.assertEqual(status.state, "valid")
        self.assertTrue(status.can_export and status.can_transfer)
        self.assertFalse(status.read_only)

        clock.advance(11 * DAY)
        status = manager.status()
        self.assertEqual(status.state, "grace")
        self.assertTrue(status.can_monitor and status.grace)
        self.assertFalse(status.can_export or status.can_transfer)
        self.assertTrue(status.read_only and status.requires_attention)

        clock.advance(licensing.OFFLINE_GRACE_DAYS * DAY)
        status = manager.status()
        self.assertEqual(status.state, "expired")
        self.assertTrue(status.expired and status.requires_attention)
        self.assertFalse(status.can_monitor)

    def test_lifetime_license_has_no_expiry(self):
        token = self.stored_token(tier="lifetime", expires_at=None)
        manager = self.make_manager(network=TestNetwork(
            {"/activate": {"ok": True, "token": token}}))
        status = manager.activate("KEY-LIFETIME")
        self.assertEqual(status.state, "valid")
        self.assertIsNone(status.expires_at)
        self.assertIsNone(status.days_remaining)

    def test_tampered_state_fails_closed(self):
        manager = self.make_manager()
        manager.start_trial()
        raw = bytearray(self.state_path.read_bytes())
        raw[20] ^= 0x20
        self.state_path.write_bytes(bytes(raw))
        status = manager.status()
        self.assertFalse(status.valid)
        self.assertTrue(status.requires_attention)

    def test_clock_rollback_is_flagged(self):
        clock = MutableClock(NOW)
        manager = self.make_manager(clock)
        manager.start_trial()
        clock.set(NOW - 10 * DAY)
        status = manager.status()
        self.assertTrue(status.requires_attention)
        self.assertEqual(status.reason, "clock_rollback")

    def test_status_refresh_reports_network_error_without_exiting(self):
        token = self.stored_token(expires_at=NOW + 10 * DAY)
        network = TestNetwork({
            "/activate": {"ok": True, "token": token},
            "/renew": licensing.NetworkUnavailableError("offline")})
        manager = self.make_manager(network=network)
        manager.activate("KEY-1")
        status = manager.status(refresh=True)
        self.assertEqual(status.state, "valid")
        self.assertEqual(status.network_error, "network_unavailable")


class OperationTests(LicensingTestBase):
    def test_activation_rejects_wrong_device_expired_and_replay(self):
        wrong = make_signed_token(device_id="other-device", issued_at=NOW,
                                  expires_at=NOW + DAY)
        expired = make_signed_token(device_id="device-1", issued_at=NOW - 10 * DAY,
                                    expires_at=NOW - DAY)
        good = self.stored_token(expires_at=NOW + DAY)
        manager = self.make_manager(network=TestNetwork({
            "/activate": {"ok": True, "token": wrong}}))
        with self.assertRaises(WrongDeviceError):
            manager.activate("KEY-1")
        manager.network = TestNetwork({"/activate": {"ok": True,
                                                     "token": expired}})
        with self.assertRaises(LicenseExpiredError):
            manager.activate("KEY-1")
        manager.network = TestNetwork({"/activate": {"ok": True,
                                                     "token": good}})
        self.assertEqual(manager.activate("KEY-1").state, "valid")
        with self.assertRaises(ReplayError):
            manager._accept_token(good)

    def test_deactivate_releases_device(self):
        token = self.stored_token(expires_at=NOW + DAY)
        manager = self.make_manager(network=TestNetwork({
            "/activate": {"ok": True, "token": token}}))
        manager.activate("KEY-1")
        self.assertEqual(manager.deactivate(force=True).state, "unlicensed")
        self.assertIsNone(self.make_manager().status().expires_at)

    def test_transfer_moves_license_to_new_device(self):
        old_token = self.stored_token(license_id="L-1", expires_at=NOW + 10 * DAY)
        new_token = make_signed_token(license_id="L-1", device_id="device-2",
                                      issued_at=NOW + 1,
                                      expires_at=NOW + 10 * DAY)
        network = TestNetwork({
            "/activate": {"ok": True, "token": old_token},
            "/transfer": {"ok": True, "token": new_token}})
        old_manager = self.make_manager(network=network)
        self.assertEqual(old_manager.activate("KEY-1").state, "valid")

        new_manager = self.make_manager(network=network, device_id="device-2")
        status = new_manager.transfer("device-1", license_id="L-1")
        self.assertEqual(status.state, "valid")
        self.assertEqual(status.device_id, "device-2")
        self.assertEqual(old_manager.status().state, "invalid")

    def test_no_network_fails_closed(self):
        manager = self.make_manager()
        with self.assertRaises(licensing.NetworkUnavailableError):
            manager.activate("KEY-1")
        self.assertEqual(manager.status().state, "unlicensed")

    def test_state_is_sealed_on_disk(self):
        manager = self.make_manager()
        manager.start_trial()
        self.assertTrue(licensing.security.is_sealed(
            self.state_path.read_bytes()))


class ServerIntegrationTests(LicensingTestBase):
    def test_real_server_activation_and_deactivation(self):
        public_b64, private_b64 = license_server.generate_keypair()
        private_key = license_server.load_signing_key(private_b64)
        registry = license_server.LicenseRegistry(
            Path(self.tmp.name) / "registry.json")
        registry.grant("L-HTTP", "monthly", None)
        server = license_server.build_server(
            "127.0.0.1", 0, private_key=private_key, registry=registry)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            port = server.server_address[1]
            network = licensing.HttpNetwork(f"http://127.0.0.1:{port}",
                                            allow_http=True)
            manager = licensing.LicensingManager(
                public_b64, state_path=Path(self.tmp.name) / "client.json",
                clock=MutableClock(int(time.time())), network=network,
                device_id="device-http")
            status = manager.activate("L-HTTP")
            self.assertEqual(status.state, "valid")
            self.assertEqual(status.license_id, "L-HTTP")
            self.assertEqual(manager.deactivate().state, "unlicensed")
            self.assertEqual(manager.activate("L-HTTP").state, "valid")
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    def test_activation_limit_is_enforced(self):
        public_b64, private_b64 = license_server.generate_keypair()
        registry = license_server.LicenseRegistry(
            Path(self.tmp.name) / "registry.json")
        registry.grant("L-LIMIT", "monthly", None, max_devices=1)
        with self.assertRaises(ActivationLimitError):
            registry.activate("L-LIMIT", "device-a", now=NOW)
            registry.activate("L-LIMIT", "device-b", now=NOW)


class PlanAndIntegrityTests(LicensingTestBase):
    """Plan mapping, device-bound HMAC tokens and external entitlement checks."""

    def test_plan_is_derived_and_license_tier_is_preserved(self):
        self.assertEqual(licensing.plan_for_tier("pro"), "pro")
        self.assertEqual(licensing.plan_for_tier("enterprise"), "pro")
        for tier in licensing.TIERS:
            self.assertIn(licensing.plan_for_tier(tier),
                          (licensing.TIER_FREE, licensing.TIER_PRO))
        self.assertEqual(licensing.plan_for_tier("forged-tier"),
                         licensing.TIER_FREE)

        unlicensed = self.make_manager().status()
        self.assertEqual((unlicensed.tier, unlicensed.plan),
                         (licensing.TIER_FREE, licensing.TIER_FREE))

        token = self.stored_token(tier="pro", expires_at=NOW + DAY)
        manager = self.make_manager(network=TestNetwork({
            "/activate": {"ok": True, "token": token}}))
        status = manager.activate("KEY-PRO")
        self.assertEqual(status.tier, "pro")
        self.assertEqual(status.plan, "pro")
        self.assertEqual(status.license_tier, "pro")

    def test_hmac_token_is_device_bound_sealed_and_tamper_evident(self):
        token = self.stored_token(expires_at=NOW + DAY)
        manager = self.make_manager(network=TestNetwork({
            "/activate": {"ok": True, "token": token}}))
        self.assertEqual(manager.activate("KEY-1").state, "valid")

        secret_path = self.state_path.with_name("license_device.key")
        self.assertTrue(licensing.security.is_sealed(secret_path.read_bytes()))
        secret = manager._local_secret(create=False)
        state = manager._load()
        local_token = state["local_token"]
        self.assertIsInstance(local_token, str)
        claims = licensing.verify_local_token(local_token, secret, "device-1",
                                              now=NOW)
        self.assertEqual(claims.plan, licensing.TIER_PRO)
        self.assertEqual(claims.license_tier, "monthly")
        with self.assertRaises(WrongDeviceError):
            licensing.verify_local_token(local_token, secret, "other-device")

        head, signature = local_token.split(".")
        flipped = ("A" if signature[0] != "A" else "B") + signature[1:]
        state["local_token"] = f"{head}.{flipped}"
        manager._save(state)
        status = manager.status()
        self.assertEqual(status.state, "invalid")
        self.assertTrue(status.requires_attention)
        self.assertIn("local entitlement", status.message)

    def test_external_entitlement_service_is_fail_closed(self):
        token = self.stored_token(expires_at=NOW + DAY)
        network = TestNetwork({"/activate": {"ok": True, "token": token}})
        denying = TestNetwork({"/verify": {"ok": True, "entitled": False}})
        manager = self.make_manager(network=network,
                                    entitlement_verifier=denying)
        with self.assertRaises(licensing.LicenseInactiveError):
            manager.activate("KEY-INACTIVE")
        self.assertEqual(manager.status().state, "unlicensed")
        self.assertEqual(network.calls("/activate"), [])

        approving = TestNetwork({"/verify": {"ok": True, "entitled": True}})
        manager.entitlement_verifier = approving
        status = manager.activate("KEY-ACTIVE")
        self.assertEqual(status.state, "valid")
        self.assertTrue(status.entitlement_verified)
        self.assertEqual(approving.calls("/verify")[0][1]["license_key"],
                         "KEY-ACTIVE")

        failing = TestNetwork({"/verify": licensing.NetworkError("down")})
        manager.entitlement_verifier = failing
        with self.assertRaises(licensing.NetworkError):
            manager.activate("KEY-ERROR")

    def test_entitlement_url_is_opt_in_and_no_local_fallback(self):
        with patch.object(config, "ENTITLEMENT_CHECK_URL", ""), \
                patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(licensing.entitlement_check_url())
        with patch.object(config, "ENTITLEMENT_CHECK_URL", ""), \
                patch.dict(os.environ,
                           {"SENTINELFACE_ENTITLEMENT_URL":
                            "https://license.example.test"}):
            self.assertEqual(licensing.entitlement_check_url(),
                             "https://license.example.test")

    def test_offline_and_key_file_activation_require_real_token(self):
        token = self.stored_token(tier="annual", expires_at=NOW + DAY)
        offline_file = Path(self.tmp.name) / "offline.token"
        offline_file.write_text(token, encoding="utf-8")
        manager = self.make_manager()
        status = manager.activate_offline(offline_file)
        self.assertEqual(status.state, "valid")
        self.assertEqual(status.license_tier, "annual")
        self.assertFalse(status.entitlement_verified)

        forged = Path(self.tmp.name) / "forged.token"
        forged.write_text("eyJmb28iOiJiYXIifQ.invalid-signature",
                          encoding="utf-8")
        other = self.make_manager(state=None, device_id="device-2")
        with self.assertRaises(InvalidTokenError):
            other.activate_offline(forged)

        key_file = Path(self.tmp.name) / "license.txt"
        key_file.write_text("SF-LICENSE-KEY-1\n", encoding="utf-8")
        key_token = make_signed_token(device_id="device-3", issued_at=NOW,
                                      expires_at=NOW + DAY)
        network = TestNetwork({"/activate": {"ok": True,
                                             "token": key_token}})
        with patch.object(config, "LICENSE_KEY_PATH", key_file):
            from_file = self.make_manager(device_id="device-3", network=network)
            self.assertEqual(from_file.activate_from_key_file().state, "valid")
        self.assertEqual(network.calls("/activate")[0][1]["license_key"],
                         "SF-LICENSE-KEY-1")

    def test_config_limits_drive_trial_and_grace(self):
        with patch.object(config, "TRIAL_DURATION_DAYS", 3), \
                patch.object(config, "GRACE_PERIOD_DAYS", 2):
            clock = MutableClock(NOW)
            manager = self.make_manager(clock)
            manager.start_trial()
            self.assertEqual(manager.status().expires_at, NOW + 3 * DAY)
            clock.advance(4 * DAY)
            self.assertEqual(manager.status().state, "expired")

            token = make_signed_token(device_id="device-1", issued_at=NOW,
                                      expires_at=NOW + DAY)
            clock.set(NOW)
            licensed = self.make_manager(clock, network=TestNetwork({
                "/activate": {"ok": True, "token": token}}))
            self.assertEqual(licensed.activate("KEY-1").state, "valid")
            clock.advance(2 * DAY)
            self.assertEqual(licensed.status().state, "grace")
            clock.advance(2 * DAY)
            self.assertEqual(licensed.status().state, "expired")


if __name__ == "__main__":
    unittest.main()
