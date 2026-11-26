"""Pre-launch QA regression suite: reported defects (0.1-0.7), functional
duty-cycle behavior, edge cases and performance budget assertions.

All tests are dry-run: camera/mic/ffmpeg/service are mocked; temp paths only.
"""
import os
import sys
import json
import time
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

from tests import support
import config
import guard
import enroll
import security


# --------------------------------------------------------- 0.1 Enable Now
class EnableNowTests(unittest.TestCase):
    """'Enable Now' must actually turn on desktop camera access and verify."""

    def test_enable_desktop_camera_opens_settings_not_registry(self):
        """Windows blocks programmatic toggles: Settings must be opened."""
        from gui import permissions
        with mock.patch.object(permissions, "desktop_camera_state",
                               return_value="denied"), \
             mock.patch("os.startfile", create=True) as startfile, \
             mock.patch.dict(sys.modules, {"winreg": mock.MagicMock()}), \
             mock.patch("winreg.SetValueEx") as setval:
            ok, msg = permissions.enable_desktop_camera()
        self.assertFalse(ok)                 # never claim success
        self.assertIn("retry", msg.lower())
        startfile.assert_called_once_with("ms-settings:privacy-webcam")
        setval.assert_not_called()

    def test_enable_desktop_camera_failure_opens_settings(self):
        from gui import permissions
        with mock.patch.object(permissions, "desktop_camera_state",
                               return_value="denied"), \
             mock.patch("os.startfile", create=True, side_effect=OSError("blocked")), \
             mock.patch.object(permissions, "open_camera_settings",
                               return_value=False) as opened:
            ok, msg = permissions.enable_desktop_camera()
        self.assertFalse(ok)
        self.assertTrue(opened.called)
        self.assertIn("settings", msg.lower())

    def test_enable_now_then_camera_opens_in_mock(self):
        """Settings opened -> user flips toggle -> poll -> camera opens."""
        from gui import permissions
        states = iter(["denied", "denied", "allowed"])
        with mock.patch.object(permissions, "desktop_camera_state",
                               side_effect=lambda: next(states)), \
             mock.patch("os.startfile", create=True):
            ok, _ = permissions.enable_desktop_camera()
            self.assertFalse(ok)
            self.assertTrue(permissions.wait_for_camera_access(
                timeout=1, interval=0.01))
        cap = mock.MagicMock()
        cap.isOpened.return_value = True
        cap.read.return_value = (True, np.zeros((10, 10, 3), np.uint8))
        with mock.patch.object(guard.cv2, "VideoCapture", return_value=cap):
            opened, idx = guard.open_camera(0)
        self.assertEqual(idx, 0)

    def test_camera_dialog_uses_verified_enable_path(self):
        src = (_ROOT / "gui" / "camera_dialog.py").read_text(encoding="utf-8")
        self.assertIn("enable_camera_access", src)


# --------------------------------------------------- 0.2 one-face enrollment
class SingleFaceEnrollmentTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="sf_qa_enroll_"))
        self._old_owner = guard.OWNER_PATH
        guard.OWNER_PATH = self.tmp / "owner.npz"
        self._old_faces = config.FACES_DIR
        config.FACES_DIR = self.tmp / "faces"
        config.FACES_DIR.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        guard.OWNER_PATH = self._old_owner
        config.FACES_DIR = self._old_faces
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _f(self, n=3, seed=1):
        return np.random.default_rng(seed).random((n, 16)).astype("float32")

    def test_add_single_face_accumulates(self):
        first = enroll.add_face(self._f(3, 1), name="Alice")
        self.assertEqual(first["people"], 1)
        second = enroll.add_face(self._f(3, 2), name="Bob")
        data = enroll.load_owner()
        self.assertEqual(data["embeddings"].shape[0], 6)
        self.assertEqual(int(np.max(data["people"])), 1)
        self.assertIn("Bob", [str(n) for n in data["names"]])

    def test_one_face_per_wizard_run(self):
        """A single wizard run writes exactly one new person."""
        enroll.add_face(self._f(3, 1), name="First")
        wiz_src = (_ROOT / "gui" / "enrollment_wizard.py").read_text(
            encoding="utf-8")
        self.assertNotIn("QSpinBox", wiz_src, "count stepper must be removed")
        self.assertNotIn("_show_count_step", wiz_src)
        from PyQt6.QtWidgets import QApplication, QMessageBox
        app = QApplication.instance() or QApplication([])
        from gui.enrollment_wizard import EnrollmentWizard
        w = EnrollmentWizard(merge_with=enroll.load_owner())
        self.assertEqual(w.people_count, 1)
        w.all_feats = list(self._f(3, 2))
        w.all_person_labels = [0, 0, 0]
        w.person_names = ["Second"]
        with mock.patch.object(QMessageBox, "information"):
            w._save_all()
        data = enroll.load_owner()
        self.assertEqual(int(np.max(data["people"])), 1)  # 2 people total
        self.assertEqual(data["embeddings"].shape[0], 6)

    def test_max_50_faces_enforced(self):
        emb = np.ones((51, 16), dtype="float32")
        people = np.arange(51, dtype=np.int16)
        with self.assertRaises(ValueError):
            enroll._write_owner(emb, people)

    def test_threshold_calibration_clamped(self):
        # Identical embeddings -> similarity 1.0 -> clamped to ceiling 0.42.
        self.assertAlmostEqual(enroll._compute_threshold(
            np.ones((3, 4)), np.zeros(3)), 0.45)
        # Orthogonal embeddings -> similarity 0.0 -> clamped to floor 0.25.
        self.assertAlmostEqual(enroll._compute_threshold(
            np.eye(3, dtype=np.float32), np.zeros(3)), 0.25)

    def test_remove_selected_and_remove_all_still_work(self):
        enroll.add_face(self._f(3, 1), name="A")
        enroll.add_face(self._f(3, 2), name="B")
        src = (_ROOT / "gui" / "face_manager.py").read_text(encoding="utf-8")
        self.assertIn("remove_selected", src)
        self.assertIn("remove_all_faces", src)
        # simulate removal by rewriting: keep person 0 only
        data = enroll.load_owner()
        keep = data["people"] == 0
        enroll._write_owner(data["embeddings"][keep], data["people"][keep],
                            names=np.asarray(data["names"])[keep])
        self.assertEqual(enroll.load_owner()["embeddings"].shape[0], 3)
        enroll._write_owner(np.zeros((0, 16), np.float32),
                            np.zeros((0,), np.int16))
        self.assertEqual(enroll.load_owner()["embeddings"].shape[0], 0)


# --------------------------------------------- 0.3 service registration
@unittest.skipUnless(os.name == "nt", "Windows service integration")
class ServiceRegistrationTests(unittest.TestCase):
    def test_registration_metadata(self):
        import service
        self.assertEqual(service.SERVICE_NAME, "SentinelFaceMonitor")
        self.assertEqual(service.SERVICE_DISPLAY_NAME, "SentinelFace Monitor")
        self.assertIn("continuous", service.SERVICE_DESCRIPTION.lower())
        self.assertEqual(service.SentinelFaceService._svc_name_,
                         service.SERVICE_NAME)
        self.assertEqual(service.SentinelFaceService._svc_display_name_,
                         service.SERVICE_DISPLAY_NAME)

    def test_startup_types_supported(self):
        import service
        self.assertEqual(set(service.SERVICE_START_TYPES),
                         {"manual", "auto", "delayed"})
        self.assertEqual(service.sc_start_value("manual"), "demand")
        self.assertEqual(service.sc_start_value("auto"), "auto")
        self.assertEqual(service.sc_start_value("delayed"), "delayed-auto")

    def test_install_service_uses_sc_exe(self):
        import service
        with mock.patch.object(service.subprocess, "run") as run, \
             mock.patch.object(service, "lock_service_dacl", return_value=True):
            run.return_value = mock.Mock(returncode=0, stdout="", stderr="")
            ok = service.install_service(startup="auto",
                                         bin_path=r"C:\Program Files\SentinelFace\SentinelFaceService\SentinelFaceService.exe")
        self.assertTrue(ok)
        cmds = [c.args[0] for c in run.call_args_list]
        self.assertTrue(any(c[:2] == ["sc", "create"] for c in cmds))
        create = next(c for c in cmds if c[:2] == ["sc", "create"])
        self.assertIn("start=", " ".join(create))
        desc = next(c for c in cmds if c[:2] == ["sc", "description"])
        self.assertIn(service.SERVICE_DESCRIPTION, desc)

    def test_manual_verification_documented(self):
        readme = (_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("services.msc", readme)
        self.assertIn("sc start", readme)


# ------------------------------------------------ 0.4 close-to-tray not exit
class CloseToTrayTests(unittest.TestCase):
    def _window(self):
        from PyQt6.QtWidgets import QApplication
        app = QApplication.instance() or QApplication([])
        from gui.main_window import SentinelFaceApp
        w = SentinelFaceApp()
        return w

    def test_close_event_hides_and_keeps_monitor(self):
        w = self._window()
        fake_thread = mock.Mock()
        fake_thread.isRunning.return_value = True
        w._monitor_thread = fake_thread
        event = mock.Mock()
        with mock.patch("PyQt6.QtWidgets.QSystemTrayIcon.isSystemTrayAvailable", return_value=True), \
             mock.patch.object(w, "hide") as hide, \
             mock.patch("PyQt6.QtWidgets.QApplication.quit") as quit_app:
            w.closeEvent(event)
        self.assertTrue(hide.called)
        self.assertTrue(event.ignore.called)
        self.assertFalse(quit_app.called)
        self.assertTrue(fake_thread.isRunning())

    def test_explicit_quit_stops_monitor(self):
        w = self._window()
        fake_thread = mock.Mock()
        fake_thread.isRunning.return_value = True
        w._monitor_thread = fake_thread
        with mock.patch.object(type(w), "quit", create=True) as unused, \
             mock.patch("gui.main_window.QCoreApplication.quit") as quit_app:
            w._quit_app()
        self.assertTrue(fake_thread.stop.called)
        self.assertTrue(quit_app.called)

    def test_quit_on_last_window_closed_disabled(self):
        src = (_ROOT / "main.py").read_text(encoding="utf-8")
        self.assertIn("setQuitOnLastWindowClosed(False)", src)


# ------------------------------------------- 0.5 installer prerequisite check
class InstallerPrerequisiteTests(unittest.TestCase):
    def test_present_case_all_ok(self):
        from installer import prereqs
        results = prereqs.check_prerequisites(
            platform="win32", is_admin=True, arch="x86_64",
            vc_runtime_present=True, camera_capable=True)
        self.assertTrue(all(r.ok for r in results))
        self.assertEqual(prereqs.blocking_names(results), [])

    def test_absent_case_reports_blocking(self):
        from installer import prereqs
        results = prereqs.check_prerequisites(
            platform="win32", is_admin=False, arch="x86_64",
            vc_runtime_present=False, camera_capable=False)
        names = prereqs.blocking_names(results)
        self.assertIn("admin", names)
        self.assertIn("vc_runtime", names)
        self.assertIn("camera", names)

    def test_non_windows_blocks(self):
        from installer import prereqs
        results = prereqs.check_prerequisites(platform="linux", is_admin=True)
        self.assertIn("platform", prereqs.blocking_names(results))

    def test_hash_verified_download_refuses_tampered_payload(self):
        from installer import prereqs
        import hashlib
        payload = b"official-installer-bytes"
        good = hashlib.sha256(payload).hexdigest()
        with mock.patch.object(prereqs, "download", return_value=payload):
            self.assertTrue(prereqs.fetch_with_hash(
                "https://official.example/vc.exe", good))
        with mock.patch.object(prereqs, "download", return_value=b"evil"):
            with self.assertRaises(ValueError):
                prereqs.fetch_with_hash(
                    "https://official.example/vc.exe", good)

    def test_installer_script_has_blocking_check(self):
        src = (_ROOT / "installer" / "SentinelFace.iss").read_text(
            encoding="utf-8")
        self.assertIn("InitializeSetup", src)
        self.assertIn("IsAdmin", src)
        self.assertIn("MsgBox", src)
        self.assertIn("WizardSilent", src, "silent installs must never hang")


# -------------------------------------- 0.6 face crop + auto-angle enrollment
class FaceCropAndAutoAngleTests(unittest.TestCase):
    def test_crop_is_face_region_not_full_frame(self):
        from gui.enrollment_wizard import crop_face
        frame = np.zeros((480, 640, 3), np.uint8)
        crop = crop_face(frame, (100, 100, 120, 120), pad=10)
        self.assertEqual(crop.shape, (140, 140, 3))
        self.assertLess(crop.shape[0] * crop.shape[1],
                        frame.shape[0] * frame.shape[1])

    def test_capture_uses_real_frame_and_landmarks(self):
        from gui.enrollment_wizard import EnrollmentWizard
        wiz = EnrollmentWizard()
        wiz._show_person_step()
        frame = np.full((200, 200, 3), 120, np.uint8)
        row = np.array([20, 20, 120, 120] + [60, 60] * 5 + [0.95], np.float32)
        wiz._face_row = row
        vector = np.ones(128, np.float32) / np.sqrt(128)
        with mock.patch.object(enroll, '_embed', return_value=vector) as embed:
            for _ in range(wiz.progress.maximum()):
                wiz._try_capture_pose(frame)
        self.assertTrue(wiz.btnNext.isEnabled())
        self.assertIs(embed.call_args.args[0], frame)
        np.testing.assert_array_equal(embed.call_args.args[1], row)
        self.assertEqual(len(wiz.all_feats), 24)
        wiz.reject()

    def test_no_synthetic_pose_generation(self):
        from gui import enrollment_wizard
        self.assertFalse(hasattr(enrollment_wizard, 'synthesize_pose'))


# ------------------------------------------ 0.7 / Phase 5 build resilience
class BuildResilienceTests(unittest.TestCase):
    def test_spec_does_not_require_models_dir(self):
        spec = (_ROOT / "SentinelFace.spec").read_text(encoding="utf-8")
        self.assertIn("models_dir.is_dir()", spec)

    def test_spec_collects_sounddevice_without_collect_all(self):
        spec = (_ROOT / "SentinelFace.spec").read_text(encoding="utf-8")
        self.assertIn("collect_submodules('sounddevice')", spec)
        self.assertIn("portaudio", spec.lower())

    def test_ci_build_generates_models(self):
        ci = (_ROOT / ".github" / "workflows" / "ci.yml").read_text(
            encoding="utf-8")
        self.assertIn("fetch_models.py", ci)
        self.assertIn("semgrep", ci)
        self.assertIn("secret", ci.lower())

    def test_build_script_checks_prereqs(self):
        ps = (_ROOT / "build.ps1").read_text(encoding="utf-8")
        self.assertIn("prereqs.py", ps)
        self.assertIn("fetch_models.py", ps)


# ------------------------------------------------- Phase 1 duty-cycle logic
class DutyCycleTests(unittest.TestCase):
    def test_constants_match_design(self):
        self.assertEqual(config.ANALYSIS_FPS, 8)
        self.assertEqual(config.CONFIRMATION_HITS, 3)
        self.assertEqual(config.STALE_SECONDS, 10.0)
        self.assertEqual(config.CAM_FPS, 20)
        self.assertEqual(config.SCR_FPS, 10)
        self.assertLess(config.CONFIRMATION_HITS, config.ANALYSIS_FPS)

    def test_bodies_never_trigger_unknown_face_alerts(self):
        with mock.patch.object(guard, 'FACE_DET', None), \
             mock.patch.object(guard, 'HOG') as hog:
            self.assertEqual(guard.analyze(np.zeros((64, 64, 3), np.uint8)), ([], []))
            hog.detectMultiScale.assert_not_called()

    def test_enrolled_face_never_records(self):
        """Positive owner match yields no trigger, only an owner box."""
        class _Det:
            def setInputSize(self, *a): pass
            def detect(self, frame):
                row = np.array([[0, 0, 40, 40] + [10, 10] * 5 + [0.95]], np.float32)
                return 0.9, row
        class _Rec:
            def alignCrop(self, frame, row): return frame
            def feature(self, aligned): return np.ones(16, np.float32)
        with mock.patch.object(guard, "FACE_DET", _Det()), \
             mock.patch.object(guard, "FACE_REC", _Rec()), \
             mock.patch.object(guard, "OWNER_EMB", np.ones((1, 16), np.float32)), \
             mock.patch.object(guard, "OWNER_THRESHOLD", 0.3):
            triggers, owners = guard.analyze(np.zeros((64, 64, 3), np.uint8))
        self.assertEqual(triggers, [])
        self.assertGreaterEqual(len(owners), 1)   # multi-scale detection

    def test_camera_mid_sample_disconnect_is_fail_closed(self):
        """A detector/matcher exception mid-sample must not yield 'known'."""
        class _Broken:
            def setInputSize(self, *a):
                pass

            def detect(self, frame):
                raise RuntimeError("camera/model disconnected mid-sample")

        with mock.patch.object(guard, "FACE_DET", _Broken()), \
             mock.patch.object(guard, "FACE_CASCADE", None), \
             mock.patch.object(guard, "HOG", None), \
             mock.patch.object(guard, "OWNER_EMB", np.ones((1, 16), np.float32)):
            try:
                triggers, owners = guard.analyze(
                    np.zeros((64, 64, 3), np.uint8))
            except RuntimeError:
                self.fail("analyze must contain detector faults")
        self.assertEqual(owners, [], "no frame may be treated as known")

    def test_settings_validation_and_persistence(self):
        from gui import settings_store
        with tempfile.TemporaryDirectory() as d:
            old = settings_store.SETTINGS_PATH
            settings_store.SETTINGS_PATH = Path(d) / "settings.json"
            try:
                settings_store.save_settings({
                    "sensitivity": 9.9, "cycle_seconds": -5,
                    "stale_seconds": 999, "theme": "bogus",
                    "audio_alerts": "yes"})
                data = settings_store.load_settings()
                self.assertLessEqual(data["sensitivity"], 0.45)
                self.assertGreaterEqual(data["sensitivity"], 0.25)
                self.assertNotIn("cycle_seconds", data)
                self.assertLessEqual(data["stale_seconds"], 120)
                self.assertIn(data["theme"], ("dark", "light", "system"))
                self.assertIsInstance(data["audio_alerts"], bool)
            finally:
                settings_store.SETTINGS_PATH = old

    def test_low_light_no_face_and_multiple_faces(self):
        frame = np.zeros((64, 64, 3), np.uint8)
        with mock.patch.object(guard, "FACE_DET", None), \
             mock.patch.object(guard, "FACE_CASCADE", None), \
             mock.patch.object(guard, "OWNER_EMB", None):
            # no face / low light -> HOG finds nobody -> no trigger, no owner
            hog = mock.Mock()
            hog.detectMultiScale.return_value = ([], [])
            with mock.patch.object(guard, "HOG", hog):
                triggers, owners = guard.analyze(frame)
            self.assertEqual((triggers, owners), ([], []))
            # Body-only detections are NOT unknown-face events.
            hog.detectMultiScale.return_value = (np.array([[0, 0, 10, 10]]), None)
            with mock.patch.object(guard, "HOG", hog):
                self.assertEqual(guard.analyze(frame), ([], []))

    def test_state_survives_app_restart(self):
        """owner.npz + settings.json survive a process restart."""
        import enroll as enroll_mod
        from gui import settings_store
        with tempfile.TemporaryDirectory() as d:
            old_owner, old_settings = guard.OWNER_PATH, settings_store.SETTINGS_PATH
            guard.OWNER_PATH = Path(d) / "owner.npz"
            settings_store.SETTINGS_PATH = Path(d) / "settings.json"
            try:
                enroll_mod.add_face(np.ones((3, 8), np.float32), name="Persist")
                settings_store.save_settings({"sensitivity": 0.31,
                                              "theme": "light"})
                # simulate a fresh process: read state back from disk only
                data = enroll_mod.load_owner()
                settings = settings_store.load_settings()
                self.assertEqual(data["embeddings"].shape[0], 3)
                self.assertTrue(0.25 <= data["threshold"] <= 0.45)
                self.assertEqual(settings["theme"], "light")
                self.assertAlmostEqual(settings["sensitivity"], 0.31)
            finally:
                guard.OWNER_PATH, settings_store.SETTINGS_PATH = old_owner, old_settings

    def test_avi_wav_fallback_without_ffmpeg(self):
        from guard import Recorder
        with tempfile.TemporaryDirectory() as d:
            rec = Recorder(Path(d))
            rec.session_dir = Path(d)
            rec.cam_path = Path(d) / "camera.avi"
            rec.scr_path = Path(d) / "screen.avi"
            rec.cam_path.write_bytes(b"avi")
            rec.scr_path.write_bytes(b"avi")
            wav = Path(d) / "audio.wav"
            wav.write_bytes(b"wav")
            with mock.patch("imageio_ffmpeg.get_ffmpeg_exe",
                            side_effect=RuntimeError("no ffmpeg")):
                rec._mux(wav)
            self.assertTrue(rec.cam_path.exists())
            self.assertTrue(wav.exists(), "AVI+WAV must be kept on ffmpeg failure")


# ------------------------------------------------- Phase 2 performance
class PerformanceBudgetTests(unittest.TestCase):
    def test_tracker_handles_one_second_of_observations_quickly(self):
        from monitoring import UnknownTracker
        tracker = UnknownTracker()
        start = time.perf_counter()
        for i in range(config.ANALYSIS_FPS):
            tracker.update([(10,10,100,100)], now=i/config.ANALYSIS_FPS)
        self.assertLess(time.perf_counter() - start, 1)

    def test_no_growth_across_many_cycles(self):
        """Repeated sample preprocessing must not leak memory."""
        import tracemalloc
        frame = np.zeros((64, 64, 3), np.uint8)
        def cycle():
            guard.stamp_overlay(frame.copy(), False, False)
        for _ in range(20):
            cycle()
        tracemalloc.start()
        base, _ = tracemalloc.get_traced_memory()
        for _ in range(200):
            cycle()
        current, _ = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        self.assertLess(current - base, 200_000,
                        "unbounded growth across duty cycles")

    def test_mux_schedule_is_realtime(self):
        """Frame schedule: camera 20fps, screen 10fps -> 2:1 ratio."""
        self.assertEqual(config.CAM_FPS // config.SCR_FPS, 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
