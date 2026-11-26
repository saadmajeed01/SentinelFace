"""Media-at-rest encryption tests: envelope key sealing, chunked AES-GCM,
tamper/truncation detection, wrong-key & wrong-user fail-closed behavior,
legacy readability, staging sinks and migration.

Runs fully offline with mocked camera -- no real hardware is touched.
Temp data only (never %LOCALAPPDATA% or Program Files).

Run with:  python -m unittest discover -s tests -v
"""

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from tests import support          # noqa: F401  (real DPAPI on Windows)
import media_crypto
import security

MARKER = b"PLAINTEXT_SENTINEL_9f3ac1"


class CryptoSandbox(unittest.TestCase):
    """Isolated temp dir + patched key path and audit log."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="sf_media_"))
        self.key_path = self.tmp / "media.key"
        self._old_key_path = media_crypto.KEY_PATH
        media_crypto.KEY_PATH = self.key_path
        media_crypto.reset_key_cache()
        self._old_audit = security.AUDIT_LOG
        self._old_app = security.APP_DIR
        security.APP_DIR = self.tmp
        security.AUDIT_LOG = self.tmp / "audit.log"

    def tearDown(self):
        media_crypto.KEY_PATH = self._old_key_path
        media_crypto.reset_key_cache()
        security.AUDIT_LOG = self._old_audit
        security.APP_DIR = self._old_app
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _plaintext(self, size=2 * 1024 * 1024):
        return MARKER + os.urandom(size)

    def _make_plain(self, name="camera.avi", size=2 * 1024 * 1024):
        path = self.tmp / name
        data = self._plaintext(size)
        path.write_bytes(data)
        return path, data


# ------------------------------------------------------------ key lifecycle
class KeyLifecycleTests(CryptoSandbox):
    def test_key_created_and_dpapi_sealed(self):
        path, _ = self._make_plain()
        media_crypto.protect_file(path)
        self.assertTrue(self.key_path.exists(), "media key must be created")
        blob = self.key_path.read_bytes()
        self.assertTrue(security.is_sealed(blob),
                        "media key must be DPAPI-sealed, never plaintext")
        self.assertEqual(len(security.unseal(blob)), 32, "AES-256 key")

    def test_key_reused_not_regenerated(self):
        p1, _ = self._make_plain("a.avi", 1024)
        p2, _ = self._make_plain("b.avi", 1024)
        with mock.patch.object(media_crypto.security, "seal",
                               wraps=security.seal) as seal:
            media_crypto.protect_file(p1)
            key_blob = self.key_path.read_bytes()
            media_crypto.protect_file(p2)
            media_crypto.protect_file(self._make_plain("c.avi", 8)[0])
            self.assertEqual(seal.call_count, 1,
                             "the same per-install key must be reused")
        self.assertEqual(self.key_path.read_bytes(), key_blob)

    def test_missing_key_fails_closed(self):
        path, _ = self._make_plain()
        media_crypto.protect_file(path)
        self.key_path.unlink()
        media_crypto.reset_key_cache()
        with self.assertRaises(security.CryptoError):
            media_crypto.read_media(path)

    def test_wrong_user_simulation_fails_closed(self):
        """A different Windows user cannot unwrap the key -> CryptoError."""
        path, _ = self._make_plain()
        media_crypto.protect_file(path)

        def _wrong_user(_blob):
            raise security.CryptoError("simulated DPAPI unprotect failure")

        media_crypto.reset_key_cache()
        with mock.patch.object(security, "_unprotect", _wrong_user):
            with self.assertRaises(security.CryptoError):
                media_crypto.read_media(path)

    def test_rotated_key_is_detected(self):
        """A newly generated key must not decrypt files made with the old one."""
        path, _ = self._make_plain()
        media_crypto.protect_file(path)
        self.key_path.unlink()
        media_crypto.reset_key_cache()
        media_crypto._load_or_create_key()          # generate a fresh key
        with self.assertRaisesRegex(security.CryptoError, "key mismatch"):
            media_crypto.read_media(path)


# ----------------------------------------------------- encryption / decrypt
class MediaEncryptionTests(CryptoSandbox):
    def test_large_stream_roundtrip_and_no_plaintext_on_disk(self):
        path, data = self._make_plain(size=3 * 1024 * 1024)
        self.assertTrue(media_crypto.protect_file(path))
        raw = path.read_bytes()
        self.assertTrue(media_crypto.is_protected(path))
        self.assertNotIn(MARKER, raw, "plaintext marker leaked to disk")
        self.assertEqual(media_crypto.read_media(path), data,
                         "chunked roundtrip must be byte-exact")

    def test_encrypt_and_decrypt_stream_paths(self):
        plain, data = self._make_plain("raw.bin", 2 * 1024 * 1024 + 13)
        enc = self.tmp / "enc.bin"
        dec = self.tmp / "dec.bin"
        media_crypto.encrypt_stream(plain, enc)
        media_crypto.decrypt_stream(enc, dec)
        self.assertTrue(media_crypto.is_protected(enc))
        self.assertEqual(dec.read_bytes(), data)

    def test_legacy_plaintext_is_readable(self):
        path, data = self._make_plain("legacy.mp4", 64)
        self.assertFalse(media_crypto.is_protected(path))
        self.assertEqual(media_crypto.read_media(path), data)
        handle = media_crypto.readable_path(path)
        self.assertIsNone(handle._temp_dir, "plaintext needs no temp copy")
        self.assertEqual(Path(str(handle)).read_bytes(), data)
        handle.close()

    def test_readable_path_decrypts_then_cleans_up(self):
        path, data = self._make_plain()
        media_crypto.protect_file(path)
        with media_crypto.open_media(path) as handle:
            temp_dir = handle._temp_dir
            self.assertIsNotNone(temp_dir)
            self.assertTrue(temp_dir.is_dir())
            self.assertEqual(Path(str(handle)).read_bytes(), data)
        self.assertFalse(temp_dir.exists(), "decrypted temp copy must be removed")

    def test_protect_file_is_idempotent(self):
        path, data = self._make_plain()
        media_crypto.protect_file(path)
        encrypted = path.read_bytes()
        media_crypto.protect_file(path)
        self.assertEqual(path.read_bytes(), encrypted)
        self.assertEqual(media_crypto.read_media(path), data)

    def test_protected_sink_writes_ciphertext(self):
        target = self.tmp / "session" / "audio.wav"
        payload = MARKER + b"\x00\x01" * 200000
        with media_crypto.protected_sink(target) as sink:
            sink.file.write(payload)
        self.assertTrue(target.exists())
        self.assertTrue(media_crypto.is_protected(target))
        self.assertNotIn(MARKER, target.read_bytes())
        self.assertEqual(media_crypto.read_media(target), payload)
        self.assertEqual(list(self.tmp.glob(".sf_stage_*")), [],
                         "staging plaintext must be removed")

    def test_protected_sink_discards_on_exception(self):
        target = self.tmp / "bad.avi"
        with self.assertRaises(RuntimeError):
            with media_crypto.protected_sink(target) as sink:
                sink.file.write(MARKER)
                raise RuntimeError("writer crashed")
        self.assertFalse(target.exists(), "no plaintext may survive a failure")
        self.assertEqual(list(self.tmp.glob(".sf_stage_*")), [])

    def test_migrate_legacy_directory(self):
        media = self.tmp / "Recordings"
        media.mkdir()
        for name in ("old.mp4", "clip.avi", "shot.jpg"):
            (media / name).write_bytes(MARKER + os.urandom(256))
        (media / "notes.txt").write_bytes(MARKER)
        report = media_crypto.migrate_legacy(media)
        self.assertEqual(report["migrated"], 3)
        self.assertEqual(report["failed"], 0)
        for name in ("old.mp4", "clip.avi", "shot.jpg"):
            self.assertTrue(media_crypto.is_protected(media / name))
        self.assertFalse(media_crypto.is_protected(media / "notes.txt"),
                         "non-media files must not be touched")
        again = media_crypto.migrate_legacy(media)
        self.assertEqual(again["already"], 3)
        self.assertEqual(again["migrated"], 0)


# ------------------------------------------------------- tamper / fail-closed
class TamperDetectionTests(CryptoSandbox):
    def test_no_plaintext_left_behind(self):
        path, _ = self._make_plain()
        media_crypto.protect_file(path)
        leftovers = [p.name for p in self.tmp.iterdir()
                     if p.name not in {path.name, "media.key", "audit.log"}]
        self.assertEqual(leftovers, [], f"stray plaintext/temp files: {leftovers}")

    def test_corrupt_header_refused(self):
        path, data = self._make_plain()
        media_crypto.protect_file(path)
        blob = bytearray(path.read_bytes())
        blob[2] ^= 0xFF                     # break the magic
        path.write_bytes(bytes(blob))
        with self.assertRaises(security.CryptoError):
            media_crypto.read_media(path)

    def test_corrupt_tag_refused(self):
        path, data = self._make_plain()
        media_crypto.protect_file(path)
        blob = bytearray(path.read_bytes())
        blob[len(blob) // 2] ^= 0xFF        # flip a ciphertext/tag byte
        path.write_bytes(bytes(blob))
        with self.assertRaises(security.CryptoError):
            media_crypto.read_media(path)

    def test_truncated_stream_refused(self):
        path, data = self._make_plain()
        media_crypto.protect_file(path)
        blob = path.read_bytes()
        path.write_bytes(blob[:-5])         # drop part of the END marker
        with self.assertRaises(security.CryptoError):
            media_crypto.read_media(path)

    def test_garbage_file_refused(self):
        path = self.tmp / "garbage.mp4"
        path.write_bytes(media_crypto.MAGIC + b"\x00" * 64)
        with self.assertRaises(security.CryptoError):
            media_crypto.read_media(path)


if __name__ == "__main__":
    unittest.main()
