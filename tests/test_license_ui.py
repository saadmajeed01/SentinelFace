"""Regression tests for the activation/license dashboard and dialog.

Every assertion checks real calls to the licensing manager and real statuses
returned by it.  The dialog never invents success, so these tests fail if a
button merely changes a label without invoking the corresponding operation.
"""
import os
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import QApplication, QDialog, QLabel, QMessageBox

import licensing
from gui import license_dialog, main_window


def _status(state='unlicensed', *, plan='free', license_tier=None,
            days=None, license_id=None, device_id='device-abc',
            verified=False, network_error=None, message='', reason='none',
            can_monitor=False, can_record=False, can_export=False,
            can_transfer=False, read_only=True, requires_attention=False,
            expires_at=None):
    valid = state == 'valid'
    trial = state == 'trial'
    return licensing.LicenseStatus(
        state=state, tier=plan, plan=plan, license_tier=license_tier,
        entitlement_verified=verified, valid=valid, trial=trial,
        grace=state == 'grace', expired=state == 'expired',
        trial_available=state == 'unlicensed',
        can_monitor=can_monitor, can_record=can_record, can_export=can_export,
        can_transfer=can_transfer, read_only=read_only,
        requires_attention=requires_attention, days_remaining=days,
        expires_at=expires_at, license_id=license_id, device_id=device_id,
        reason=reason, message=message, network_error=network_error)


def _active_status(**overrides):
    defaults = dict(state='valid', plan='pro', license_tier='annual', days=12,
                    license_id='LIC-7', verified=True, can_monitor=True,
                    can_record=True, can_export=True, can_transfer=True,
                    read_only=False, expires_at=int(time.time()) + 12 * 86400)
    defaults.update(overrides)
    return _status(**defaults)


class FakeManager:
    """Minimal manager that records every operation and returns real statuses."""

    def __init__(self, status=None):
        self._status = status if status is not None else _status()
        self.calls = []
        self.deactivate_behaviour = None

    def status(self, refresh=False):
        self.calls.append(('status', refresh))
        return self._status

    def activate(self, key, tier=None):
        self.calls.append(('activate', key, tier))
        self._status = _active_status()
        return self._status

    def activate_from_key_file(self, tier=None):
        self.calls.append(('activate_from_key_file', tier))
        self._status = _active_status(license_tier=tier or 'monthly')
        return self._status

    def activate_offline(self, path):
        self.calls.append(('activate_offline', str(path)))
        self._status = _active_status(verified=False, license_tier='pro')
        return self._status

    def start_trial(self, online=False):
        self.calls.append(('start_trial', online))
        self._status = _status('trial', plan='free', license_tier='trial',
                               days=14, can_monitor=True, can_record=True,
                               read_only=False)
        return self._status

    def deactivate(self, force=False):
        self.calls.append(('deactivate', force))
        if self.deactivate_behaviour == 'offline' and not force:
            raise licensing.NetworkUnavailableError('no license server configured')
        self._status = _status()
        return self._status

    def refresh(self):
        self.calls.append(('refresh',))
        return self._status

    def transfer(self, from_device_id, license_id=None):
        self.calls.append(('transfer', from_device_id, license_id))
        self._status = _active_status(license_id=license_id or 'LIC-7')
        return self._status


class LicenseDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.manager = FakeManager()
        self.dialog = license_dialog.LicenseDialog(manager=self.manager)

    def tearDown(self):
        self.dialog.close()
        self.dialog.deleteLater()

    def label(self, name):
        found = self.dialog.findChild(QLabel, name)
        self.assertIsNotNone(found, f'missing label {name}')
        return found

    def test_renders_stored_status_without_inventing_approval(self):
        status = _status('grace', plan='pro', license_tier='annual', days=3,
                         license_id='LIC-99', device_id='device-42',
                         network_error='offline',
                         message='server unreachable', requires_attention=True)
        self.dialog.manager = FakeManager(status)
        self.dialog.refresh()

        self.assertEqual(self.label('licenseStateVal').text(), 'GRACE')
        self.assertEqual(self.label('licensePlanVal').text(), 'Pro')
        self.assertEqual(self.label('licenseTierVal').text(), 'annual')
        self.assertEqual(self.label('licenseDaysVal').text(), '3 day(s)')
        self.assertEqual(self.label('licenseLicIdVal').text(), 'LIC-99')
        self.assertEqual(self.label('licenseDeviceVal').text(), 'device-42')
        self.assertIn('Not verified', self.label('licenseEntitlementVal').text())
        self.assertIn('offline', self.label('licenseMessageVal').text())
        self.assertIn('Read-only: yes', self.label('licenseCapabilitiesVal').text())

    def test_activate_key_calls_manager_and_shows_returned_status(self):
        self.dialog.keyEdit.setText(' SF-KEY-123 ')
        self.dialog.tierCombo.setCurrentText('annual')
        with mock.patch.object(license_dialog.QMessageBox, 'warning') as warn:
            self.dialog.activate_key()
        warn.assert_not_called()
        self.assertIn(('activate', 'SF-KEY-123', 'annual'), self.manager.calls)
        self.assertEqual(self.label('licenseStateVal').text(), 'VALID')
        self.assertEqual(self.label('licenseTierVal').text(), 'annual')

    def test_empty_key_does_not_call_activate(self):
        with mock.patch.object(license_dialog.QMessageBox, 'warning') as warn:
            self.dialog.activate_key()
        warn.assert_called_once()
        self.assertFalse(any(c[0] == 'activate' for c in self.manager.calls))

    def test_trial_and_key_file_calls_are_real(self):
        with mock.patch.object(license_dialog.QMessageBox, 'warning'):
            self.dialog.start_trial()
            self.dialog.activate_from_key_file()
        self.assertIn(('start_trial', False), self.manager.calls)
        self.assertTrue(any(c[0] == 'activate_from_key_file' for c in self.manager.calls))

    def test_offline_token_uses_selected_file_and_marks_unverified(self):
        with mock.patch.object(license_dialog.QFileDialog, 'getOpenFileName',
                               return_value=('C:/tokens/license.token', '')), \
             mock.patch.object(license_dialog.QMessageBox, 'warning'):
            self.dialog.activate_offline()
        self.assertIn(('activate_offline', 'C:/tokens/license.token'),
                      self.manager.calls)
        self.assertEqual(self.label('licenseStateVal').text(), 'VALID')
        self.assertIn('Not verified', self.label('licenseEntitlementVal').text())

    def test_offline_deactivation_requires_confirmation(self):
        self.manager.deactivate_behaviour = 'offline'
        self.manager._status = _active_status()
        with mock.patch.object(license_dialog.QMessageBox, 'question',
                               return_value=QMessageBox.StandardButton.No):
            self.dialog.deactivate()
        self.assertEqual([c for c in self.manager.calls if c[0] == 'deactivate'],
                         [('deactivate', False)])

        self.manager.calls.clear()
        with mock.patch.object(license_dialog.QMessageBox, 'question',
                               return_value=QMessageBox.StandardButton.Yes):
            self.dialog.deactivate()
        self.assertEqual([c for c in self.manager.calls if c[0] == 'deactivate'],
                         [('deactivate', False), ('deactivate', True)])
        self.assertEqual(self.label('licenseStateVal').text(), 'UNLICENSED')

    def test_transfer_uses_entered_ids(self):
        self.dialog.licenseIdEdit.setText('LIC-55')
        self.dialog.fromDeviceEdit.setText('old-device')
        with mock.patch.object(license_dialog.QMessageBox, 'warning'):
            self.dialog.transfer()
        self.assertIn(('transfer', 'old-device', 'LIC-55'), self.manager.calls)
        self.assertEqual(self.label('licenseLicIdVal').text(), 'LIC-55')


class DashboardLicenseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _window(self, manager):
        patcher = mock.patch.object(main_window.SentinelFaceApp, '_license_manager',
                                    return_value=manager)
        patcher.start()
        self.addCleanup(patcher.stop)
        window = main_window.SentinelFaceApp()
        self.addCleanup(window.deleteLater)
        return window

    def test_unlicensed_dashboard_does_not_start_monitor(self):
        manager = FakeManager(_status())
        window = self._window(manager)
        self.assertIn('No license', window.statusBanner.text())
        with mock.patch.object(main_window.monitor_thread, 'MonitorThread') as thread:
            window._start_monitor()
        thread.assert_not_called()
        self.assertIn('license', window.statusBanner.text().lower())

    def test_valid_license_allows_monitoring_and_card_reflects_plan(self):
        window = self._window(FakeManager(_active_status(license_tier='lifetime')))
        self.assertIn('VALID', window.license_card_val.text())
        self.assertIn('lifetime', window.license_card_sub.text())
        with mock.patch.object(main_window.monitor_thread, 'MonitorThread') as thread:
            window._start_monitor()
        thread.assert_called_once()
        thread.return_value.start_monitoring.assert_called_once()

    def test_license_dialog_is_opened_with_real_manager(self):
        manager = FakeManager(_active_status())
        window = self._window(manager)

        opened = []

        class DialogStub(QDialog):
            licenseChanged = pyqtSignal(object)

            def __init__(self, parent=None, manager=None):
                super().__init__(parent)
                self.manager = manager
                opened.append(self)

            def exec(self):
                self.licenseChanged.emit(self.manager.status())
                return QDialog.DialogCode.Accepted

        with mock.patch.object(license_dialog, 'LicenseDialog', DialogStub):
            window._open_license()
        self.assertEqual(len(opened), 1)
        self.assertIs(opened[0].manager, manager)
        self.assertIn('VALID', window.license_card_val.text())

    def test_expired_license_warning_is_displayed(self):
        window = self._window(FakeManager(_status('expired', plan='pro',
                                                 license_tier='annual',
                                                 requires_attention=True)))
        self.assertIn('License expired', window.statusBanner.text())
        self.assertIn('EXPIRED', window.license_card_val.text())


if __name__ == '__main__':
    unittest.main()
