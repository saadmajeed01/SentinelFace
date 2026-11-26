"""Retention tests: age pruning, size budgets, oldest-first ordering,
active/recent file protection, path containment, quarantine-before-unlink,
dry-run, idempotency and audit hygiene.

Runs fully offline with mocked camera -- no real hardware is touched.
Temp data only (never %LOCALAPPDATA% or Program Files).

Run with:  python -m unittest discover -s tests -v
"""

import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from tests import support          # noqa: F401  (real DPAPI on Windows)
import retention
import security

DAY = 86400
MIB = 1024 * 1024


class RetentionSandbox(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="sf_ret_"))
        self.records = self.tmp / "Recordings"
        self.snapshots = self.tmp / "snapshots"
        self.records.mkdir()
        self.snapshots.mkdir()
        self._old_audit = security.AUDIT_LOG
        self._old_app = security.APP_DIR
        security.APP_DIR = self.tmp
        security.AUDIT_LOG = self.tmp / "audit.log"
        self._old_size, self._old_age = retention.MAX_SIZE_MIB, retention.MAX_AGE_DAYS
        retention.MAX_SIZE_MIB = 0
        retention.MAX_AGE_DAYS = 0

    def tearDown(self):
        security.AUDIT_LOG = self._old_audit
        security.APP_DIR = self._old_app
        retention.MAX_SIZE_MIB, retention.MAX_AGE_DAYS = self._old_size, self._old_age
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _file(self, root, name, age_days, size=32):
        path = Path(root) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * size)
        when = time.time() - age_days * DAY
        os.utime(path, (when, when))
        return path

    def _sweep(self, **kwargs):
        kwargs.setdefault("record_dir", self.records)
        kwargs.setdefault("snapshots_dir", self.snapshots)
        kwargs.setdefault("audit", True)
        return retention.sweep(**kwargs)

    def _deleted_names(self, report):
        return sorted(d["name"] for d in report["deleted"])


class AgeTests(RetentionSandbox):
    def test_age_prunes_only_expired_files(self):
        old = self._file(self.records, "old.mp4", 200)
        mid = self._file(self.snapshots, "mid.jpg", 10)
        recent = self._file(self.records, "recent.avi", 0)
        report = self._sweep(max_age_days=90, max_size_mib=0)
        self.assertEqual(self._deleted_names(report), ["old.mp4"])
        self.assertFalse(old.exists())
        self.assertTrue(mid.exists())
        self.assertTrue(recent.exists())
        self.assertEqual(report["freed_bytes"], 32)

    def test_disabled_limits_keep_everything(self):
        self._file(self.records, "old.mp4", 900)
        report = self._sweep(max_age_days=0, max_size_mib=0)
        self.assertEqual(report["deleted"], [])
        self.assertTrue((self.records / "old.mp4").exists())


class SizeTests(RetentionSandbox):
    def test_size_budget_deletes_oldest_first(self):
        names = []
        for i, age in enumerate((100, 90, 80, 70, 60)):
            names.append(self._file(self.records, f"v{i}.avi", age, MIB).name)
        report = self._sweep(max_age_days=0, max_size_mib=2)
        self.assertEqual(self._deleted_names(report), names[:3],
                         "oldest three must go first")
        self.assertTrue((self.records / names[3]).exists())
        self.assertTrue((self.records / names[4]).exists())
        self.assertEqual(report["freed_bytes"], 3 * MIB)

    def test_budget_is_per_root(self):
        rec = [self._file(self.records, f"r{i}.mp4", 100 - i * 10, 3 * MIB).name
               for i in range(2)]
        snap = [self._file(self.snapshots, f"s{i}.jpg", 100 - i * 10, 3 * MIB).name
                for i in range(2)]
        report = self._sweep(max_age_days=0, max_size_mib=3)
        self.assertEqual(self._deleted_names(report), sorted([rec[0], snap[0]]))
        self.assertTrue((self.records / rec[1]).exists())
        self.assertTrue((self.snapshots / snap[1]).exists())

    def test_age_doomed_files_do_not_consume_size_budget(self):
        # The 200-day file is already removed by the age rule; it must not
        # also eat into the 1 MiB size budget and delete a second file.
        self._file(self.records, "ancient.avi", 200, MIB)
        self._file(self.records, "recent.mp4", 10, MIB)
        report = self._sweep(max_age_days=90, max_size_mib=1)
        self.assertEqual(self._deleted_names(report), ["ancient.avi"])
        self.assertTrue((self.records / "recent.mp4").exists())

    def test_module_level_defaults_are_used(self):
        self._file(self.records, "default.mp4", 999)
        retention.MAX_AGE_DAYS = 30
        retention.MAX_SIZE_MIB = 0
        report = self._sweep()
        self.assertEqual(self._deleted_names(report), ["default.mp4"])


class SafetyTests(RetentionSandbox):
    def test_active_and_recent_files_skipped(self):
        active = self._file(self.records, "writing.mp4", 200)
        recent = self._file(self.snapshots, "just_written.jpg", 0)
        report = self._sweep(max_age_days=1, active_paths=[active])
        reasons = {s["name"]: s["reason"] for s in report["skipped"]}
        self.assertEqual(reasons.get("writing.mp4"), "active")
        self.assertEqual(reasons.get("just_written.jpg"), "recent")
        self.assertEqual(report["deleted"], [])
        self.assertTrue(active.exists())
        self.assertTrue(recent.exists())

    def test_is_active_predicate_skips_file(self):
        old = self._file(self.records, "session.avi", 400)
        report = self._sweep(max_age_days=1, is_active=lambda p: p.name == "session.avi")
        self.assertEqual(report["deleted"], [])
        self.assertTrue(old.exists())

    def test_files_outside_roots_never_deleted(self):
        outside = self.tmp / "kept.mp4"          # sibling of the roots
        self._file(self.tmp, "kept.mp4", 900)
        report = self._sweep(max_age_days=1)
        self.assertTrue(outside.exists(), "files outside configured roots are untouchable")
        self.assertEqual(report["deleted"], [])

    def test_dry_run_changes_nothing(self):
        old = self._file(self.records, "old.mp4", 400)
        report = self._sweep(max_age_days=1, dry_run=True)
        self.assertTrue(report["dry_run"])
        self.assertEqual(self._deleted_names(report), ["old.mp4"])
        self.assertTrue(report["deleted"][0].get("dry_run"))
        self.assertEqual(report["freed_bytes"], 0)
        self.assertTrue(old.exists())

    def test_quarantine_before_unlink_and_empty_trash(self):
        old = self._file(self.records, "old.mp4", 400)
        report = self._sweep(max_age_days=1, purge_trash=False)
        self.assertEqual(self._deleted_names(report), ["old.mp4"])
        self.assertFalse(old.exists(), "file must leave its live location")
        trash = self.records / retention.TRASH_NAME
        self.assertTrue((trash / "old.mp4").exists(),
                        "file must be quarantined, not vanished")
        self.assertEqual(retention.empty_trash([self.records, self.snapshots]), 1)
        self.assertFalse(trash.exists())

    def test_sweep_is_idempotent(self):
        self._file(self.records, "old.mp4", 400)
        first = self._sweep(max_age_days=1)
        second = self._sweep(max_age_days=1)
        self.assertEqual(len(first["deleted"]), 1)
        self.assertEqual(second["deleted"], [])

    def test_audit_is_count_only_no_paths(self):
        self._file(self.records, "old.mp4", 400)
        self._sweep(max_age_days=1)
        blob = security.AUDIT_LOG.read_text(encoding="utf-8")
        entry = json.loads(blob.strip().splitlines()[-1])
        self.assertEqual(entry["event"], "retention_sweep")
        self.assertEqual(entry["deleted"], 1)
        self.assertNotIn(str(self.tmp), blob, "no absolute paths in audit log")
        self.assertNotIn("old.mp4", blob, "no file names in audit log")


if __name__ == "__main__":
    unittest.main()
