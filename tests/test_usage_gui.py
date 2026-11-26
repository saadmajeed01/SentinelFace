"""Regression tests for the free-tier quota gates and upgrade calls to action.

A button must never fake success: these tests verify the real usage counters,
that blocked quotas stop the real start/export actions, and that the Upgrade
button opens only a URL that was actually configured by the operator.
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from PyQt6.QtCore import QUrl
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import QApplication, QMessageBox

import config
import licensing
from gui import license_dialog, main_window, review_dialog


class _Manager:
    """Minimal manager that reports a valid, free-tier license."""

    def __init__(self):
        self.status_value = licensing.LicenseStatus(
            state='valid', tier='free', plan='free', license_tier='free',
            valid=True, can_monitor=True, can_record=True, can_export=True,
            can_transfer=True, read_only=False, requires_attention=False)

    def status(self):
        return self.status_value


class UsageGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.usage_path = self.root / 'usage.json'
        self.usage_patch = mock.patch.object(
            licensing, '_usage_path', return_value=self.usage_path)
        self.usage_patch.start()
        self.addCleanup(self.usage_patch.stop)

    def _window(self):
        patcher = mock.patch.object(main_window.SentinelFaceApp, '_license_manager',
                                    return_value=_Manager())
        patcher.start()
        self.addCleanup(patcher.stop)
        window = main_window.SentinelFaceApp()
        self.addCleanup(window.deleteLater)
        return window

    def _seed_usage(self, captures=0, exports=0):
        self.usage_path.write_text(json.dumps({
            'day': licensing._usage_day(), 'captures': captures,
            'exports': exports}), encoding='utf-8')

    def test_dashboard_blocks_new_session_when_daily_capture_quota_used(self):
        self._seed_usage(captures=licensing.daily_capture_limit())
        window = self._window()
        with mock.patch.object(main_window.monitor_thread, 'MonitorThread') as thread:
            window._start_monitor()
        thread.assert_not_called()
        self.assertIn('Daily free capture limit', window.statusBanner.text())

    def test_dashboard_records_capture_when_session_starts(self):
        window = self._window()
        with mock.patch.object(main_window.monitor_thread, 'MonitorThread') as thread:
            window._start_monitor()
        thread.return_value.start_monitoring.assert_called_once()
        self.assertEqual(1, licensing.usage_counts()['captures'])

    def test_upgrade_button_opens_configured_checkout_url(self):
        window = self._window()
        url = 'https://example.test/pro'
        with mock.patch.object(config, 'checkout_url', return_value=url), \
             mock.patch.object(main_window.QDesktopServices, 'openUrl',
                               return_value=True) as opened:
            self.assertTrue(window._open_checkout())
        opened.assert_called_once()
        self.assertEqual(url, opened.call_args.args[0].toString())
        self.assertNotIn('No checkout URL', window.statusBanner.text())

    def test_upgrade_button_does_not_invent_a_storefront(self):
        window = self._window()
        with mock.patch.object(config, 'checkout_url', return_value=''), \
             mock.patch.object(main_window.QDesktopServices, 'openUrl') as opened:
            self.assertFalse(window._open_checkout())
        opened.assert_not_called()
        self.assertIn('No checkout URL', window.statusBanner.text())

    def test_license_dialog_upgrade_rejects_missing_or_invalid_url(self):
        dialog = license_dialog.LicenseDialog(None, manager=_Manager())
        self.addCleanup(dialog.deleteLater)
        with mock.patch.object(config, 'checkout_url', return_value=''), \
             mock.patch.object(license_dialog.QMessageBox, 'information'), \
             mock.patch.object(QDesktopServices, 'openUrl') as opened:
            self.assertFalse(dialog.open_checkout())
        opened.assert_not_called()
        with mock.patch.object(config, 'checkout_url', return_value='not-a-url'), \
             mock.patch.object(license_dialog.QMessageBox, 'warning'), \
             mock.patch.object(QDesktopServices, 'openUrl') as opened:
            self.assertFalse(dialog.open_checkout())
        opened.assert_not_called()

    def _review_dialog(self):
        record_dir = self.root / 'events'
        record_dir.mkdir(exist_ok=True)
        dialog = review_dialog.ReviewDialog(
            None, record_dir=record_dir, snapshots_dir=self.root / 'snapshots')
        self.addCleanup(dialog.deleteLater)
        return dialog, record_dir

    def test_review_export_writes_media_and_consumes_quota(self):
        dialog, record_dir = self._review_dialog()
        source = record_dir / 'snapshot.jpg'
        source.write_bytes(b'jpeg-bytes')
        dialog._active_path = source
        destination = self.root / 'exported'
        status = _Manager().status()
        with mock.patch.object(licensing, 'check_license', return_value=status), \
             mock.patch.object(review_dialog.QFileDialog, 'getExistingDirectory',
                               return_value=str(destination)), \
             mock.patch.object(QMessageBox, 'information'):
            dialog._export_selected()
        self.assertEqual(b'jpeg-bytes', (destination / 'snapshot.jpg').read_bytes())
        self.assertEqual(1, licensing.usage_counts()['exports'])
        self.assertIn('1/5', dialog.quotaLbl.text())

    def test_review_export_blocked_when_daily_export_quota_used(self):
        self._seed_usage(exports=licensing.daily_export_limit())
        dialog, record_dir = self._review_dialog()
        source = record_dir / 'snapshot.jpg'
        source.write_bytes(b'jpeg-bytes')
        dialog._active_path = source
        destination = self.root / 'blocked-export'
        status = _Manager().status()
        messages = []
        with mock.patch.object(licensing, 'check_license', return_value=status), \
             mock.patch.object(review_dialog.QFileDialog, 'getExistingDirectory',
                               return_value=str(destination)), \
             mock.patch.object(QMessageBox, 'information',
                               side_effect=lambda *a, **k: messages.append(a[-1])):
            dialog._export_selected()
        self.assertFalse(destination.exists())
        self.assertEqual(licensing.daily_export_limit(),
                         licensing.usage_counts()['exports'])
        self.assertTrue(any('free export limit' in m.lower() for m in messages))


    def test_review_upgrade_button_opens_configured_checkout_url(self):
        dialog, _ = self._review_dialog()
        url = 'https://example.test/pro'
        with mock.patch.object(config, 'checkout_url', return_value=url), \
             mock.patch.object(review_dialog.QDesktopServices, 'openUrl',
                               return_value=True) as opened:
            self.assertTrue(dialog._open_checkout())
        opened.assert_called_once()
        self.assertEqual(url, opened.call_args.args[0].toString())

    def test_review_upgrade_button_does_not_invent_a_storefront(self):
        dialog, _ = self._review_dialog()
        with mock.patch.object(config, 'checkout_url', return_value=''), \
             mock.patch.object(review_dialog.QMessageBox, 'information'), \
             mock.patch.object(review_dialog.QDesktopServices, 'openUrl') as opened:
            self.assertFalse(dialog._open_checkout())
        opened.assert_not_called()


if __name__ == '__main__':
    unittest.main()
