"""Regression tests for the five reported UX/monitoring defects.

Dry-run only: no camera, microphone, service, Settings app or real user data.
"""
import os
import sys
import logging
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import numpy as np

import config
import guard
import enroll
import security


# ------------------------------------------------- 1. Enable Now / Settings
class EnableNowSettingsTests(unittest.TestCase):
    def test_enable_now_opens_exact_settings_uri_and_never_writes_registry(self):
        from gui import permissions
        with mock.patch.object(permissions, "desktop_camera_state",
                               return_value="denied"), \
             mock.patch("os.startfile") as startfile, \
             mock.patch("winreg.SetValueEx") as setval:
            ok, msg = permissions.enable_camera_access()
        self.assertFalse(ok)
        startfile.assert_called_once_with("ms-settings:privacy-webcam")
        setval.assert_not_called()
        self.assertIn("retry", msg.lower())

    def test_microphone_settings_uri(self):
        from gui import permissions
        with mock.patch("os.startfile") as startfile:
            permissions.open_microphone_settings()
        startfile.assert_called_once_with("ms-settings:privacy-microphone")

    def test_poll_for_access_then_camera_opens(self):
        """After the user flips the toggle, polling succeeds and mock camera opens."""
        from gui import permissions
        states = iter(["denied", "denied", "allowed"])
        with mock.patch.object(permissions, "desktop_camera_state",
                               side_effect=lambda: next(states)), \
             mock.patch.object(permissions, "open_camera_settings",
                               return_value=True):
            self.assertTrue(permissions.wait_for_camera_access(timeout=1,
                                                               interval=0.01))
        cap = mock.MagicMock()
        cap.isOpened.return_value = True
        cap.read.return_value = (True, np.zeros((16, 16, 3), np.uint8))
        with mock.patch.object(guard.cv2, "VideoCapture", return_value=cap):
            opened, idx = guard.open_camera(0)
        self.assertEqual(idx, 0)
        self.assertTrue(opened.isOpened())

    def test_dialog_does_not_claim_success(self):
        src = (_ROOT / "gui" / "camera_dialog.py").read_text(encoding="utf-8")
        self.assertIn("awaiting", src)
        self.assertNotIn('QMessageBox.information(parent, "Camera access"', src)


# --------------------------------------------- 2. no face-count stepper anywhere
class NoFaceCountStepperTests(unittest.TestCase):
    def test_no_stepper_for_face_count_in_any_gui_file(self):
        for path in (_ROOT / "gui").glob("*.py"):
            src = path.read_text(encoding="utf-8")
            with self.subTest(file=path.name):
                self.assertNotIn("How many faces", src)
                self.assertNotIn("Faces:", src)
        src = (_ROOT / "gui" / "enrollment_wizard.py").read_text(encoding="utf-8")
        self.assertNotIn("QSpinBox", src)

    def test_enrollment_always_appends_one_face(self):
        with tempfile.TemporaryDirectory() as d:
            old = guard.OWNER_PATH
            guard.OWNER_PATH = Path(d) / "owner.npz"
            try:
                enroll.add_face(np.ones((4, 8), np.float32), name="A")
                enroll.add_face(np.ones((4, 8), np.float32), name="B")
                data = enroll.load_owner()
                self.assertEqual(int(np.max(data["people"])), 1)
                self.assertEqual(data["embeddings"].shape[0], 8)
            finally:
                guard.OWNER_PATH = old


# ------------------------------------------- 3. erase / remove robustness
class EraseAndRemoveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="sf_defect3_"))
        self._old_app = security.APP_DIR
        self._old_log = security.AUDIT_LOG
        self._old_state = security.STATE_FILE
        self._old_owner = guard.OWNER_PATH
        security.APP_DIR = self.tmp
        security.AUDIT_LOG = self.tmp / "audit.log"
        security.STATE_FILE = self.tmp / "state.json"
        guard.OWNER_PATH = self.tmp / "owner.npz"

    def tearDown(self):
        security.APP_DIR = self._old_app
        security.AUDIT_LOG = self._old_log
        security.STATE_FILE = self._old_state
        guard.OWNER_PATH = self._old_owner
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_erase_succeeds_while_guard_log_is_open(self):
        """Reproduces 'Erase incomplete: guard.log' and asserts it is fixed."""
        logfile = security.APP_DIR / "guard.log"
        logfile.parent.mkdir(parents=True, exist_ok=True)
        logfile.write_text("sensitive line\n")
        handler = logging.FileHandler(logfile, encoding="utf-8")
        logging.getLogger().addHandler(handler)
        try:
            result = security.erase_user_data()
            self.assertEqual(result["failed"], [],
                             f"erase should close its own log handler: {result}")
            self.assertFalse(logfile.exists())
        finally:
            logging.getLogger().removeHandler(handler)
            handler.close()

    def test_erase_logs_real_exception_for_foreign_lock(self):
        locked = security.APP_DIR / "owner.npz"
        security.APP_DIR.mkdir(parents=True, exist_ok=True)
        locked.write_bytes(b"x")
        with mock.patch.object(Path, "unlink", side_effect=PermissionError(
                "The process cannot access the file because it is being used")):
            with self.assertLogs(level="ERROR") as logs:
                result = security.erase_user_data()
        self.assertIn("owner.npz", result["failed"] + result["sanitized"])
        self.assertTrue(any("erase failed" in m.lower() for m in logs.output))

    def test_remove_selected_edge_cases(self):
        from PyQt6.QtWidgets import QApplication, QMessageBox
        app = QApplication.instance() or QApplication([])
        from gui.face_manager import FaceManager
        enroll.add_face(np.ones((4, 8), np.float32), name="Only")
        fm = FaceManager()
        self.assertEqual(fm.list.count(), 1)
        item = fm.list.item(0)
        item.setSelected(True)
        # stale selection (pid no longer in owner.npz) must not crash
        item.setData(0 + 0, 999)  # UserRole value; explicit below
        from PyQt6.QtCore import Qt
        item.setData(Qt.ItemDataRole.UserRole, 999)
        with mock.patch.object(QMessageBox, "question",
                               return_value=QMessageBox.StandardButton.Yes), \
             mock.patch.object(QMessageBox, "warning") as warn, \
             mock.patch.object(QMessageBox, "critical") as crit:
            fm.remove_selected()
        self.assertFalse(crit.called, "stale selection must be handled gracefully")
        self.assertTrue(warn.called)
        # valid removal of the only/last face with a missing thumbnail
        # (refresh() recreated the list items, so select a fresh one)
        item = fm.list.item(0)
        item.setSelected(True)
        item.setData(Qt.ItemDataRole.UserRole, 0)
        with mock.patch.object(QMessageBox, "question",
                               return_value=QMessageBox.StandardButton.Yes), \
             mock.patch.object(QMessageBox, "critical") as crit:
            fm.remove_selected()
        self.assertFalse(crit.called)
        data = enroll.load_owner()
        self.assertEqual(data["embeddings"].shape[0], 0)

    def test_remove_with_corrupt_owner_shows_friendly_error(self):
        # With unreadable enrollment the UI must warn, never crash.
        from PyQt6.QtWidgets import QApplication, QMessageBox
        app = QApplication.instance() or QApplication([])
        from gui.face_manager import FaceManager
        guard.OWNER_PATH.write_bytes(b"corrupt sealed payload")
        with mock.patch.object(QMessageBox, "critical") as crit, \
             mock.patch.object(QMessageBox, "warning") as warn, \
             mock.patch.object(QMessageBox, "information") as info:
            fm = FaceManager()          # refresh() may show a load-error dialog
            with mock.patch.object(QMessageBox, "question",
                                   return_value=QMessageBox.StandardButton.Yes):
                fm.remove_selected()
            self.assertTrue(crit.called or warn.called or info.called)


# ----------------------------------- 4. duty cycle + trained-face no record
class DutyCycleAndOwnershipTests(unittest.TestCase):
    def test_camera_closed_between_samples(self):
        from gui.monitor_thread import MonitorThread
        t = MonitorThread()
        cap = mock.MagicMock()
        cap.isOpened.return_value = True
        cap.read.return_value = (True, np.zeros((32, 32, 3), np.uint8))
        releases = []
        cap.release.side_effect = lambda: releases.append(1)
        opens = []

        def fake_open(idx):
            opens.append(idx)
            if len(opens) >= 2:
                t._running = False
            return cap, idx

        t._running = True
        with mock.patch.object(guard, "open_camera", side_effect=fake_open), \
             mock.patch.object(guard, "analyze", return_value=([], [], [])), \
             mock.patch("time.sleep", return_value=None), \
             mock.patch("mss.MSS") as sct, \
             mock.patch.object(guard, "Recorder"):
            sct.return_value.monitors = [None, {"left": 0, "top": 0,
                                                "width": 100, "height": 100}]
            t._loop()
        self.assertGreaterEqual(len(opens), 2)
        self.assertGreaterEqual(len(releases), len(opens) - 1)

    def test_trained_face_never_records(self):
        from gui.monitor_thread import MonitorThread
        t = MonitorThread()
        cap = mock.MagicMock()
        cap.isOpened.return_value = True
        cap.read.return_value = (True, np.zeros((32, 32, 3), np.uint8))
        t._running = True
        t._duration = 0.001
        recorded = []
        with mock.patch.object(guard, "open_camera", return_value=(cap, 0)), \
             mock.patch.object(guard, "analyze",
                               return_value=([], [(0, 0, 10, 10)], [])), \
             mock.patch.object(t, "_record_session",
                               side_effect=lambda *a: recorded.append(1)), \
             mock.patch("time.sleep", return_value=None), \
             mock.patch("mss.MSS") as sct, \
             mock.patch.object(guard, "Recorder"):
            sct.return_value.monitors = [None, {"left": 0, "top": 0,
                                                "width": 100, "height": 100}]
            t._loop()
        self.assertEqual(recorded, [], "trained face must never start recording")

    def test_unknown_face_records_and_stops_after_stale(self):
        from gui.monitor_thread import MonitorThread
        t = MonitorThread()
        cap = mock.MagicMock()
        cap.isOpened.return_value = True
        cap.read.return_value = (True, np.zeros((32, 32, 3), np.uint8))
        t._running = True
        t._duration = 0.0
        opened = []

        def fake_open(idx):
            opened.append(idx)
            if len(opened) >= 2:
                t._running = False
            return cap, idx

        started = []
        with mock.patch.object(guard, "open_camera", side_effect=fake_open), \
             mock.patch.object(guard, "analyze",
                               return_value=([(0, 0, 10, 10)], [], [])), \
             mock.patch.object(t, "_record_session",
                               side_effect=lambda *a: started.append(1)), \
             mock.patch("time.sleep", return_value=None), \
             mock.patch("mss.MSS") as sct, \
             mock.patch.object(guard, "Recorder"):
            sct.return_value.monitors = [None, {"left": 0, "top": 0,
                                                "width": 100, "height": 100}]
            t._loop()
        self.assertTrue(started, "unknown face must start recording")

    def test_stop_after_stale_seconds(self):
        from gui.monitor_thread import MonitorThread
        t = MonitorThread()
        rec = mock.MagicMock()
        rec.started = 100.0
        rec.session_dir = Path(tempfile.gettempdir())
        t._running = True
        now = [100.0]

        def fake_time():
            now[0] += 1.0
            return now[0]

        cap = mock.MagicMock()
        cap.read.return_value = (True, np.zeros((8, 8, 3), np.uint8))
        with mock.patch("time.time", side_effect=fake_time), \
             mock.patch.object(guard, "analyze", return_value=([], [], [])), \
             mock.patch.object(guard, "save_intruder_snapshot"):
            t._record_session(cap, np.zeros((8, 8, 3), np.uint8),
                              rec, mock.MagicMock(), {}, 0.0)
        self.assertTrue(rec.stop.called)


# ---------------------------------------------- 5. enrollment UI smoke/bounds
class EnrollmentLayoutTests(unittest.TestCase):
    def test_widgets_visible_within_window_and_non_overlapping(self):
        from PyQt6.QtCore import QPoint, QRect
        from PyQt6.QtWidgets import QApplication, QScrollArea
        app = QApplication.instance() or QApplication([])
        from gui.enrollment_wizard import EnrollmentWizard
        w = EnrollmentWizard()
        w.resize(1200, 1000)               # ample space for all stacked widgets
        w.show()
        app.processEvents()
        w._show_person_step()              # no camera needed
        w._content.layout().activate()
        app.processEvents()
        scroll = w.findChild(QScrollArea)
        self.assertIsNotNone(scroll, "capture screen must live in a QScrollArea")
        names = ("preview", "lblQuality", "lblStepTitle", "lblStepHint",
                 "progress", "btnStartCam")
        widgets = [getattr(w, n) for n in names]

        def bounds(widget):
            # map each widget into window coordinates (parents differ)
            return QRect(widget.mapTo(w, QPoint(0, 0)), widget.size())

        for widget in widgets:
            self.assertTrue(widget.isVisible(), widget.objectName())
            rect = bounds(widget)
            self.assertGreater(rect.width(), 0)
            self.assertGreater(rect.height(), 0)
            self.assertTrue(w.rect().contains(rect.topLeft()),
                            f"{widget.objectName()} outside window")
        for i in range(len(widgets)):
            for j in range(i + 1, len(widgets)):
                self.assertFalse(bounds(widgets[i]).intersects(
                    bounds(widgets[j])),
                    f"{names[i]} overlaps {names[j]}")
        w.close()

    def test_no_absolute_geometry_calls(self):
        src = (_ROOT / "gui" / "enrollment_wizard.py").read_text(encoding="utf-8")
        self.assertNotIn("setGeometry(", src)
        self.assertNotIn("setFixedSize(", src)


if __name__ == "__main__":
    unittest.main(verbosity=2)
