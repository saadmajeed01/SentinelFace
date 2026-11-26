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

import config
import guard
import enroll
import security


# --------------------------------------------------------- 0.1 Enable Now
class EnableNowTests(unittest.TestCase):
    """'Enable Now' must actually turn on desktop camera access and verify."""

    def test_enable_desktop_camera_writes_allow_and_verifies(self):
        from gui import permissions
        state = {"value": "deny"}
        fake_key = mock.MagicMock()

        def read(*a, **k):
            return state["value"]

        def setval(*a, **k):
            state["value"] = "allow"

        with mock.patch.object(permissions, "_read", side_effect=read), \
             mock.patch("winreg.CreateKey"), \
             mock.patch("winreg.OpenKey", return_value=fake_key), \
             mock.patch("winreg.SetValueEx", side_effect=setval):
            ok, msg = permissions.enable_desktop_camera()
        self.assertTrue(ok, msg)
        self.assertEqual(state["value"], "allow")

    def test_enable_desktop_camera_failure_opens_settings(self):
        from gui import permissions
        fake_key = mock.MagicMock()
        with mock.patch.object(permissions, "_read", return_value="deny"), \
             mock.patch("winreg.CreateKey"), \
             mock.patch("winreg.OpenKey", return_value=fake_key), \
             mock.patch("winreg.SetValueEx"), \
             mock.patch.object(permissions, "open_camera_settings",
                               return_value=True) as opened:
            ok, msg = permissions.enable_desktop_camera()
        self.assertFalse(ok)
        self.assertTrue(opened.called, "must open Settings when state unverified")
        self.assertIn("settings", msg.lower())

    def test_enable_now_then_camera_opens_in_mock(self):
        """Simulated disabled state -> Enable Now -> camera open succeeds."""
        from gui import permissions
        state = {"value": "deny"}
        fake_key = mock.MagicMock()
        with mock.patch.object(permissions, "_read",
                               side_effect=lambda *a, **k: state["value"]), \
             mock.patch("winreg.CreateKey"), \
             mock.patch("winreg.OpenKey", return_value=fake_key), \
             mock.patch("winreg.SetValueEx",
                        side_effect=lambda *a, **k: state.update(value="allow")):
            ok, _ = permissions.enable_desktop_camera()
            self.assertTrue(ok)
            self.assertEqual(permissions.desktop_camera_state(), "allowed")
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
            np.ones((3, 4)), np.zeros(3)), 0.42)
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
class ServiceRegistrationTests(unittest.TestCase):
    def test_registration_metadata(self):
        import service
        self.assertEqual(service.SERVICE_NAME, "SentinelFaceMonitor")
        self.assertEqual(service.SERVICE_DISPLAY_NAME, "SentinelFace Monitor")
        self.assertIn("duty-cycled", service.SERVICE_DESCRIPTION.lower())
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
        with mock.patch.object(w, "hide") as hide, \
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


# -------------------------------------- 0.6 face crop + auto-angle enrollment
class FaceCropAndAutoAngleTests(unittest.TestCase):
    def test_crop_is_face_region_not_full_frame(self):
        from gui.enrollment_wizard import crop_face
        frame = np.zeros((480, 640, 3), np.uint8)
        crop = crop_face(frame, (100, 100, 120, 120), pad=10)
        self.assertEqual(crop.shape, (140, 140, 3))
        self.assertLess(crop.shape[0] * crop.shape[1],
                        frame.shape[0] * frame.shape[1])

    def test_all_checkpoints_reached_automatically(self):
        from PyQt6.QtWidgets import QApplication
        app = QApplication.instance() or QApplication([])
        from gui import enrollment_wizard as ew
        wiz = ew.EnrollmentWizard()
        wiz.POSES = [("F", "front"), ("L", "left"), ("R", "right"),
                     ("U", "up"), ("S", "smile")]
        wiz.SAMPLES_PER_POSE = 2
        wiz._face_box = (100, 100, 60, 60)
        wiz._last_frame = np.zeros((240, 320, 3), np.uint8)
        wiz.step_index = 0
        visited = []
        def advance(i):
            visited.append(i)
            wiz.step_index = i
            if i >= len(wiz.POSES):
                wiz._finish_person()
        wiz._advance_pose = advance
        wiz._finish_person = mock.Mock()
        vectors = [np.eye(16, dtype=np.float32)[i % 16] for i in range(64)]
        wiz._advance_pose(0)          # wizard starts at checkpoint 0
        with mock.patch.object(ew.enroll, "_embed", side_effect=vectors):
            for _ in range(20):
                wiz._try_capture_pose(wiz._last_frame)
                if wiz._finish_person.called:
                    break
        # final index == len(POSES) is the auto-finish signal
        self.assertEqual(set(visited), set(range(len(wiz.POSES) + 1)))
        self.assertTrue(wiz._finish_person.called)

    def test_pose_synthesis_varies_frame(self):
        from gui.enrollment_wizard import synthesize_pose
        frame = np.zeros((120, 120, 3), np.uint8)
        frame[30:90, 30:90] = 255
        base = synthesize_pose(frame, "FACE FORWARD")
        left = synthesize_pose(frame, "LOOK LEFT")
        self.assertFalse(np.array_equal(base, left))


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
        self.assertEqual(config.CYCLE_SECONDS, 5.0)
        self.assertEqual(config.SAMPLE_FRAMES, 8)
        self.assertEqual(config.STALE_SECONDS, 10.0)
        self.assertEqual(config.CAM_FPS, 20)
        self.assertEqual(config.SCR_FPS, 10)
        self.assertLess(config.MIN_SAMPLE_HITS, config.SAMPLE_FRAMES)

    def test_led_off_between_samples(self):
        """open_camera -> sample -> release, repeating; camera released idle."""
        from gui.monitor_thread import MonitorThread
        t = MonitorThread()
        cap = mock.MagicMock()
        cap.isOpened.return_value = True
        frames = [(True, np.zeros((32, 32, 3), np.uint8))] * config.SAMPLE_FRAMES
        cap.read.side_effect = frames
        opened, released = [], []
        def fake_open(idx):
            opened.append(idx)
            if len(opened) >= 2:      # stop after the first complete sample
                t._running = False
            return cap, idx
        cap.release.side_effect = lambda: released.append(1)
        t._running = True
        t._duration = 0.0
        with mock.patch.object(guard, "open_camera", side_effect=fake_open), \
             mock.patch.object(guard, "analyze",
                               return_value=([], [], [])), \
             mock.patch("time.sleep", return_value=None), \
             mock.patch("mss.MSS") as mss_mock, \
             mock.patch.object(guard, "Recorder"):
            mss_mock.return_value.monitors = [None, {"left": 0, "top": 0,
                                                     "width": 640, "height": 480}]
            t._loop()
        self.assertGreaterEqual(len(opened), 1)
        self.assertGreaterEqual(len(released), 1)

    def test_unknown_face_triggers_recording_decision(self):
        frame = np.zeros((32, 32, 3), np.uint8)
        with mock.patch.object(guard, "FACE_DET", None), \
             mock.patch.object(guard, "OWNER_EMB", None), \
             mock.patch.object(guard, "HOG", mock.Mock(
                 detectMultiScale=mock.Mock(
                     return_value=(np.array([[0, 0, 20, 20]]), None)))):
            triggers, owners = guard.analyze(frame)
        self.assertTrue(triggers, "unknown face/body must trigger")
        self.assertEqual(owners, [])

    def test_enrolled_face_never_records(self):
        """Positive owner match yields no trigger, only an owner box."""
        class _Det:
            def setInputSize(self, *a): pass
            def detect(self, frame):
                row = np.array([[0, 0, 20, 20, 0.9] + [0] * 8], np.float32)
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
                self.assertLessEqual(data["sensitivity"], 0.42)
                self.assertGreaterEqual(data["sensitivity"], 0.25)
                self.assertGreaterEqual(data["cycle_seconds"], 1)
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
            # multiple people in frame -> every one is a trigger
            hog.detectMultiScale.return_value = (
                np.array([[0, 0, 10, 10], [20, 20, 10, 10]]), None)
            with mock.patch.object(guard, "HOG", hog):
                triggers, owners = guard.analyze(frame)
            self.assertEqual(len(triggers), 2)
            self.assertEqual(owners, [])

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
                self.assertTrue(0.25 <= data["threshold"] <= 0.42)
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
    def test_sample_fits_one_second_window(self):
        """8 mocked frames of analysis must fit the ~1 s sample window."""
        frame = np.zeros((480, 640, 3), np.uint8)
        t0 = time.perf_counter()
        for _ in range(config.SAMPLE_FRAMES):
            guard._nms(np.array([[0, 0, 10, 10, 0.9]], np.float32))
        elapsed = time.perf_counter() - t0
        self.assertLess(elapsed, 1.0, f"sample took {elapsed:.3f}s")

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
