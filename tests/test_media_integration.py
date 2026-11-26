"""End-to-end checks that media is encrypted at rest and reviewable in-app."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import cv2
import numpy as np
from tests import support  # noqa: F401 - installs QApplication + crypto adapter

import guard
import media_crypto
import retention

FRAME = np.full((120, 160, 3), 140, np.uint8)


class EncryptionAtRestTests(unittest.TestCase):
    def test_snapshot_is_encrypted_immediately(self):
        with tempfile.TemporaryDirectory() as folder:
            snapshots = Path(folder)
            with mock.patch.object(guard, "SNAPSHOTS_DIR", snapshots):
                path = guard.save_intruder_snapshot(FRAME)
            self.assertTrue(path.exists())
            self.assertTrue(media_crypto.is_protected(path))
            self.assertNotIn(b"\xff\xd8", path.read_bytes()[:16])
            pixels = cv2.imdecode(np.frombuffer(media_crypto.read_media(path), np.uint8),
                                  cv2.IMREAD_COLOR)
            self.assertIsNotNone(pixels)
            self.assertEqual(pixels.shape[:2], (120, 160))

    def test_finalized_recording_is_encrypted_and_reopenable(self):
        with tempfile.TemporaryDirectory() as folder:
            recorder = guard.Recorder(Path(folder))
            with mock.patch.object(guard, "AudioRecorder") as audio:
                audio.return_value.finish.return_value = None
                recorder.start(FRAME)
                origin = recorder._t0
                for index in range(1, 21):
                    with mock.patch("guard.time.monotonic", return_value=origin + index / 20):
                        recorder.write_cam(FRAME)
                path = recorder.cam_path
                recorder.stop()
            self.assertEqual(recorder.protection_failures, [])
            self.assertTrue(media_crypto.is_protected(path))
            self.assertFalse(path.read_bytes().startswith(b"RIFF"))
            with media_crypto.readable_path(path) as readable:
                capture = cv2.VideoCapture(str(readable))
                try:
                    self.assertTrue(capture.isOpened())
                    self.assertTrue(capture.read()[0])
                finally:
                    capture.release()

    def test_protection_failure_discards_plaintext(self):
        from monitoring import MonitorEngine
        with tempfile.TemporaryDirectory() as folder:
            recorder = guard.Recorder(Path(folder))
            recorder.session_dir = Path(folder) / "session"
            recorder.session_dir.mkdir()
            plain = recorder.session_dir / "camera_test.avi"
            plain.write_bytes(b"RIFF plaintext")
            with mock.patch.object(media_crypto, "protect_file", side_effect=OSError("no key")):
                recorder._protect_session_media()
            self.assertFalse(plain.exists())
            self.assertEqual(recorder.protection_failures, ["camera_test.avi"])

    def test_retention_settings_reach_the_sweeper(self):
        from monitoring import MonitorEngine
        settings = {"retention_max_days": 7, "retention_max_mib": 11}
        with mock.patch.object(guard, "initialize_models"), \
             mock.patch.object(retention, "sweep") as sweep, \
             mock.patch("security.write_state"):
            engine = MonitorEngine(settings, stop_check=lambda: True)
            engine.run()
        sweep.assert_called()
        kwargs = sweep.call_args.kwargs
        self.assertEqual(kwargs["max_age_days"], 7)
        self.assertEqual(kwargs["max_size_mib"], 11)


class ReviewDialogTests(unittest.TestCase):
    def _dialog(self, folder):
        from gui import review_dialog
        sessions = Path(folder) / "recordings"
        snapshots = Path(folder) / "snapshots"
        sessions.mkdir()
        snapshots.mkdir()
        session = sessions / "session_1"
        session.mkdir()
        cam = session / "camera_1.avi"
        cam.write_bytes(b"plaintext video")
        media_crypto.protect_file(cam, in_place=True)
        snap = snapshots / "intruder_1.jpg"
        ok, encoded = cv2.imencode(".jpg", FRAME)
        self.assertTrue(ok)
        snap.write_bytes(encoded.tobytes())
        media_crypto.protect_file(snap, in_place=True)
        return review_dialog.ReviewDialog(record_dir=sessions, snapshots_dir=snapshots)

    def test_lists_events_and_shows_encrypted_details(self):
        with tempfile.TemporaryDirectory() as folder:
            dialog = self._dialog(folder)
            try:
                self.assertEqual(dialog.listWidget.count(), 2)
                items = [dialog.listWidget.item(i) for i in range(dialog.listWidget.count())]
                session_item = next(i for i in items if "Session" in i.text())
                dialog.listWidget.setCurrentItem(session_item)
                self.assertIn("encrypted", dialog.details.toPlainText())
                snap_item = next(i for i in items if "snapshot" in i.text())
                dialog.listWidget.setCurrentItem(snap_item)
                self.assertFalse(dialog.thumbnail.pixmap() is None)
            finally:
                dialog.close()

    def test_open_uses_decrypted_temporary_copy(self):
        from PyQt6.QtGui import QDesktopServices
        with tempfile.TemporaryDirectory() as folder:
            dialog = self._dialog(folder)
            try:
                snap_item = next(dialog.listWidget.item(i)
                                 for i in range(dialog.listWidget.count())
                                 if "snapshot" in dialog.listWidget.item(i).text())
                dialog.listWidget.setCurrentItem(snap_item)
                with mock.patch.object(QDesktopServices, "openUrl", return_value=True) as open_url:
                    dialog._open_media()
                open_url.assert_called_once()
                self.assertEqual(len(dialog._handles), 1)
                handle = dialog._handles[0]
                self.assertTrue(Path(str(handle)).exists())
                self.assertNotEqual(Path(str(handle)), dialog._active_path)
                self.assertTrue(media_crypto.is_protected(dialog._active_path))
            finally:
                dialog.close()


if __name__ == "__main__":
    unittest.main()
