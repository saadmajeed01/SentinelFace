"""Free-tier capture/export quota accounting (does not grant licenses)."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import config
import licensing


class _Manager:
    def __init__(self, status):
        self._status = status

    def status(self):
        return self._status


def _status(plan="free", **flags):
    base = dict(
        state="trial" if plan in ("free", "trial") else "valid",
        plan=plan, tier=plan, can_monitor=True, can_record=True,
        can_export=True, can_transfer=plan not in ("free", "trial"),
        read_only=False, valid=True,
    )
    base.update(flags)
    return licensing.LicenseStatus(**base)


class QuotaTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.usage_path = Path(self.tmp.name) / "license_usage.json"
        patcher = mock.patch.object(licensing, "_usage_path",
                                    return_value=self.usage_path)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_capture_quota_blocks_after_daily_limit(self):
        manager = _Manager(_status())
        with mock.patch.object(config, "FREE_DAILY_CAPTURE_LIMIT", 2):
            self.assertTrue(licensing.can_capture(manager))
            self.assertTrue(licensing.record_capture(manager))
            self.assertTrue(licensing.record_capture(manager))
            self.assertFalse(licensing.can_capture(manager))
            self.assertFalse(licensing.record_capture(manager))
            self.assertEqual(2, licensing.usage_counts()["captures"])
            self.assertEqual((2, 2, 0), licensing.capture_quota())

    def test_export_quota_blocks_after_daily_limit(self):
        manager = _Manager(_status())
        with mock.patch.object(config, "FREE_DAILY_EXPORT_LIMIT", 1):
            self.assertTrue(licensing.can_export(manager))
            self.assertTrue(licensing.record_export(manager))
            self.assertFalse(licensing.can_export(manager))
            self.assertFalse(licensing.record_export(manager))
            self.assertEqual(1, licensing.usage_counts()["exports"])
            self.assertEqual((1, 1, 0), licensing.export_quota())

    def test_capture_and_export_quotes_are_independent(self):
        manager = _Manager(_status())
        with mock.patch.object(config, "FREE_DAILY_CAPTURE_LIMIT", 1), \
             mock.patch.object(config, "FREE_DAILY_EXPORT_LIMIT", 1):
            self.assertTrue(licensing.record_capture(manager))
            self.assertTrue(licensing.record_export(manager))
            self.assertFalse(licensing.can_capture(manager))
            self.assertFalse(licensing.can_export(manager))
        self.assertEqual(1, licensing.usage_counts()["captures"])
        self.assertEqual(1, licensing.usage_counts()["exports"])

    def test_paid_plan_bypasses_limits(self):
        manager = _Manager(_status(plan="pro"))
        with mock.patch.object(config, "FREE_DAILY_CAPTURE_LIMIT", 1), \
             mock.patch.object(config, "FREE_DAILY_EXPORT_LIMIT", 1):
            for _ in range(5):
                self.assertTrue(licensing.record_capture(manager))
                self.assertTrue(licensing.record_export(manager))
        self.assertEqual(0, licensing.usage_counts()["captures"])
        self.assertEqual(0, licensing.usage_counts()["exports"])

    def test_invalid_entitlement_is_never_bypassed_by_quota(self):
        manager = _Manager(_status(can_record=False, can_export=False))
        self.assertFalse(licensing.can_capture(manager))
        self.assertFalse(licensing.can_export(manager))
        self.assertFalse(licensing.record_capture(manager))
        self.assertFalse(licensing.record_export(manager))

    def test_counters_reset_on_new_day(self):
        manager = _Manager(_status())
        with mock.patch.object(config, "FREE_DAILY_CAPTURE_LIMIT", 1), \
             mock.patch.object(licensing, "_usage_day",
                               side_effect=["2026-01-01", "2026-01-01",
                                            "2026-01-02"]):
            self.assertTrue(licensing.record_capture(manager))
            self.assertFalse(licensing.record_capture(manager))
            self.assertTrue(licensing.record_capture(manager))
        self.assertEqual(1, licensing.usage_counts(day="2026-01-02")["captures"])

    def test_corrupt_usage_file_fails_closed_to_zero(self):
        self.usage_path.write_text("not json", encoding="utf-8")
        self.assertEqual(0, licensing.usage_counts()["captures"])
        self.assertEqual(0, licensing.usage_counts()["exports"])


if __name__ == "__main__":
    unittest.main()
