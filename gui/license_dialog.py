"""Activation and license dialog: real licensing operations, real status.

Nothing here reports success on its own.  Every button calls a
:class:`licensing.LicensingManager` operation, and the fields are filled only
from the ``LicenseStatus`` that the manager returns.  Failed or unavailable
operations show the actual error instead of implying that a license is active.
"""
from __future__ import annotations

from datetime import datetime

from PyQt6.QtCore import Qt, QUrl, pyqtSignal
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout,
    QGroupBox, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPushButton,
    QScrollArea, QVBoxLayout, QWidget,
)

import config
import licensing


def _expiry_text(status: licensing.LicenseStatus) -> str:
    if not status.expires_at:
        return 'Never' if status.state == 'valid' and status.license_tier in ('lifetime', 'enterprise') else '—'
    try:
        return datetime.fromtimestamp(status.expires_at).strftime('%Y-%m-%d %H:%M')
    except (OSError, OverflowError, ValueError):
        return str(status.expires_at)


def _days_text(status: licensing.LicenseStatus) -> str:
    return '—' if status.days_remaining is None else f'{status.days_remaining} day(s)'


def _capabilities_text(status: licensing.LicenseStatus) -> str:
    def flag(value: bool) -> str:
        return 'yes' if value else 'no'
    return (f'Monitor: {flag(status.can_monitor)}  •  Record: {flag(status.can_record)}  '
            f'•  Export: {flag(status.can_export)}  •  Transfer: {flag(status.can_transfer)}  '
            f'•  Read-only: {flag(status.read_only)}')


def summarize(status: licensing.LicenseStatus) -> tuple[str, str]:
    """Short dashboard card text derived strictly from a LicenseStatus."""
    if status is None:
        return 'INACTIVE', 'Open Activation & license'
    plan = (status.plan or status.tier or licensing.TIER_FREE).capitalize()
    tier = status.license_tier or 'no tier'
    headline = f'{status.state.upper()} · {plan}'
    detail = f'{tier}  •  {_days_text(status)}'
    return headline, detail


class LicenseDialog(QDialog):
    """Manage trial, activation, deactivation, transfer and offline tokens."""

    licenseChanged = pyqtSignal(object)

    def __init__(self, parent=None, manager: licensing.LicensingManager | None = None):
        super().__init__(parent)
        self.manager = manager if manager is not None else licensing.LicensingManager()
        self.setWindowTitle('Activation & license')
        self.resize(660, 720)
        self._build_ui()
        self.refresh()

    # ------------------------------------------------------------------ UI
    def _field(self, layout: QFormLayout, label: str, object_name: str,
               value: str = '—') -> QLabel:
        out = QLabel(value, objectName=object_name)
        out.setWordWrap(True)
        out.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addRow(label, out)
        return out

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(20, 20, 20, 16)
        outer.setSpacing(12)

        outer.addWidget(QLabel('Activation & license', objectName='dialogHeading'))
        hint = QLabel(
            'Licensing is verified by signed entitlement tokens. This screen never '
            'mints a license locally: keys are checked with the activation server '
            'and offline tokens must carry a valid vendor signature for this device.'
        )
        hint.setWordWrap(True)
        hint.setObjectName('dialogHint')
        outer.addWidget(hint)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        body = QWidget()
        scroll.setWidget(body)
        lay = QVBoxLayout(body)
        lay.setContentsMargins(0, 0, 6, 0)
        lay.setSpacing(14)
        outer.addWidget(scroll, 1)

        status_box = QGroupBox('Current status')
        status_form = QFormLayout(status_box)
        self.stateLbl = self._field(status_form, 'Status', 'licenseStateVal')
        self.planLbl = self._field(status_form, 'Plan', 'licensePlanVal')
        self.tierLbl = self._field(status_form, 'License tier', 'licenseTierVal')
        self.daysLbl = self._field(status_form, 'Days remaining', 'licenseDaysVal')
        self.expiresLbl = self._field(status_form, 'Expires', 'licenseExpiresVal')
        self.licenseIdLbl = self._field(status_form, 'License ID', 'licenseLicIdVal')
        self.deviceLbl = self._field(status_form, 'Device ID', 'licenseDeviceVal')
        self.entitlementLbl = self._field(status_form, 'Entitlement',
                                          'licenseEntitlementVal')
        self.capabilitiesLbl = self._field(status_form, 'Permissions',
                                           'licenseCapabilitiesVal')
        self.messageLbl = self._field(status_form, 'Details', 'licenseMessageVal')
        lay.addWidget(status_box)

        key_box = QGroupBox('Activate a license')
        key_lay = QVBoxLayout(key_box)
        key_form = QFormLayout()
        self.keyEdit = QLineEdit(objectName='licenseKeyEdit')
        self.keyEdit.setEchoMode(QLineEdit.EchoMode.Password)
        self.keyEdit.setPlaceholderText('Paste the key issued by your vendor')
        key_form.addRow('License key', self.keyEdit)
        self.tierCombo = QComboBox(objectName='licenseTierCombo')
        self.tierCombo.addItems(list(licensing.TIERS))
        self.tierCombo.setCurrentText('monthly')
        key_form.addRow('Tier', self.tierCombo)
        self.onlineTrialCheck = QCheckBox(
            'Register a new trial with the activation server (falls back to local)')
        key_lay.addLayout(key_form)
        key_lay.addWidget(self.onlineTrialCheck)
        actions = QHBoxLayout()
        self.btnActivate = QPushButton('Activate key', objectName='btnActivate')
        self.btnActivate.setProperty('class', 'primary')
        self.btnActivate.clicked.connect(self.activate_key)
        self.btnTrial = QPushButton('Start free trial', objectName='btnTrial')
        self.btnTrial.clicked.connect(self.start_trial)
        self.btnKeyFile = QPushButton('Activate from key file',
                                      objectName='btnKeyFile')
        self.btnKeyFile.clicked.connect(self.activate_from_key_file)
        self.btnToken = QPushButton('Activate from token file',
                                    objectName='btnToken')
        self.btnToken.clicked.connect(self.activate_offline)
        for button in (self.btnActivate, self.btnTrial, self.btnKeyFile,
                       self.btnToken):
            actions.addWidget(button)
        actions.addStretch()
        key_lay.addLayout(actions)
        lay.addWidget(key_box)

        manage_box = QGroupBox('Manage this device')
        manage_form = QFormLayout(manage_box)
        self.licenseIdEdit = QLineEdit(objectName='transferLicenseIdEdit')
        self.licenseIdEdit.setPlaceholderText('License ID to transfer / check')
        manage_form.addRow('License ID', self.licenseIdEdit)
        self.fromDeviceEdit = QLineEdit(objectName='transferFromDeviceEdit')
        self.fromDeviceEdit.setPlaceholderText('Device ID releasing the license')
        manage_form.addRow('From device', self.fromDeviceEdit)
        manage_lay = QVBoxLayout()
        manage_buttons = QHBoxLayout()
        self.btnRenew = QPushButton('Renew / refresh online', objectName='btnRenew')
        self.btnRenew.clicked.connect(self.renew)
        self.btnDeactivate = QPushButton('Deactivate this device',
                                         objectName='btnDeactivate')
        self.btnDeactivate.setProperty('class', 'danger')
        self.btnDeactivate.clicked.connect(self.deactivate)
        self.btnTransfer = QPushButton('Transfer license here',
                                       objectName='btnTransfer')
        self.btnTransfer.clicked.connect(self.transfer)
        self.btnRefresh = QPushButton('Refresh status', objectName='btnRefresh')
        self.btnRefresh.clicked.connect(self.refresh)
        for button in (self.btnRenew, self.btnDeactivate, self.btnTransfer,
                       self.btnRefresh):
            manage_buttons.addWidget(button)
        manage_buttons.addStretch()
        manage_lay.addLayout(manage_form)
        manage_lay.addLayout(manage_buttons)
        lay.addWidget(manage_box)

        footer = QHBoxLayout()
        footer.addStretch()
        self.btnUpgrade = QPushButton('Upgrade to Pro', objectName='btnUpgrade')
        self.btnUpgrade.setProperty('class', 'primary')
        self.btnUpgrade.clicked.connect(self.open_checkout)
        footer.addWidget(self.btnUpgrade)
        self.btnClose = QPushButton('Close', objectName='btnClose')
        self.btnClose.clicked.connect(self.reject)
        footer.addWidget(self.btnClose)
        outer.addLayout(footer)

    # -------------------------------------------------------------- upgrade
    def open_checkout(self) -> bool:
        """Open the configured storefront; never invent a checkout URL."""
        url = config.checkout_url()
        if not url:
            QMessageBox.information(
                self, 'Upgrade to Pro',
                'No checkout URL is configured. Ask your administrator to set '
                'SENTINELFACE_CHECKOUT_URL before using this button.')
            return False
        qurl = QUrl(url)
        if qurl.scheme() not in ('http', 'https') or not qurl.host():
            QMessageBox.warning(
                self, 'Upgrade to Pro',
                'The configured checkout URL is not a valid http(s) address.')
            return False
        return bool(QDesktopServices.openUrl(qurl))

    # --------------------------------------------------------------- status
    def refresh(self) -> licensing.LicenseStatus:
        self._status = self.manager.status()
        status = self._status
        self.stateLbl.setText(status.state.upper())
        self.planLbl.setText((status.plan or status.tier or licensing.TIER_FREE).capitalize())
        self.tierLbl.setText(status.license_tier or '—')
        self.daysLbl.setText(_days_text(status))
        self.expiresLbl.setText(_expiry_text(status))
        self.licenseIdLbl.setText(status.license_id or '—')
        self.deviceLbl.setText(status.device_id or '—')
        if status.entitlement_verified:
            self.entitlementLbl.setText('Verified by the external entitlement service')
        else:
            self.entitlementLbl.setText(
                'Not verified by an external entitlement service '
                '(offline/local status only)')
        self.capabilitiesLbl.setText(_capabilities_text(status))
        detail = status.message or status.reason or '—'
        if status.network_error:
            detail = f'{detail} (network: {status.network_error})'
        self.messageLbl.setText(detail)
        return status

    def done(self, result: int) -> None:
        try:
            self.licenseChanged.emit(self.refresh())
        except Exception:  # closing must never be blocked by a status read
            self.licenseChanged.emit(None)
        super().done(result)

    # ------------------------------------------------------------ operations
    def _fail(self, exc: Exception) -> None:
        QMessageBox.warning(self, 'License action failed',
                            f'{type(exc).__name__}: {exc}')

    def _run(self, operation, *args, **kwargs):
        self.setEnabled(False)
        QApplication.processEvents()
        try:
            result = operation(*args, **kwargs)
        except Exception as exc:
            self._fail(exc)
            return None
        finally:
            self.setEnabled(True)
        self.refresh()
        return result

    def activate_key(self):
        key = self.keyEdit.text().strip()
        if not key:
            QMessageBox.warning(self, 'Activation', 'Enter the license key first.')
            return None
        return self._run(self.manager.activate, key,
                         tier=self.tierCombo.currentText())

    def start_trial(self):
        return self._run(self.manager.start_trial,
                         online=self.onlineTrialCheck.isChecked())

    def activate_from_key_file(self):
        return self._run(self.manager.activate_from_key_file,
                         tier=self.tierCombo.currentText())

    def activate_offline(self):
        path, _ = QFileDialog.getOpenFileName(
            self, 'Select a vendor-signed entitlement token', '',
            'Token files (*.token *.txt *.json);;All files (*)')
        if not path:
            return None
        return self._run(self.manager.activate_offline, path)

    def renew(self):
        return self._run(self.manager.refresh)

    def refresh_status(self):
        return self.refresh()

    def deactivate(self):
        try:
            status = self.manager.deactivate(force=False)
        except licensing.NetworkUnavailableError as exc:
            answer = QMessageBox.question(
                self, 'Deactivate offline',
                f'{exc}\n\nClear the license from this device locally anyway? '
                'This does NOT release the device on the activation server.',
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No)
            if answer != QMessageBox.StandardButton.Yes:
                return None
            return self._run(self.manager.deactivate, force=True)
        except Exception as exc:
            self._fail(exc)
            return None
        self.refresh()
        return status

    def transfer(self):
        from_device = self.fromDeviceEdit.text().strip()
        license_id = self.licenseIdEdit.text().strip() or None
        if not from_device:
            QMessageBox.warning(self, 'Transfer',
                                'Enter the device ID that is releasing the license.')
            return None
        return self._run(self.manager.transfer, from_device, license_id)


__all__ = ['LicenseDialog', 'summarize', '_expiry_text', '_days_text',
           '_capabilities_text']
