"""Validation tests for retention and liveness settings.

These settings are untrusted user input: a hand-edited settings.json must
never be able to request unbounded deletion or invalid liveness behaviour.
"""

import unittest


class StorageSettingsTests(unittest.TestCase):
    def test_validate_new_storage_keys(self):
        from gui import settings_store

        safe = settings_store.validate_settings({
            "retention_max_mib": "5000",
            "retention_max_days": "30",
            "liveness_enabled": "yes",
        })
        self.assertEqual(safe["retention_max_mib"], 5000)
        self.assertEqual(safe["retention_max_days"], 30)
        self.assertTrue(safe["liveness_enabled"])

    def test_invalid_values_fall_back_to_defaults(self):
        from gui import settings_store

        safe = settings_store.validate_settings({
            "retention_max_mib": -1,
            "retention_max_days": float("nan"),
            "liveness_enabled": object(),
        })
        self.assertEqual(safe["retention_max_mib"], 0)  # clamped, not defaulted
        self.assertEqual(safe["retention_max_days"],
                         settings_store.DEFAULTS["retention_max_days"])
        self.assertIs(safe["liveness_enabled"], False)

    def test_dialog_returns_storage_keys(self):
        from PyQt6.QtWidgets import QApplication
        app = QApplication.instance() or QApplication([])
        self.assertIsNotNone(app)
        from gui.settings_dialog import SettingsDialog

        dialog = SettingsDialog(retention_max_mib=100,
                                retention_max_days=7,
                                liveness_enabled=True)
        values = dialog.values()
        self.assertEqual(values["retention_max_mib"], 100)
        self.assertEqual(values["retention_max_days"], 7)
        self.assertIs(values["liveness_enabled"], True)


if __name__ == "__main__":
    unittest.main()
