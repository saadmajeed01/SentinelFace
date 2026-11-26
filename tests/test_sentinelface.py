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
from unittest import mock

import numpy as np
from tests import support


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
                    "camera_index", "stale_seconds", "auto_start", "theme"):
            self.assertIn(key, vals)
        self.assertIsInstance(vals["sensitivity"], float)
        self.assertIn(vals["theme"], ("dark", "light"))


class MainWindowImportTests(unittest.TestCase):
    def test_main_window_instantiates(self):
        from PyQt6.QtWidgets import QApplication
        app = QApplication.instance() or QApplication([])
        from gui.main_window import SentinelFaceApp
        w = SentinelFaceApp()
        try:
            self.assertIn("Start monitoring", w.actStartMonitor.text())
            self.assertFalse(w.actStopMonitor.isEnabled())
        finally:
            w.close()


class StylesheetTests(unittest.TestCase):
    def test_stylesheet_loads_from_source(self):
        from gui.main_window import load_stylesheet
        css = load_stylesheet()
        self.assertGreater(len(css), 1000)
        self.assertIn("QWidget", css)

    def test_light_and_dark_themes_are_distinct(self):
        from gui.main_window import load_stylesheet
        dark = load_stylesheet("dark")
        light = load_stylesheet("light")
        self.assertGreater(len(dark), 1000)
        self.assertGreater(len(light), 1000)
        self.assertNotEqual(dark, light)
        self.assertIn("#0d1320", dark)
        self.assertIn("#f2f5fa", light)


class GuardModelTests(unittest.TestCase):
    def test_find_uses_known_model_locations(self):
        import guard
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            path = base / guard.YUNET_NAME
            path.write_bytes(b'test fixture, not a model')
            # Isolate the source-tree fallback: CI fetches real models into
            # ./models before tests run, so an unpatched _find() would locate
            # SFace there even though it is absent from `base`.
            with mock.patch.object(guard, "__file__", str(base / "guard.py")):
                self.assertEqual(guard._find(guard.YUNET_NAME, base), path)
                self.assertIsNone(guard._find(guard.SFACE_NAME, base))

    def test_download_file_skips_existing_large_file(self):
        import guard
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "m.onnx"
            f.write_bytes(b"x" * 2000)
            # existing file -> True without network
            self.assertTrue(guard._download_file("http://x.invalid/m.onnx", f))
            # missing file, unreachable host -> False without raising
            f2 = Path(td) / "missing.onnx"
            self.assertFalse(guard._download_file("http://127.0.0.1:1/nope.onnx", f2))


class GuiSnippetTestCase(unittest.TestCase):
    """Base class that runs GUI snippets in a subprocess.

    Qt widget construction can hard-crash (STATUS_STACK_BUFFER_OVERRUN)
    in some environments when run inside the unittest process; running in
    a subprocess isolates any such crash and yields a clean pass/fail.
    """

    def run_snippet(self, code):
        import subprocess
        root = Path(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        snippet = root / "tests" / "_gui_snippet_tmp.py"
        code = code.replace("import guard\n", "from tests import support\nimport guard\n")
        snippet.write_text(code, encoding="utf-8")
        try:
            r = subprocess.run(
                [sys.executable, str(snippet)], capture_output=True,
                text=True, cwd=str(root), timeout=180)
            self.assertEqual(
                r.returncode, 0,
                f"snippet failed rc={r.returncode}\n"
                f"STDOUT:\n{r.stdout}\nSTDERR:\n{r.stderr}")
            self.assertIn("SNIPPET_OK", r.stdout)
        finally:
            try:
                snippet.unlink()
            except OSError:
                pass


_FM_SNIPPET = r'''
import os, sys, tempfile
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import numpy as np
from pathlib import Path
from PyQt6.QtWidgets import QApplication
app = QApplication.instance() or QApplication([])
import guard
guard.OWNER_PATH = Path(tempfile.mkdtemp(prefix="sf_fm_test_")) / "owner.npz"
import enroll
rng = np.random.default_rng(3)
enroll._write_owner(rng.random((6, 16)).astype("float32"),
                    np.asarray([0, 0, 0, 1, 1, 1], dtype=np.int16))
from gui.face_manager import FaceManager
fm = FaceManager()
assert fm.list.count() == 2, f"expected 2 items, got {fm.list.count()}"
%EXTRA%
print("SNIPPET_OK", flush=True)
'''

_FM_REMOVE_ALL = _FM_SNIPPET.replace(
    "%EXTRA%",
    r'''
from unittest.mock import patch
from PyQt6.QtWidgets import QMessageBox
with patch.object(QMessageBox, "question",
                  return_value=QMessageBox.StandardButton.Yes):
    fm.remove_all_faces()
data = enroll.load_owner()
assert len(np.unique(data["people"])) == 0, data["people"]
assert fm.list.count() == 0
''')

_WIZ_SNIPPET = r'''
import os, sys, tempfile
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import numpy as np
from pathlib import Path
from PyQt6.QtWidgets import QApplication
app = QApplication.instance() or QApplication([])
import guard
guard.OWNER_PATH = Path(tempfile.mkdtemp(prefix="sf_wiz_test_")) / "owner.npz"
from gui.enrollment_wizard import EnrollmentWizard
dlg = EnrollmentWizard()
dlg.all_feats = [np.ones(16, "float32") for _ in range(4)]
dlg.all_person_labels = [0, 0, 0, 0]
dlg.person_names = ["Ann"]
dlg.merge_with = {
    "embeddings": np.ones((2, 16), "float32"),
    "people": np.asarray([0, 0], dtype=np.int16),
    "names": np.asarray(["Old", "Old"], dtype=object),
}
import enroll
enroll._write_owner(dlg.merge_with["embeddings"], dlg.merge_with["people"], dlg.merge_with["names"])
from unittest.mock import patch
from PyQt6.QtWidgets import QMessageBox
with patch.object(QMessageBox, "information", return_value=None):
    dlg._save_all()
import enroll
data = enroll.load_owner()
names = [str(n) for n in data["names"]]
people = list(data["people"])
assert len(names) == len(people), (names, people)
assert "Ann" in names and "Old" in names
print("SNIPPET_OK", flush=True)
'''


class FaceManagerTests(GuiSnippetTestCase):
    """Exercise the manager's add/view/remove UX paths offscreen."""

    def test_refresh_counts_faces(self):
        self.run_snippet(_FM_SNIPPET.replace("%EXTRA%", ""))

    def test_remove_all_faces_clears_database(self):
        self.run_snippet(_FM_REMOVE_ALL)


class EnrollmentWizardNamesTests(GuiSnippetTestCase):
    def test_save_all_names_align_with_people_when_merging(self):
        self.run_snippet(_WIZ_SNIPPET)


_ERROR_SNIPPET = r'''
import os, sys
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from PyQt6.QtWidgets import QApplication, QMessageBox
from unittest.mock import patch
app = QApplication.instance() or QApplication([])
from gui.main_window import SentinelFaceApp
w = SentinelFaceApp()
with patch.object(QMessageBox, "critical",
                  side_effect=AssertionError("modal error dialog opened")):
    w._on_error("No working camera found on indexes 0-3")
assert "no working camera" in w.statusBanner.text().lower(), w.statusBanner.text()
assert "camera" in w.statusBanner.text().lower(), w.statusBanner.text()
w.close()
print("SNIPPET_OK", flush=True)
'''


class MainWindowBehaviorTests(GuiSnippetTestCase):
    def test_camera_error_is_not_modal(self):
        self.run_snippet(_ERROR_SNIPPET)


class ServiceTests(unittest.TestCase):
    def test_windows_service_is_defined(self):
        try:
            import service
        except SystemExit:
            self.skipTest("pywin32 not available on this host")
        svc = service.SentinelFaceService
        self.assertEqual(svc._svc_name_, "SentinelFaceMonitor")
        self.assertTrue(hasattr(svc, "SvcDoRun"))
        self.assertTrue(hasattr(svc, "SvcStop"))

    def test_guard_main_supports_stop_check(self):
        import guard
        self.assertIn("stop_check", guard.main.__code__.co_varnames)


_NO_MENU_SNIPPET = r'''
import os, sys
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from PyQt6.QtWidgets import QApplication, QMenuBar
app = QApplication.instance() or QApplication([])
from gui.main_window import SentinelFaceApp
w = SentinelFaceApp()
assert w.findChild(QMenuBar) is None, "duplicate menu bar still present"
assert w.actStartMonitor.text() == "Start monitoring"
assert not w.actStopMonitor.isEnabled()
w.close()
print("SNIPPET_OK", flush=True)
'''


class UiCleanupTests(GuiSnippetTestCase):
    def test_no_duplicate_menu_bar(self):
        self.run_snippet(_NO_MENU_SNIPPET)


class ThemeTests(unittest.TestCase):
    def test_system_resolution(self):
        from gui import theme
        self.assertIn(theme.system_theme(), ("dark", "light"))
        self.assertEqual(theme.resolve_theme("dark"), "dark")
        self.assertEqual(theme.resolve_theme("light"), "light")
        self.assertIn(theme.resolve_theme("system"), ("dark", "light"))

    def test_default_theme_is_system(self):
        from gui.settings_store import DEFAULTS
        self.assertEqual(DEFAULTS["theme"], "system")


class PermissionAndAutoStartTests(unittest.TestCase):
    def test_permission_helpers(self):
        from gui import permissions
        self.assertIn(permissions.camera_state(), ("allowed", "denied", "unknown"))
        self.assertIn(permissions.microphone_state(),
                      ("allowed", "denied", "unknown"))
        self.assertIn(permissions.desktop_camera_state(),
                      ("allowed", "denied", "unknown"))

    def test_camera_hint_names_desktop_toggle(self):
        from gui import permissions
        hint = permissions.camera_permission_hint()
        self.assertIn("desktop apps", hint.lower())
        self.assertIn("camera", hint.lower())

    def test_autostart_disable_is_safe(self):
        from gui import autostart
        ok, _ = autostart.apply(False)
        self.assertTrue(ok)


class DetectionConfidenceTests(unittest.TestCase):
    def test_confidence_range(self):
        import guard
        self.assertEqual(guard.detection_confidence([]), 0.0)
        c = guard.detection_confidence([(0.9, 0.1)], threshold=0.34)
        self.assertGreater(c, 0.0)
        self.assertLessEqual(c, 100.0)
        self.assertIn("with_scores", guard.analyze.__code__.co_varnames)


class MainPyCompatTests(unittest.TestCase):
    def test_no_pyqt5_only_high_dpi_attribute(self):
        # PyQt5's AA_EnableHighDpiScaling was removed from PyQt6 (Dpi is
        # always enabled there); make sure it is not used programmatically.
        root = Path(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        src = (root / "main.py").read_text(encoding="utf-8")
        self.assertNotIn("setAttribute", src)
        self.assertNotIn("Qt.ApplicationAttribute", src)


if __name__ == "__main__":
    unittest.main(verbosity=2)
