"""Deterministic continuous-monitor, enrollment and UI regression coverage."""
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import numpy as np
from tests import support
import config
import enroll
import guard
import media_crypto
from monitoring import MonitorEngine, UnknownTracker

BOX = (20, 20, 100, 100)
OTHER = (220, 20, 100, 100)
FRAME = np.full((240, 400, 3), 128, np.uint8)


def row(box=BOX, confidence=0.96):
    return np.array([*box, 50, 50, 90, 50, 70, 70, 50, 95, 90, 95, confidence], np.float32)


class TrackingTests(unittest.TestCase):
    def test_known_faces_never_alert(self):
        tracker = UnknownTracker()
        for i in range(1000):
            self.assertEqual(tracker.update([], [BOX], i / 8), (False, 0))

    def test_single_frame_false_detection_never_alerts(self):
        tracker = UnknownTracker()
        for i in range(100):
            self.assertFalse(tracker.update([BOX] if i % 2 else [], now=i/8)[0])

    def test_continuous_unknown_alerts_exactly_once(self):
        tracker = UnknownTracker()
        events = [tracker.update([BOX], now=i / 8)[0] for i in range(2000)]
        self.assertEqual(sum(events), 1)
        self.assertEqual(len(tracker.tracks), 1)

    def test_occlusion_retains_alerted_track(self):
        tracker = UnknownTracker()
        for i in range(4):
            tracker.update([BOX], now=i / 8)
        tracker.update([], now=1)
        for i in range(4):
            self.assertFalse(tracker.update([BOX], now=1.5+i/8)[0])

    def test_reentry_cooldown_and_rearm(self):
        tracker = UnknownTracker()
        for i in range(3):
            result = tracker.update([BOX], now=i/8)
        self.assertTrue(result[0])
        tracker.update([], now=5)
        for i in range(3):
            self.assertFalse(tracker.update([BOX], now=6+i/8)[0])
        tracker.update([], now=21)
        for i in range(3):
            result = tracker.update([BOX], now=22+i/8)
        self.assertTrue(result[0])

    def test_multiple_unknowns_are_grouped_and_known_is_ignored(self):
        tracker = UnknownTracker()
        for i in range(3):
            event, count = tracker.update([BOX, OTHER], [(350, 30, 40, 40)], now=i/8)
        self.assertTrue(event)
        self.assertEqual(count, 2)
        self.assertEqual(len(tracker.tracks), 2)

    def test_one_observation_cannot_confirm_two_tracks(self):
        tracker = UnknownTracker()
        tracker.update([BOX, OTHER], now=0)
        for i in range(1, 4):
            _, count = tracker.update([BOX], now=i/8)
        self.assertEqual(count, 1)

    def test_known_recognition_resets_pending_unknown(self):
        tracker = UnknownTracker()
        tracker.update([BOX], now=0)
        tracker.update([BOX], now=0.125)
        tracker.update([], [BOX], now=0.25)
        self.assertFalse(tracker.update([BOX], now=0.375)[0])

    def test_missing_tracks_expire(self):
        tracker = UnknownTracker()
        tracker.update([BOX], now=0)
        tracker.update([], now=100)
        self.assertEqual(tracker.tracks, {})


class EngineTests(unittest.TestCase):
    def exercise(self, observations, *, analyze_error=None, cap_fail=False, screen_error=False):
        events = []
        clock = [100.0]
        count = [0]
        settings = {'sensitivity': 0.34, 'audio_alerts': False,
                    'visual_alerts': False, 'stale_seconds': 1}
        engine = MonitorEngine(settings, emit=lambda *args: events.append(args),
                               stop_check=lambda: count[0] >= len(observations))
        cap = mock.Mock()
        def read():
            count[0] += 1
            return (False, None) if cap_fail else (True, FRAME.copy())
        cap.read.side_effect = read
        recorder = mock.Mock(session_dir=Path('test-session'))
        recorder.active = False
        def analyze(*args, **kwargs):
            if analyze_error:
                raise analyze_error
            return observations[count[0]-1]
        def wait(seconds):
            clock[0] += max(seconds, 0.125)
        screen = mock.Mock()
        screen.monitors = [None, {}]
        engine.stopped.wait = wait
        with mock.patch('monitoring.time.monotonic', side_effect=lambda: clock[0]), \
             mock.patch.object(guard, 'initialize_models'), \
             mock.patch.object(guard, 'reload_owner'), \
             mock.patch.object(guard, 'open_camera', return_value=(cap, 0)) as opened, \
             mock.patch.object(guard, 'analyze', side_effect=analyze), \
             mock.patch.object(guard, 'Recorder', return_value=recorder), \
             mock.patch.object(guard, 'save_intruder_snapshot') as snapshot, \
             mock.patch.object(guard, 'grab_screen', return_value=FRAME), \
             mock.patch('mss.MSS', side_effect=RuntimeError('no desktop') if screen_error else None,
                        return_value=screen), \
             mock.patch.object(security := __import__('security'), 'write_state'), \
             mock.patch.object(security, 'audit'):
            if analyze_error:
                with self.assertRaises(type(analyze_error)):
                    engine.run()
            else:
                engine.run()
        return events, recorder, cap, opened, snapshot, screen

    def test_known_only_opens_camera_once_and_never_records(self):
        events, rec, cap, opened, snapshot, screen = self.exercise([([], [BOX], [(0.96, 0.8)])] * 60)
        opened.assert_called_once()
        cap.release.assert_called_once()
        rec.start.assert_not_called()
        snapshot.assert_not_called()
        self.assertFalse(any(e[0] == 'detectionEvent' for e in events))
        screen.close.assert_not_called()

    def test_unknown_continuous_single_event_snapshot_and_recording(self):
        events, rec, cap, opened, snapshot, screen = self.exercise([([BOX], [], [(0.96, -0.1)])] * 200)
        self.assertEqual(sum(e[0] == 'detectionEvent' for e in events), 1)
        self.assertEqual(sum(e[0] == 'recordingStopped' for e in events), 1)
        rec.start.assert_called_once()
        rec.stop.assert_called_once()
        snapshot.assert_called_once()
        screen.close.assert_called_once()
        cap.release.assert_called_once()

    def test_recording_stops_after_unknown_leaves_known_does_not_sustain(self):
        events, rec, *_ = self.exercise([([BOX], [], [])] * 4 + [([], [BOX], [])] * 30)
        rec.stop.assert_called_once()
        self.assertEqual(sum(e[0] == 'recordingStopped' for e in events), 1)
        self.assertIn(('statusChanged', 'monitoring'), events)

    def test_detector_failure_releases_camera_and_surfaces_failure(self):
        events, rec, cap, *_ = self.exercise([([], [], [])], analyze_error=RuntimeError('detector failed'))
        cap.release.assert_called_once()
        self.assertEqual(events[-1], ('statusChanged', 'stopped'))

    def test_no_screen_does_not_disable_camera_monitoring(self):
        events, rec, cap, *_ = self.exercise([([BOX], [], [])] * 10, screen_error=True)
        rec.start.assert_called_once()
        rec.write_cam.assert_called()
        cap.release.assert_called_once()
        self.assertTrue(any(e[0] == 'errorOccurred' and 'Screen' in e[1] for e in events))

    def test_camera_disconnect_releases_and_retries_without_alert(self):
        events, rec, cap, opened, *_ = self.exercise([([], [], [])] * 12, cap_fail=True)
        self.assertIn(('statusChanged', 'no-camera'), events)
        self.assertEqual(cap.release.call_count, opened.call_count)
        rec.start.assert_not_called()

    def test_failed_start_never_claims_monitoring(self):
        events = []
        engine = MonitorEngine({}, emit=lambda *args: events.append(args))
        with mock.patch.object(guard, 'initialize_models', side_effect=RuntimeError('missing model')):
            with self.assertRaises(RuntimeError):
                engine.run()
        self.assertNotIn(('statusChanged', 'monitoring'), events)
        self.assertEqual(events[-1], ('statusChanged', 'stopped'))

    def test_low_disk_stops_monitoring_with_explicit_error(self):
        with mock.patch('monitoring.shutil.disk_usage', return_value=mock.Mock(free=0)):
            with self.assertRaisesRegex(OSError, 'Storage almost full'):
                self.exercise([([BOX], [], [])] * 10)


class RecognitionTests(unittest.TestCase):
    def test_scaled_boxes_and_landmarks_are_in_original_coordinates(self):
        detector, recognizer = mock.Mock(), mock.Mock()
        detector.detect.return_value = (None, np.array([row()]))
        recognizer.alignCrop.return_value = FRAME
        recognizer.feature.return_value = np.ones(128, np.float32)
        with mock.patch.object(guard, 'FACE_DET', detector), \
             mock.patch.object(guard, 'FACE_REC', recognizer), \
             mock.patch.object(guard, 'OWNER_EMB', np.ones((1,128), np.float32)/np.sqrt(128)):
            unknown, known = guard.analyze(np.zeros((1200, 1600, 3), np.uint8), threshold=0.34)
        actual_row = recognizer.alignCrop.call_args.args[1]
        np.testing.assert_allclose(actual_row[:14], row()[:14] / 0.6)
        self.assertEqual(actual_row[-1], row()[-1])
        self.assertEqual(unknown, [])
        self.assertEqual(len(known), 1)
        detector.detect.assert_called_once()

    def test_mixed_known_unknown_faces_classified_independently(self):
        detector = mock.Mock()
        detector.detect.return_value = (None, np.array([row(), row(OTHER)]))
        with mock.patch.object(guard, 'FACE_DET', detector), \
             mock.patch.object(guard, '_match_owner', side_effect=[(True, 0.8), (False, 0.1)]):
            unknown, known = guard.analyze(FRAME)
        self.assertEqual(known, [BOX])
        self.assertEqual(unknown, [OTHER])

    def test_low_confidence_or_tiny_faces_not_alert_candidates(self):
        detector = mock.Mock()
        detector.detect.return_value = (None, np.array([row(confidence=0.5), row((20,20,10,10))]))
        with mock.patch.object(guard, 'FACE_DET', detector):
            self.assertEqual(guard.analyze(FRAME), ([], []))

    def test_strict_monitoring_does_not_hide_inference_failures(self):
        detector = mock.Mock()
        detector.detect.side_effect = RuntimeError('inference error')
        with mock.patch.object(guard, 'FACE_DET', detector):
            with self.assertRaises(RuntimeError):
                guard.analyze(FRAME, strict=True)

    def test_bad_embedding_dimension_does_not_crash_or_match(self):
        recognizer = mock.Mock()
        recognizer.feature.return_value = np.ones(64, np.float32)
        with mock.patch.object(guard, 'FACE_REC', recognizer), \
             mock.patch.object(guard, 'OWNER_EMB', np.ones((1,128), np.float32)):
            self.assertEqual(guard.owner_score(FRAME), -1)


class EnrollmentAndUiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.owner = Path(self.temp.name) / 'owner.npz'
        self.patch = mock.patch.object(guard, 'OWNER_PATH', self.owner)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.faces = mock.patch.object(config, 'FACES_DIR', Path(self.temp.name))
        self.faces.start()
        self.addCleanup(self.faces.stop)

    def test_invalid_embeddings_cannot_overwrite_existing_data(self):
        enroll.add_face(np.ones((3,128), np.float32), 'A')
        previous = self.owner.read_bytes()
        for value in (np.zeros((3,128)), np.full((3,128), np.nan), np.full((3,128), np.inf)):
            with self.assertRaises(ValueError):
                enroll.add_face(value, 'Bad')
            self.assertEqual(self.owner.read_bytes(), previous)

    def test_corrupt_store_is_never_overwritten_by_add(self):
        self.owner.write_bytes(b'corrupt enrollment')
        with self.assertRaises(ValueError):
            enroll.add_face(np.ones((3,128)), 'A')
        self.assertEqual(self.owner.read_bytes(), b'corrupt enrollment')

    def test_enrollment_refreshes_in_memory_matching_and_empty_delete(self):
        enroll.add_face(np.ones((3,128)), 'A')
        self.assertEqual(guard.OWNER_EMB.shape, (3,128))
        enroll._write_owner(np.zeros((0,128)), np.zeros(0, np.int16))
        guard.reload_owner()
        self.assertEqual(guard.OWNER_EMB.shape, (0,128))

    def test_append_legacy_enrollment_without_names(self):
        enroll._write_owner(np.ones((3,128)), np.full(3, 4))
        enroll.add_face(np.ones((3,128)), 'B')
        data = enroll.load_owner()
        self.assertEqual(len(data['names']), len(data['people']))
        self.assertEqual(set(data['people']), {4,5})

    def test_remove_preserves_stable_ids_names_and_thumbnails(self):
        from PyQt6.QtWidgets import QMessageBox
        from gui.face_manager import FaceManager
        enroll._write_owner(np.ones((6,128)), [0,0,1,1,2,2], ['A','A','B','B','C','C'])
        (config.FACES_DIR / 'person_0.png').write_bytes(b'A')
        (config.FACES_DIR / 'person_2.png').write_bytes(b'C')
        manager = FaceManager()
        manager.list.item(0).setSelected(True)
        with mock.patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Yes):
            manager.remove_selected()
        data = enroll.load_owner()
        self.assertEqual(list(data['names']), ['B','B','C','C'])
        self.assertEqual(set(data['people']), {1,2})
        self.assertEqual((config.FACES_DIR / 'person_2.png').read_bytes(), b'C')
        self.assertFalse((config.FACES_DIR / 'person_0.png').exists())

    def test_rename_persists_every_sample_label(self):
        from PyQt6.QtWidgets import QInputDialog
        from gui.face_manager import FaceManager
        enroll.add_face(np.ones((3,128), np.float32), 'Before')
        manager = FaceManager()
        manager.list.item(0).setSelected(True)
        with mock.patch.object(QInputDialog, 'getText', return_value=('After', True)):
            manager.rename_selected()
        self.assertEqual(list(enroll.load_owner()['names']), ['After'] * 3)

    def test_cancel_during_background_camera_setup_releases_late_camera(self):
        import threading
        from gui.enrollment_wizard import EnrollmentWizard
        wizard = EnrollmentWizard()
        wizard._show_person_step()
        ready, proceed = threading.Event(), threading.Event()
        camera = mock.Mock()
        def initialize():
            ready.set()
            proceed.wait(2)
        with mock.patch.object(guard, 'initialize_models', side_effect=initialize), \
             mock.patch.object(guard, 'open_camera', return_value=(camera, 0)):
            wizard._start_camera()
            self.assertTrue(ready.wait(1))
            wizard.reject()
            self.assertTrue(wizard._closing)
            proceed.set()
            self.assertTrue(wizard._worker.wait(2000))
            support.APP.processEvents()
        camera.release.assert_called_once()
        self.assertFalse(wizard.timer.isActive())

    def test_cancel_button_and_escape_release_camera(self):
        from gui.enrollment_wizard import EnrollmentWizard
        wizard = EnrollmentWizard()
        camera = mock.Mock()
        wizard.cap = camera
        wizard.timer.start(125)
        wizard.reject()
        camera.release.assert_called_once()
        self.assertFalse(wizard.timer.isActive())

    def test_multi_face_enrollment_is_rejected(self):
        from gui.enrollment_wizard import EnrollmentWizard
        wizard = EnrollmentWizard()
        wizard._show_person_step()
        detector = mock.Mock()
        detector.detect.return_value = (None, np.array([row(), row(OTHER)]))
        with mock.patch.object(guard, 'FACE_DET', detector):
            wizard._update_preview_and_quality(FRAME)
        self.assertIsNone(wizard._face_row)
        self.assertIn('exactly one', wizard.lblQuality.text())
        wizard.reject()

    def test_dashboard_has_one_enrollment_location_and_responsive_layout(self):
        from gui.main_window import SentinelFaceApp
        window = SentinelFaceApp()
        window.resize(720, 540)
        window.show()
        support.APP.processEvents()
        self.assertNotIn('Enroll Faces', window.navButtons)
        self.assertEqual(list(window.navButtons), ['Dashboard', 'Manage Faces'])
        window._manage_faces()
        support.APP.processEvents()
        self.assertEqual(window.pages.currentIndex(), 1)
        self.assertLessEqual(window.minimumSizeHint().width(), 720)
        window.hide()
        window.deleteLater()

    def test_atomic_settings_failure_is_visible(self):
        from gui import settings_store
        with mock.patch.object(settings_store, 'SETTINGS_PATH', Path(self.temp.name)/'settings.json'), \
             mock.patch('security.os.replace', side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                settings_store.save_settings({})

class RecordingResourceTests(unittest.TestCase):
    def test_partial_writer_initialization_releases_open_writer(self):
        camera_writer = mock.Mock()
        recorder = guard.Recorder(Path(tempfile.gettempdir()))
        with mock.patch.object(guard, 'AudioRecorder'), \
             mock.patch.object(guard.cv2, 'VideoWriter', side_effect=[camera_writer, RuntimeError('codec failed')]):
            with self.assertRaises(RuntimeError):
                recorder.start(FRAME)
        camera_writer.release.assert_called_once()
        self.assertFalse(recorder.active)

    def test_microphone_close_is_attempted_even_if_stop_fails(self):
        audio = guard.AudioRecorder()
        stream = mock.Mock()
        stream.stop.side_effect = RuntimeError('device disconnected')
        audio.stream = stream
        self.assertIsNone(audio.finish(Path(tempfile.gettempdir()), 'test'))
        stream.close.assert_called_once()
        self.assertIsNone(audio.stream)

    def test_real_opencv_recording_can_be_reopened(self):
        import cv2
        with tempfile.TemporaryDirectory() as folder:
            recorder = guard.Recorder(Path(folder))
            with mock.patch.object(guard, 'AudioRecorder') as audio:
                audio.return_value.finish.return_value = None
                recorder.start(FRAME)
                origin = recorder._t0
                for index in range(1, 41):
                    with mock.patch('guard.time.monotonic', return_value=origin + index / 20):
                        recorder.write_cam(FRAME)
                path = recorder.cam_path
                recorder.stop()
            # Media is encrypted at rest; readers use a decrypted temp copy.
            with media_crypto.readable_path(path) as readable:
                camera = cv2.VideoCapture(str(readable))
                try:
                    self.assertTrue(camera.isOpened())
                    self.assertTrue(camera.read()[0])
                    self.assertGreaterEqual(camera.get(cv2.CAP_PROP_FRAME_COUNT), 30)
                finally:
                    camera.release()

    def test_short_audio_does_not_truncate_longer_video(self):
        import cv2
        import wave
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            video = path/'camera.avi'
            writer = cv2.VideoWriter(str(video), cv2.VideoWriter_fourcc(*'MJPG'), 20, (64,64))
            try:
                for _ in range(40):
                    writer.write(np.full((64,64,3), 100, np.uint8))
            finally:
                writer.release()
            wav = path/'audio.wav'
            with wave.open(str(wav), 'wb') as output:
                output.setnchannels(1)
                output.setsampwidth(2)
                output.setframerate(8000)
                output.writeframes(bytes(3200))  # 0.2 seconds, video is 2 seconds
            recorder = guard.Recorder(path)
            recorder.cam_path = video
            recorder._mux(wav)
            result = cv2.VideoCapture(str(video.with_suffix('.mp4')))
            try:
                self.assertTrue(result.isOpened())
                self.assertGreaterEqual(result.get(cv2.CAP_PROP_FRAME_COUNT), 38)
            finally:
                result.release()

    def test_snapshot_disk_error_is_not_reported_as_success(self):
        with mock.patch.object(guard.cv2, 'imwrite', return_value=False):
            with self.assertRaises(OSError):
                guard.save_intruder_snapshot(FRAME)

    def test_autostart_disable_removes_fallback_command(self):
        from gui import autostart
        with tempfile.TemporaryDirectory() as folder:
            shortcut = Path(folder)/'SentinelFace.lnk'
            command = shortcut.with_suffix('.cmd')
            shortcut.write_text('shortcut')
            command.write_text('fallback')
            with mock.patch.object(autostart, 'shortcut_path', return_value=shortcut):
                self.assertTrue(autostart.apply(False)[0])
            self.assertFalse(shortcut.exists())
            self.assertFalse(command.exists())


class AtomicPersistenceTests(unittest.TestCase):
    def test_failed_replace_keeps_old_file_and_cleans_unique_temporary(self):
        import security
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'settings.json'
            path.write_bytes(b'original')
            with mock.patch.object(security.os, 'replace', side_effect=OSError('disk full')):
                with self.assertRaises(OSError):
                    security.atomic_write(path, b'new')
            self.assertEqual(path.read_bytes(), b'original')
            self.assertEqual(list(Path(folder).iterdir()), [path])

    def test_encryption_failure_never_overwrites_existing_data(self):
        import security
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'owner.npz'
            path.write_bytes(b'existing encrypted file')
            with mock.patch.object(security, 'seal', side_effect=security.CryptoError('unavailable')):
                with self.assertRaises(security.CryptoError):
                    security.write_payload(path, b'biometric data')
            self.assertEqual(path.read_bytes(), b'existing encrypted file')


if __name__ == '__main__':
    unittest.main()
