"""
Small test suite for SentinelFace.

Run with:  python -m unittest discover -s tests -v
(No third-party test runner required; uses stdlib unittest.)
"""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import sys

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import tempfile
import unittest
from pathlib import Path

import numpy as np


class ConfigTests(unittest.TestCase):
    def test_config_dirs_exist(self):
        import config
        self.assertTrue(config.SNAPSHOTS_DIR.exists())
        self.assertTrue(config.FACES_DIR.exists())
        self.assertTrue(config.RECORD_DIR.exists())
        self.assertEqual(config.APP_NAME, "SentinelFace")


class OwnerPersistenceTests(unittest.TestCase):
    """Offline round-trip through enroll._write_owner / load_owner / set_threshold."""

    def setUp(self):
        import guard
        self._old_path = guard.OWNER_PATH
        self._tmp = tempfile.mkdtemp(prefix="sentinelface_test_")
        guard.OWNER_PATH = Path(self._tmp) / "owner.npz"

    def tearDown(self):
        import guard
        guard.OWNER_PATH = self._old_path

    def _make_feats(self, n=3, dim=16):
        rng = np.random.default_rng(7)
        return rng.random((n, dim)).astype("float32")

    def test_write_and_load_roundtrip(self):
        import enroll
        emb = self._make_feats(3)
        people = np.asarray([0, 0, 0], dtype=np.int16)
        summary = enroll._write_owner(emb, people, names=["A", "A", "A"])
        self.assertGreater(summary["people"], 0)
        data = enroll.load_owner()
        self.assertIsNotNone(data)
        self.assertEqual(len(data["embeddings"]), 3)
        self.assertIn("names", data)

    def test_set_threshold_persists(self):
        import enroll
        emb = self._make_feats(3)
        enroll._write_owner(emb, np.asarray([0, 0, 0], dtype=np.int16))
        out = enroll.set_threshold(0.30)
        self.assertIsNotNone(out)
        self.assertAlmostEqual(out["threshold"], 0.30, places=3)
        data = enroll.load_owner()
        self.assertAlmostEqual(float(data["threshold"]), 0.30, places=3)

    def test_set_threshold_without_owner_returns_none(self):
        import enroll
        self.assertIsNone(enroll.set_threshold(0.30))

    def test_merge_keeps_existing_and_appends(self):
        import enroll
        base = self._make_feats(3)
        enroll._write_owner(base, np.asarray([0, 0, 0], dtype=np.int16))
        old = enroll.load_owner()
        new_feats = self._make_feats(2)
        # simulate wizard merge (offset + concat), as in _save_all
        offset = int(np.max(old["people"])) + 1
        people = np.concatenate(
            [old["people"], np.asarray([offset] * len(new_feats), dtype=np.int16)])
        emb = np.concatenate([old["embeddings"], new_feats])
        enroll._write_owner(emb, people)
        data = enroll.load_owner()
        self.assertEqual(len(data["embeddings"]), 5)


class GuardTests(unittest.TestCase):
    def test_analyze_accepts_threshold_kwarg(self):
        import guard
        self.assertIn("threshold", guard.analyze.__code__.co_varnames)

    def test_save_intruder_snapshot_writes_file(self):
        import guard
        frame = np.zeros((32, 32, 3), dtype=np.uint8)
        frame[:] = (30, 120, 200)
        path = guard.save_intruder_snapshot(frame)
        self.assertTrue(path.exists())
        path.unlink()

    def test_config_snapshot_dir_matches_guard(self):
        import config, guard
        self.assertEqual(config.SNAPSHOTS_DIR, guard.SNAPSHOTS_DIR)


class MonitorThreadTests(unittest.TestCase):
    def test_threshold_override(self):
        from PyQt6.QtWidgets import QApplication
        app = QApplication.instance() or QApplication([])
        from gui.monitor_thread import MonitorThread
        t = MonitorThread()
        self.assertIsNone(t._threshold_override)
        t.set_threshold_override(0.31)
        self.assertEqual(t._threshold_override, 0.31)


class SettingsDialogTests(unittest.TestCase):
    def test_values_include_sensitivity(self):
        from PyQt6.QtWidgets import QApplication
        app = QApplication.instance() or QApplication([])
        from gui.settings_dialog import SettingsDialog
        d = SettingsDialog()
        vals = d.values()
        for key in ("sensitivity", "audio_alerts", "visual_alerts",
                    "cycle_seconds", "stale_seconds", "auto_start"):
            self.assertIn(key, vals)
        self.assertIsInstance(vals["sensitivity"], float)


class MainWindowImportTests(unittest.TestCase):
    def test_main_window_instantiates(self):
        from PyQt6.QtWidgets import QApplication
        app = QApplication.instance() or QApplication([])
        from gui.main_window import SentinelFaceApp
        w = SentinelFaceApp()
        try:
            self.assertIn("Start Monitor", w.actStartMonitor.text())
            self.assertFalse(w.actStopMonitor.isEnabled())
        finally:
            w.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
