"""Security & robustness tests: fail-closed behavior, encryption at rest,
model integrity pinning, tamper detection, ACL hardening, data erasure,
camera-error handling and logging hygiene.

Runs fully offline with mocked camera — no real hardware is touched.
Temp data only (never %LOCALAPPDATA% or Program Files).

Run with:  python -m unittest discover -s tests -v
"""

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import numpy as np

from tests import support
import config
import guard
import security


class TempSandbox(unittest.TestCase):
    """Isolated temp dir + patched guard/security paths (temp-only I/O)."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="sf_sec_"))
        self._patched = {}
        self._set(guard, "OWNER_PATH", self.tmp / "owner.npz")
        self._set(guard, "PID_FILE", self.tmp / "guard.pid")
        self._set(guard, "RECORD_DIR", self.tmp / "Recordings")
        self._set(guard, "SNAPSHOTS_DIR", self.tmp / "snapshots")
        self._set(guard, "LOG_FILE", self.tmp / "guard.log")
        self._set(security, "APP_DIR", self.tmp)
        self._set(security, "AUDIT_LOG", self.tmp / "audit.log")
        self._set(security, "STATE_FILE", self.tmp / "state.json")
        for d in (guard.RECORD_DIR, guard.SNAPSHOTS_DIR):
            d.mkdir(parents=True, exist_ok=True)

    def _set(self, obj, name, value):
        self._patched.setdefault(obj, {})[name] = getattr(obj, name)
        setattr(obj, name, value)

    def tearDown(self):
        for obj, attrs in self._patched.items():
            for name, value in attrs.items():
                setattr(obj, name, value)
        shutil.rmtree(self.tmp, ignore_errors=True)


# ------------------------------------------------------------------ fail-closed
class _BoomDetector:
    """Face detector whose detect() always raises."""

    def setInputSize(self, *a, **kw):
        pass

    def detect(self, frame):
        raise RuntimeError("simulated detector crash")


class _BoomRecognizer:
    """Face recognizer whose alignCrop() always raises."""

    def alignCrop(self, frame, row):
        raise RuntimeError("simulated recognizer crash")


class FailClosedAnalysisTests(unittest.TestCase):
    """A broken detector/recognizer must NEVER classify a frame as known."""

    def setUp(self):
        self._state = (guard.FACE_DET, guard.FACE_REC, guard.OWNER_EMB,
                       guard.OWNER_THRESHOLD, guard.FACE_CASCADE, guard.HOG)
        self.frame = np.zeros((240, 320, 3), dtype=np.uint8)

    def tearDown(self):
        (guard.FACE_DET, guard.FACE_REC, guard.OWNER_EMB,
         guard.OWNER_THRESHOLD, guard.FACE_CASCADE, guard.HOG) = self._state

    def test_detector_crash_yields_no_owner_boxes(self):
        guard.FACE_DET = _BoomDetector()
        guard.OWNER_EMB = np.ones((1, 128), dtype=np.float32)  # owner enrolled
        guard.FACE_CASCADE = None
        guard.HOG = None
        triggers, owners = guard.analyze(self.frame)
        self.assertEqual(owners, [], "crashing detector must not mark known")

    def test_recognizer_crash_treats_face_as_unknown(self):
        # YuNet finds a face, but the recognizer blows up: the face must
        # land in triggers (record it), never in owners (ignore it).
        class _OneFace(_BoomDetector):
            def detect(self, frame):
                row = np.array([[10, 10, 50, 50] + [20, 20] * 5 + [0.95]],
                               dtype=np.float32)
                return 0.9, row

        guard.FACE_DET = _OneFace()
        guard.FACE_REC = _BoomRecognizer()
        guard.OWNER_EMB = np.ones((1, 128), dtype=np.float32)
        triggers, owners = guard.analyze(self.frame)
        self.assertEqual(owners, [], "recognizer failure must not mark known")
        self.assertGreaterEqual(
            len(triggers), 1,
            "the face must be recorded instead (multi-scale may find 2)")

    def test_analyze_never_raises_on_garbage_frame(self):
        guard.FACE_DET = None
        guard.OWNER_EMB = None
        for bad in (None, np.zeros((0, 0, 3), dtype=np.uint8),
                    np.zeros((10, 10), dtype=np.uint8)):
            with self.subTest(frame=type(bad).__name__):
                try:
                    guard.analyze(bad)
                except Exception as exc:      # pragma: no cover
                    self.fail(f"analyze raised on garbage frame: {exc}")

    def test_owner_score_without_recognizer_is_negative(self):
        guard.FACE_REC = None
        guard.OWNER_EMB = np.ones((1, 128), dtype=np.float32)
        self.assertEqual(guard.owner_score(self.frame), -1.0)

    def test_match_owner_false_when_no_owner_data(self):
        guard.OWNER_EMB = None
        guard.FACE_REC = None
        matched, sim = guard._match_owner(self.frame, np.zeros(15), 0.3)
        self.assertFalse(matched)
        self.assertEqual(sim, -1.0)

    def test_load_owner_embeds_corrupt_file_returns_none(self):
        with tempfile.NamedTemporaryFile(delete=False, suffix=".npz") as fh:
            fh.write(b"this is not a valid sealed npz payload")
            path = fh.name
        try:
            emb, thr = guard._load_owner_embeds(path)
            self.assertIsNone(emb, "corrupt owner data must fail closed")
            self.assertEqual(thr, 0.0)
        finally:
            os.unlink(path)

    def test_detection_ready_flag_is_boolean(self):
        self.assertIsInstance(guard.detection_ready(), bool)


# ------------------------------------------------------- encryption at rest
class OwnerEncryptionAtRestTests(TempSandbox):
    """owner.npz must never contain plaintext biometric PII."""

    def _write(self, names=("OwnerPerson",)):
        import enroll
        emb = np.random.default_rng(3).random((3, 16)).astype("float32")
        people = np.zeros(3, dtype=np.int16)
        return enroll._write_owner(emb, people, names=[names[0]] * len(people))

    def test_owner_file_is_sealed_not_plaintext(self):
        self._write()
        raw = guard.OWNER_PATH.read_bytes()
        self.assertTrue(security.is_sealed(raw), "owner.npz must be DPAPI-sealed")
        self.assertNotIn(b"OwnerPerson", raw, "name leaked to disk")
        self.assertFalse(raw[:2] == b"PK", "npz must not be a plain zip")

    def test_roundtrip_after_unseal(self):
        import enroll
        self._write(("SealedName",))
        data = enroll.load_owner()
        self.assertIsNotNone(data)
        self.assertEqual(list(data["names"]), ["SealedName"] * 3)
        self.assertEqual(data["embeddings"].shape, (3, 16))

    def test_tampered_owner_file_is_refused(self):
        import enroll
        self._write()
        blob = bytearray(guard.OWNER_PATH.read_bytes())
        blob[len(blob) // 2] ^= 0xFF          # flip a byte inside ciphertext
        guard.OWNER_PATH.write_bytes(bytes(blob))
        self.assertIsNone(enroll.load_owner(),
                          "tampered owner.npz must be refused")

    def test_plaintext_legacy_owner_is_migrated_to_sealed(self):
        import enroll
        # simulate a pre-encryption (legacy) plaintext npz
        buf = io.BytesIO()
        np.savez(buf,
                 embeddings=np.ones((2, 8), dtype="float32"),
                 people=np.zeros(2, dtype="int16"),
                 threshold=np.float32(0.3),
                 names=np.asarray(["LegacyName"]))
        guard.OWNER_PATH.write_bytes(buf.getvalue())
        self.assertFalse(security.is_sealed(guard.OWNER_PATH.read_bytes()))
        data = enroll.load_owner()            # triggers migrate_legacy
        self.assertIsNotNone(data)
        self.assertTrue(security.is_sealed(guard.OWNER_PATH.read_bytes()),
                        "legacy plaintext owner must be re-sealed")
        raw = guard.OWNER_PATH.read_bytes()
        self.assertNotIn(b"LegacyName", raw)

    def test_erasing_owner_leaves_no_data(self):
        import enroll
        self._write()
        (guard.SNAPSHOTS_DIR / "intruder_1.jpg").write_bytes(b"\xff\xd8\xff")
        (guard.RECORD_DIR / "session.wav").write_bytes(b"RIFF")
        result = security.erase_user_data(self.tmp)
        self.assertEqual(result["failed"], [])
        self.assertFalse(guard.OWNER_PATH.exists())
        self.assertFalse((guard.SNAPSHOTS_DIR / "intruder_1.jpg").exists())
        self.assertFalse((guard.RECORD_DIR / "session.wav").exists())
        self.assertIsNone(enroll.load_owner())
        # models (non-personal) survive by default
        (self.tmp / "models").mkdir(exist_ok=True)
        (self.tmp / "models" / "m.onnx").write_bytes(b"x")
        security.erase_user_data(self.tmp, keep_models=True)
        self.assertTrue((self.tmp / "models" / "m.onnx").exists())


# ------------------------------------------------------------ model pinning
class ModelPinningTests(unittest.TestCase):
    """verify_model must refuse anything that does not match the pin."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="sf_model_"))
        self._old_sha = dict(config.MODEL_SHA256)
        self._old_sz = dict(config.MODEL_SIZES)

    def tearDown(self):
        config.MODEL_SHA256.clear()
        config.MODEL_SHA256.update(self._old_sha)
        config.MODEL_SIZES.clear()
        config.MODEL_SIZES.update(self._old_sz)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_missing_model_refused(self):
        ok, reason = security.verify_model(self.tmp / "absent.onnx",
                                           config.YUNET_NAME)
        self.assertFalse(ok)
        self.assertEqual(reason, "missing")

    def test_unpinned_model_refused(self):
        p = self.tmp / "evil.onnx"
        p.write_bytes(b"whatever")
        ok, reason = security.verify_model(p, "evil.onnx")
        self.assertFalse(ok)
        self.assertIn("unpinned", reason)

    def test_tampered_same_size_model_refused(self):
        name = config.YUNET_NAME
        size = config.MODEL_SIZES[name]
        p = self.tmp / name
        p.write_bytes(b"\x00" * size)         # right size, wrong content
        ok, reason = security.verify_model(p, name)
        self.assertFalse(ok)
        self.assertIn("sha256 mismatch", reason)

    def test_truncated_model_refused(self):
        name = config.YUNET_NAME
        p = self.tmp / name
        p.write_bytes(b"\x00" * 100)
        ok, reason = security.verify_model(p, name)
        self.assertFalse(ok)
        self.assertIn("size mismatch", reason)

    def test_correct_bytes_pass_when_pinned(self):
        payload = b"pinned-model-bytes"
        p = self.tmp / "fake.onnx"
        p.write_bytes(payload)
        import hashlib
        config.MODEL_SHA256["fake.onnx"] = hashlib.sha256(payload).hexdigest()
        config.MODEL_SIZES["fake.onnx"] = len(payload)
        ok, reason = security.verify_model(p, "fake.onnx")
        self.assertTrue(ok, reason)

    def test_pins_are_64_hex_chars(self):
        import re
        for name, digest in config.MODEL_SHA256.items():
            with self.subTest(model=name):
                self.assertRegex(digest, r"^[0-9a-f]{64}$")

    def test_guard_refuses_tampered_model_at_startup(self):
        """_verified_find must return None for a tampered model file."""
        name = config.YUNET_NAME
        size = config.MODEL_SIZES[name]
        p = self.tmp / name
        p.write_bytes(b"\x00" * size)
        found = guard._verified_find(name, self.tmp)
        self.assertIsNone(found, "tampered model must not be loadable")


# ------------------------------------------------------- tamper detection
class TamperResistantPidTests(TempSandbox):
    def test_write_and_read_roundtrip(self):
        self.assertTrue(security.write_pid(guard.PID_FILE, 4242))
        self.assertEqual(security.read_pid(guard.PID_FILE), 4242)

    def test_pid_file_is_sealed(self):
        security.write_pid(guard.PID_FILE, 4242)
        self.assertTrue(security.is_sealed(guard.PID_FILE.read_bytes()))

    def test_plaintext_tampering_detected_and_discarded(self):
        security.write_pid(guard.PID_FILE, 4242)
        guard.PID_FILE.write_text("99999")     # attacker rewrites plaintext
        self.assertIsNone(security.read_pid(guard.PID_FILE),
                          "forged plaintext PID must be rejected")
        self.assertFalse(guard.PID_FILE.exists(),
                         "tampered PID file must be discarded")

    def test_garbage_pid_detected(self):
        guard.PID_FILE.write_bytes(b"\x00\x01\x02garbage")
        self.assertIsNone(security.read_pid(guard.PID_FILE))

    def test_missing_pid_returns_none(self):
        self.assertIsNone(security.read_pid(guard.PID_FILE))

    def test_clear_pid_only_removes_own(self):
        security.write_pid(guard.PID_FILE, 4242)
        security.clear_pid(guard.PID_FILE, pid=1111)   # other instance
        self.assertTrue(guard.PID_FILE.exists())
        security.clear_pid(guard.PID_FILE, pid=4242)   # ours
        self.assertFalse(guard.PID_FILE.exists())


# ------------------------------------------------------------- audit hygiene
class AuditLogHygieneTests(TempSandbox):
    def test_audit_writes_single_json_line(self):
        security.audit("unit_event", detail="ok")
        lines = [l for l in security.AUDIT_LOG.read_text(
            encoding="utf-8").splitlines() if l.strip()]
        self.assertTrue(lines)
        entry = json.loads(lines[-1])
        self.assertEqual(entry["event"], "unit_event")
        self.assertIn("ts", entry)

    def test_audit_stores_only_basename_for_paths(self):
        """No absolute user paths may appear in the audit log."""
        secret_path = Path.home() / "SuperSecret" / "biometric.npy"
        security.audit("path_event", target=secret_path)
        blob = security.AUDIT_LOG.read_text(encoding="utf-8")
        self.assertNotIn(str(Path.home()), blob)
        self.assertNotIn("SuperSecret", blob)
        self.assertIn("biometric.npy", blob)   # name kept for diagnostics

    def test_audit_truncates_long_values(self):
        security.audit("long_event", detail="x" * 5000)
        entry = json.loads(security.AUDIT_LOG.read_text(
            encoding="utf-8").splitlines()[-1])
        self.assertLessEqual(len(entry["detail"]), 120)

    def test_state_heartbeat_roundtrip(self):
        security.write_state("running", note="unit")
        state = security.read_state()
        self.assertEqual(state["status"], "running")
        self.assertEqual(state["pid"], os.getpid())


# ------------------------------------------------------------- ACL hardening
class AclHardeningTests(TempSandbox):
    def test_harden_restricted_to_user_and_system(self):
        target = self.tmp / "faces"
        target.mkdir()
        if not security.harden(target):
            self.skipTest("path not visible to icacls (MSIX virtualization)")
        out = security.acl_summary(target)
        self.assertNotIn("BUILTIN\\Users", out,
                         "standard Users group must not have access")
        self.assertNotIn("Everyone", out)
        who = security._current_user()
        self.assertIn(who.lower(), out.lower())
        self.assertIn("SYSTEM", out)

    def test_harden_is_idempotent(self):
        target = self.tmp / "snapshots"
        target.mkdir(exist_ok=True)
        first = security.harden(target)
        second = security.harden(target)
        self.assertEqual(first, second)

    def test_harden_missing_path_returns_false(self):
        self.assertFalse(security.harden(self.tmp / "nope"))


# ------------------------------------------------------- camera fail-closed
class CameraFailClosedTests(unittest.TestCase):
    def test_open_camera_raises_when_no_camera(self):
        """No camera → RuntimeError, never (None, ...) that callers ignore."""
        fake = mock.MagicMock()
        fake.isOpened.return_value = False
        with mock.patch.object(guard.cv2, "VideoCapture", return_value=fake):
            with self.assertRaises(RuntimeError):
                guard.open_camera(0)

    def test_camera_open_but_no_frames_raises(self):
        fake = mock.MagicMock()
        fake.isOpened.return_value = True
        fake.read.return_value = (False, None)
        with mock.patch.object(guard.cv2, "VideoCapture", return_value=fake):
            with self.assertRaises(RuntimeError):
                guard.open_camera(0)

    def test_verify_face_no_args_exits_nonzero(self):
        """verify_face must fail closed (non-zero) when it cannot check."""
        r = subprocess.run(
            [sys.executable, str(Path(_ROOT) / "verify_face.py")],
            capture_output=True, text=True, timeout=120, cwd=_ROOT)
        self.assertNotEqual(r.returncode, 0,
                            "missing args must not report success")

    def test_verify_face_bad_image_exits_nonzero(self):
        r = subprocess.run(
            [sys.executable, str(Path(_ROOT) / "verify_face.py"),
             str(self_tmp_file())],
            capture_output=True, text=True, timeout=120, cwd=_ROOT)
        self.assertNotEqual(r.returncode, 0)


def self_tmp_file():
    p = Path(tempfile.mkdtemp(prefix="sf_vf_")) / "not_a_face.png"
    p.write_bytes(b"not an image")
    return p


# ------------------------------------------------------------ service guard
class ServiceHardeningTests(unittest.TestCase):
    def test_service_sddl_is_system_and_admins_only(self):
        try:
            import service
        except SystemExit as exc:             # pywin32 missing
            self.skipTest(f"service unavailable: {exc}")
        sddl = service.SERVICE_SDDL
        for sid in ("SY", "BA"):              # SYSTEM + Administrators
            self.assertIn(f";;;{sid}", sddl)
        for sid in ("IU", "AU", "BU", "WD"):  # no standard-user access
            self.assertNotIn(f";;;{sid}", sddl)

    def test_is_elevated_returns_bool(self):
        try:
            import service
        except SystemExit as exc:
            self.skipTest(f"service unavailable: {exc}")
        self.assertIsInstance(service.is_elevated(), bool)


# ------------------------------------------------------------- GUI consent
class GuiSecuritySurfaceTests(unittest.TestCase):
    def test_enrollment_wizard_has_consent_step(self):
        src = (Path(_ROOT) / "gui" / "enrollment_wizard.py").read_text(
            encoding="utf-8")
        self.assertIn("consent", src.lower())
        self.assertIn("I consent to local biometric", src)

    def test_face_manager_offers_erase_all_data(self):
        src = (Path(_ROOT) / "gui" / "face_manager.py").read_text(
            encoding="utf-8")
        self.assertIn("Erase All Data", src)
        self.assertIn("erase_user_data", src)

    def test_main_window_audits_monitor_start_stop(self):
        src = (Path(_ROOT) / "gui" / "main_window.py").read_text(
            encoding="utf-8")
        self.assertIn("audit('monitor_start_requested'", src)
        self.assertIn("audit('monitor_stop_requested'", src)


if __name__ == "__main__":
    unittest.main(verbosity=2)
