"""Desktop dashboard and a single trusted-face management workspace."""
import sys
from pathlib import Path

import numpy as np
from PyQt6.QtCore import QCoreApplication, QTimer, Qt, QUrl
from PyQt6.QtGui import QAction, QIcon, QDesktopServices
from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QSystemTrayIcon, QMenu, QLabel, QFrame, QVBoxLayout, QHBoxLayout, QWidget,
    QProgressBar,
)

import config
import enroll
import licensing
from gui import license_dialog, monitor_thread, face_manager, settings_dialog, settings_store

def app_icon():
    """Return the SentinelFace QIcon (frozen-safe)."""
    candidates = [Path(__file__).resolve().parent / "icon.ico"]
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / "gui" / "icon.ico")
    for p in candidates:
        if p.exists():
            return QIcon(str(p))
    return QIcon()


def load_stylesheet(theme="dark"):
    """Load the theme stylesheet (gui/styles.qss or gui/styles_light.qss);
    frozen-safe. Returns "" when the file cannot be found."""
    from gui import theme as theme_mod
    theme = theme_mod.resolve_theme(theme)
    name = "styles_light.qss" if theme == theme_mod.LIGHT else "styles.qss"
    candidates = []
    here = Path(__file__).resolve().parent
    candidates.append(here / name)
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / name)
        candidates.append(Path(meipass) / "gui" / name)
    for p in candidates:
        try:
            if p.exists():
                return p.read_text(encoding="utf-8")
        except OSError:
            continue
    return ""


class SentinelFaceApp(QMainWindow):
    """A focused dashboard, trusted-face directory, and one settings surface."""
    def __init__(self):
        super().__init__()
        from PyQt6.QtWidgets import QStackedWidget, QScrollArea, QPushButton, QListWidget
        self.setWindowTitle(f'{config.APP_NAME} — Unknown-face monitoring')
        self.setWindowIcon(app_icon())
        self.resize(1120, 780)
        self.setMinimumSize(720, 520)
        self._monitor_thread = None
        self._recording_session = None
        self._apply_theme()
        self._setup_system_tray()
        self._setup_actions()
        central = QWidget()
        self.setCentralWidget(central)
        root = QHBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        sidebar = QFrame(objectName='sidebar')
        side = QVBoxLayout(sidebar)
        side.setContentsMargins(16, 26, 16, 20)
        side.setSpacing(10)
        side.addWidget(QLabel('SentinelFace', objectName='appTitle'))
        side.addWidget(QLabel('LOCAL SECURITY', objectName='sideFoot'))
        side.addSpacing(30)
        self.navButtons = {}
        for text, slot in [('Dashboard', self._show_dashboard), ('Manage Faces', self._manage_faces)]:
            button = QPushButton(text, clicked=slot)
            button.setObjectName('navItem')
            button.setCheckable(True)
            side.addWidget(button)
            self.navButtons[text] = button
        side.addWidget(QPushButton('Review events', clicked=self._open_review))
        side.addWidget(QPushButton('Activation & license', clicked=self._open_license))
        side.addStretch()
        side.addWidget(QPushButton('Settings', clicked=self._open_settings))
        side.addWidget(QLabel('On-device processing\nFor authorized use only', objectName='sideFoot'))
        root.addWidget(sidebar)
        self.pages = QStackedWidget()
        root.addWidget(self.pages, 1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        dashboard = QWidget()
        scroll.setWidget(dashboard)
        self.pages.addWidget(scroll)
        lay = QVBoxLayout(dashboard)
        lay.setContentsMargins(28, 28, 28, 24)
        lay.setSpacing(20)
        heading = QHBoxLayout()
        titles = QVBoxLayout()
        self.titleLbl = QLabel('Security overview', objectName='pageTitle')
        self.subtitleLbl = QLabel('Trusted faces stay quiet. Unknown faces get your attention.', objectName='pageSubtitle')
        self.subtitleLbl.setWordWrap(True)
        titles.addWidget(self.titleLbl)
        titles.addWidget(self.subtitleLbl)
        heading.addLayout(titles, 1)
        self.statusDot = QLabel('Stopped', objectName='statusDot')
        heading.addWidget(self.statusDot, alignment=Qt.AlignmentFlag.AlignVCenter)
        lay.addLayout(heading)
        self.statusBanner = QLabel('No license activated. Start the free trial or activate a key in Activation & license.', objectName='statusBanner')
        self.statusBanner.setWordWrap(True)
        lay.addWidget(self.statusBanner)
        hero = QFrame(objectName='heroCard')
        hero.setProperty('class', 'card')
        box = QVBoxLayout(hero)
        box.setContentsMargins(24, 24, 24, 24)
        box.addWidget(QLabel('Unknown-face monitoring', objectName='dialogHeading'))
        description = QLabel('Continuously checks your camera while active. A confirmed unknown face '
                             'starts one event and recording; recognized people never trigger alerts.')
        description.setWordWrap(True)
        box.addWidget(description)
        self.btnStart = QPushButton('Start monitoring', clicked=self._start_monitor)
        self.btnStart.setProperty('class', 'primary')
        self.btnStop = QPushButton('Stop monitoring', clicked=self._stop_monitor)
        self.btnStop.setProperty('class', 'danger')
        self.btnStop.hide()
        self.btnFixCam = QPushButton('Camera help', clicked=self._fix_camera)
        self.btnFixCam.hide()
        controls = QHBoxLayout()
        controls.addWidget(self.btnStart)
        controls.addWidget(self.btnStop)
        controls.addWidget(self.btnFixCam)
        controls.addStretch()
        box.addLayout(controls)
        privacy = QLabel('Camera stays on while monitoring. Unknown-face events record camera, screen, '
                         'and microphone when available. Stop monitoring to release the camera.', objectName='cardSubtitle')
        privacy.setWordWrap(True)
        box.addWidget(privacy)
        lay.addWidget(hero)
        cards = QHBoxLayout()
        self.face_card_val = self._build_card(cards, 'Trusted people', '0', 'Excluded from alerts')
        self.record_card_val = self._build_card(cards, 'Saved sessions', '0', 'Stored on this device')
        license_card = QFrame(objectName='card')
        license_card.setProperty('class', 'card')
        license_lay = QVBoxLayout(license_card)
        license_lay.setContentsMargins(20, 18, 20, 18)
        license_lay.addWidget(QLabel('License & plan', objectName='cardTitle'))
        self.license_card_val = QLabel('Checking…', objectName='cardValue')
        self.license_card_sub = QLabel('Reading local license state', objectName='cardSubtitle')
        self.license_card_sub.setWordWrap(True)
        license_lay.addWidget(self.license_card_val)
        license_lay.addWidget(self.license_card_sub)
        cards.addWidget(license_card)
        lay.addLayout(cards)
        license_actions = QHBoxLayout()
        self.btnLicense = QPushButton('Activation & license', clicked=self._open_license)
        self.btnLicense.setProperty('class', 'primary')
        license_actions.addWidget(self.btnLicense)
        self.btnUpgrade = QPushButton('Upgrade to Pro', clicked=self._open_checkout)
        self.btnUpgrade.setProperty('class', 'primary')
        license_actions.addWidget(self.btnUpgrade)
        license_hint = QLabel('Trial, free, monthly, annual, lifetime, pro and '
                              'enterprise entitlements are shown from stored license state.',
                              objectName='cardSubtitle')
        license_hint.setWordWrap(True)
        license_actions.addWidget(license_hint, 1)
        lay.addLayout(license_actions)
        stability = QFrame(objectName='card')
        stability.setProperty('class', 'card')
        stability_lay = QVBoxLayout(stability)
        stability_lay.addWidget(QLabel('Live detection', objectName='cardTitle'))
        row = QHBoxLayout()
        self.stabStateLbl = QLabel('Camera off')
        self.stabStableLbl = QLabel('Not monitoring', objectName='cardSubtitle')
        self.stabBar = QProgressBar()
        self.stabBar.setTextVisible(False)
        self.stabBar.setToolTip('Detection activity score, not an identity probability.')
        row.addWidget(self.stabStateLbl)
        row.addStretch()
        row.addWidget(self.stabStableLbl)
        stability_lay.addLayout(row)
        stability_lay.addWidget(self.stabBar)
        lay.addWidget(stability)
        lay.addWidget(QLabel('Recent activity', objectName='cardTitle'))
        self.activity = QListWidget()
        self.activity.setMinimumHeight(110)
        self.activity.setMaximumHeight(180)
        self.activity.addItem('No alerts this session. Start monitoring to watch for unknown faces.')
        lay.addWidget(self.activity)
        self.statusLine = QLabel('Camera off • monitoring stopped', objectName='stepHint')
        self.statusLine.setWordWrap(True)
        lay.addWidget(self.statusLine)
        lay.addStretch()
        self.facesPage = QWidget()
        faces_lay = QVBoxLayout(self.facesPage)
        faces_lay.setContentsMargins(28, 28, 28, 24)
        self.faceManager = face_manager.FaceManager(self)
        faces_lay.addWidget(self.faceManager)
        # Native Windows font metrics must not force the entire window wider
        # than a small display. Keep face controls reachable by scrolling,
        # just like the dashboard and enrollment/settings dialogs.
        faces_scroll = QScrollArea()
        faces_scroll.setWidgetResizable(True)
        faces_scroll.setFrameShape(QFrame.Shape.NoFrame)
        faces_scroll.setWidget(self.facesPage)
        self.pages.addWidget(faces_scroll)
        self._show_dashboard()
        self._refresh_stats()
        self._refresh_license_ui()
        self._licenseTimer = QTimer(self)
        self._licenseTimer.timeout.connect(self._refresh_license_ui)
        self._licenseTimer.start(60_000)
        self._themeTimer = QTimer(self)
        self._themeTimer.timeout.connect(self._check_system_theme)
        self._themeTimer.start(5000)
        app = QApplication.instance()
        if app:
            app.aboutToQuit.connect(self._shutdown)

    def _apply_theme(self):
        from gui import theme
        selection = settings_store.load_settings()['theme']
        self._applied_theme = theme.resolve_theme(selection)
        self._themeSelection = selection
        css = load_stylesheet(selection)
        QApplication.instance().setStyleSheet(css)
        self.setStyleSheet(css)

    def _check_system_theme(self):
        from gui import theme
        if self._themeSelection == 'system' and theme.system_theme() != self._applied_theme:
            self._apply_theme()

    def _setup_system_tray(self):
        self.tray = QSystemTrayIcon(app_icon(), self)
        menu = QMenu(self)
        menu.addAction('Show dashboard', self.showNormal)
        menu.addAction('Quit', self._quit_app)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self._on_tray_activated)
        if QSystemTrayIcon.isSystemTrayAvailable():
            self.tray.show()

    def _setup_actions(self):
        self.actStartMonitor = QAction('Start monitoring', self, triggered=self._start_monitor)
        self.actStartMonitor.setShortcut('Ctrl+S')
        self.actStopMonitor = QAction('Stop monitoring', self, triggered=self._stop_monitor)
        self.actStopMonitor.setShortcut('Ctrl+Shift+S')
        self.actStopMonitor.setEnabled(False)
        self.addActions([self.actStartMonitor, self.actStopMonitor])

    def _build_card(self, parent, title, value, subtitle=''):
        card = QFrame(objectName='card')
        card.setProperty('class', 'card')
        layout = QVBoxLayout(card)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.addWidget(QLabel(title, objectName='cardTitle'))
        label = QLabel(value, objectName='cardValue')
        layout.addWidget(label)
        layout.addWidget(QLabel(subtitle, objectName='cardSubtitle'))
        parent.addWidget(card)
        return label

    def _license_manager(self):
        """Build the real licensing manager from the configured server URL."""
        try:
            network = licensing.configured_network()
            return licensing.LicensingManager(network=network)
        except Exception as exc:
            self._set_banner(f'License configuration error: {exc}')
            return licensing.LicensingManager(network=None)

    @staticmethod
    def _license_attention(status):
        if status.state == 'invalid':
            return (f'License invalid ({status.reason or status.message or "unknown reason"}) '
                    '— open Activation & license.')
        if status.state == 'expired':
            return 'License expired — open Activation & license to renew or activate a key.'
        if status.state == 'grace':
            return ('License expired but within the offline grace period — monitoring '
                    'is read-only. Open Activation & license to renew.')
        if status.state == 'unlicensed':
            return ('No license activated. Start the free trial or activate a key in '
                    'Activation & license.')
        return None

    def _refresh_license_ui(self):
        """Update the dashboard card from real stored license state."""
        try:
            status = self._license_manager().status()
        except Exception as exc:
            status = licensing.LicenseStatus(
                state='invalid', reason='ui_error', message=str(exc),
                requires_attention=True)
        self._license_state = status
        headline, detail = license_dialog.summarize(status)
        if status.state in ('valid', 'trial') and (
                status.plan or status.tier) in (licensing.TIER_FREE, 'trial'):
            used_c, limit_c, _ = licensing.capture_quota()
            used_e, limit_e, _ = licensing.export_quota()
            detail += (f' Free captures today: {used_c}/{limit_c}; '
                       f'exports: {used_e}/{limit_e}.')
        if hasattr(self, 'license_card_val'):
            self.license_card_val.setText(headline)
            self.license_card_sub.setText(detail)
        attention = self._license_attention(status)
        if attention:
            self._set_banner(attention)
        elif status.state in ('valid', 'trial') and self.statusBanner.text().startswith(
                ('No license', 'License', 'Monitoring requires')):
            self._set_banner(f'License {status.state} — '
                             f'{status.license_tier or status.plan or "free"} active. '
                             'You can start monitoring.')
        running = bool(self._monitor_thread and self._monitor_thread.isRunning())
        if running and not status.can_start:
            self._license_stopped_monitor = True
            self._stop_monitor()
            self._set_banner('License no longer permits recording — monitoring stopped. '
                             'Open Activation & license.')
        return status

    def _open_license(self):
        try:
            manager = self._license_manager()
            dialog = license_dialog.LicenseDialog(self, manager=manager)
        except Exception as exc:
            self._set_banner(f'Cannot open Activation & license: {exc}')
            return
        dialog.licenseChanged.connect(lambda _status: self._refresh_license_ui())
        dialog.exec()
        self._refresh_license_ui()

    def _open_checkout(self):
        """Open the configured upgrade URL; never invent a storefront."""
        url = config.checkout_url()
        if not url:
            self._set_banner('No checkout URL is configured. Ask your administrator '
                             'to set SENTINELFACE_CHECKOUT_URL to enable upgrades.')
            return False
        qurl = QUrl(url)
        if qurl.scheme() not in ('http', 'https') or not qurl.host():
            self._set_banner('The configured checkout URL is not a valid http(s) address.')
            return False
        if not QDesktopServices.openUrl(qurl):
            self._set_banner(f'Could not open the upgrade page. URL: {url}')
            return False
        return True

    def _select_page(self, index):
        self.pages.setCurrentIndex(index)
        for position, button in enumerate(self.navButtons.values()):
            button.setChecked(position == index)

    def _show_dashboard(self):
        self._select_page(0)
        self._refresh_stats()

    def _manage_faces(self):
        # Enrollment and privacy reset must not race an active camera/recorder.
        if self._monitor_thread and self._monitor_thread.isRunning():
            self.faceManager.setEnabled(False)
            self._stop_monitor()
        self.faceManager.refresh()
        if self._monitor_thread and self._monitor_thread.isRunning():
            self.faceManager.lblStatus.setText("Stopping monitoring and finalizing recording before editing…")
        self._select_page(1)

    def _open_review(self):
        from gui import review_dialog
        if self._monitor_thread and self._monitor_thread.isRunning():
            self._set_banner('Stop monitoring to review finalized events.')
            return
        config.RECORD_DIR.mkdir(parents=True, exist_ok=True)
        dialog = review_dialog.ReviewDialog(self)
        dialog.exec()

    def _open_recordings(self):
        """Kept for scripts/tests that call the folder shortcut directly."""
        from PyQt6.QtCore import QUrl
        from PyQt6.QtGui import QDesktopServices
        config.RECORD_DIR.mkdir(parents=True, exist_ok=True)
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(config.RECORD_DIR))):
            self._set_banner('Could not open recordings. Folder: ' + str(config.RECORD_DIR))

    def _fix_camera(self):
        from gui import camera_dialog, permissions
        camera_dialog.show_camera_error(self, 'Check that the camera is connected and not in use by another app.',
                                        detail=permissions.camera_permission_hint())

    def _open_settings(self):
        st = settings_store.load_settings()
        dialog = settings_dialog.SettingsDialog(self, **{k: v for k, v in st.items() if k != 'camera_index'}, camera_index=st['camera_index'])
        if not dialog.exec():
            return
        try:
            values = dialog.values()
            settings_store.save_settings(values)
            enroll.set_threshold(values['sensitivity'])
            from gui import autostart
            ok, message = autostart.apply(values['auto_start'])
            if self._monitor_thread and self._monitor_thread.isRunning():
                self._monitor_thread.engine.settings.update(values)
                if values['camera_index'] != st['camera_index']:
                    self._stop_monitor()
            self._apply_theme()
            self._set_banner('Settings saved.' if ok else 'Settings saved, but ' + message)
        except Exception as exc:
            self._set_banner('Could not save settings: ' + str(exc))

    def _start_monitor(self):
        if self._monitor_thread and self._monitor_thread.isRunning():
            return
        status = self._refresh_license_ui()
        if not status.can_start:
            reason = status.message or status.reason or 'no active entitlement'
            self._set_banner(f'Monitoring requires an active license or trial ({reason}). '
                             'Open Activation & license to continue.')
            return
        manager = self._license_manager()
        if not licensing.can_capture(manager):
            used, limit, _ = licensing.capture_quota()
            upgrade = (' Upgrade to Pro to keep monitoring today.'
                       if config.checkout_url() else '')
            self._set_banner(
                f'Daily free capture limit reached ({used}/{limit}). '
                f'Monitoring resumes tomorrow.{upgrade}')
            return
        import security
        security.audit('monitor_start_requested', source='gui')
        self._stop_requested = False
        if self._monitor_thread:
            self._monitor_thread.deleteLater()
        self._monitor_thread = monitor_thread.MonitorThread(self)
        self._monitor_thread.statusChanged.connect(self._on_status)
        self._monitor_thread.detectionEvent.connect(self._on_detection)
        self._monitor_thread.detectionStats.connect(self._on_detection_stats)
        self._monitor_thread.recordingStarted.connect(self._on_record_start)
        self._monitor_thread.recordingStopped.connect(self._on_record_stop)
        self._monitor_thread.errorOccurred.connect(self._on_error)
        self._monitor_thread.finished.connect(self._monitor_finished)
        self.btnStart.hide()
        self.btnStop.show()
        self.btnStop.setEnabled(True)
        self.actStartMonitor.setEnabled(False)
        self.actStopMonitor.setEnabled(True)
        self.faceManager.setEnabled(False)
        self._set_banner('Starting • preparing verified models and camera…')
        licensing.record_capture(manager)
        self._monitor_thread.start_monitoring(settings_store.load_settings()['camera_index'])

    def _stop_monitor(self):
        import security
        security.audit('monitor_stop_requested', source='gui')
        if self._monitor_thread and self._monitor_thread.isRunning():
            self._monitor_thread.stop()
            self._stop_requested = True
            self.btnStop.setEnabled(False)
            self._set_banner('Stopping • releasing camera and finalizing recording…')
        else:
            self._monitor_finished()

    def _monitor_finished(self):
        self.btnStart.show()
        self.btnStop.hide()
        self.actStartMonitor.setEnabled(True)
        self.actStopMonitor.setEnabled(False)
        self.faceManager.setEnabled(True)
        if self.pages.currentIndex() == 1:
            self.faceManager.refresh()
            self.faceManager.lblStatus.setText("Monitoring stopped. You can safely manage faces.")
        self._recording_session = None
        self._on_status('stopped')
        if getattr(self, '_license_stopped_monitor', False):
            self._license_stopped_monitor = False
            self._set_banner('License no longer permits recording — monitoring stopped. '
                             'Open Activation & license.')
        elif getattr(self, '_stop_requested', False):
            self._set_banner('Monitoring stopped • camera released. Start again when you are ready.')
        self._refresh_stats()

    def _on_status(self, status):
        labels = {'starting': 'Starting', 'monitoring': 'Monitoring', 'no-camera': 'No camera', 'stopped': 'Stopped'}
        self.statusDot.setText(labels.get(status, status))
        self._refresh_status_style(status)
        if status == 'monitoring':
            self._set_banner('Monitoring active • only confirmed unknown faces create alerts.')
            self.statusLine.setText('Camera on • analyzing up to 8 frames per second')
            self.btnFixCam.hide()
        elif status == 'no-camera':
            self.statusLine.setText('Camera unavailable • reconnecting automatically')
            self.btnFixCam.show()
        elif status == 'stopped':
            self.statusLine.setText('Camera off • monitoring stopped')
            self.stabStateLbl.setText('Camera off')
            self.stabStableLbl.setText('Not monitoring')
            self.stabBar.setValue(0)
        self.tray.setToolTip(f'{config.APP_NAME} — {labels.get(status, status)}')

    def _refresh_status_style(self, state):
        self.statusDot.setProperty('state', state)
        self.statusDot.style().unpolish(self.statusDot)
        self.statusDot.style().polish(self.statusDot)

    def _set_banner(self, text):
        self.statusBanner.setText(text)

    def _on_detection(self, stranger_found, face_count):
        if not stranger_found:
            return
        from datetime import datetime
        text = f'{datetime.now():%H:%M:%S}  •  Unknown face confirmed ({face_count})'
        if self.activity.count() == 1 and self.activity.item(0).text().startswith('No alerts'):
            self.activity.clear()
        self.activity.insertItem(0, text)
        while self.activity.count() > 100:
            self.activity.takeItem(self.activity.count()-1)
        self._set_banner('Unknown face confirmed • event captured.')
        if settings_store.load_settings()['visual_alerts']:
            self.tray.showMessage(config.APP_NAME, 'An unknown face was detected.', QSystemTrayIcon.MessageIcon.Warning)

    def _on_detection_stats(self, confidence, face_count, state, stable):
        self.stabBar.setValue(round(confidence))
        self.stabStateLbl.setText(f'{"Unknown face" if state == "stranger" else "No confirmed unknowns"} • {face_count} face(s)')
        self.stabStableLbl.setText('Confirmed' if stable else 'Checking…')

    def _on_record_start(self, session_dir):
        self._recording_session = session_dir
        self.statusLine.setText('Recording unknown-face event • stored locally')
        self._refresh_stats()

    def _on_record_stop(self, session_dir, duration):
        self._recording_session = None
        self.statusLine.setText(f'Recording saved • {duration:.1f} seconds')
        self._refresh_stats()

    def _on_error(self, msg):
        self._set_banner(str(msg).split('\n')[0])
        self.statusLine.setText('Check the status above. Stop and restart monitoring after resolving errors.')
        if 'camera' in str(msg).lower():
            self.btnFixCam.show()

    def _refresh_stats(self):
        if not hasattr(self, 'face_card_val'):
            return
        data = enroll.load_owner()
        self.face_card_val.setText(str(len(np.unique(data['people']))) if data else '0')
        try:
            self.record_card_val.setText(str(sum(p.is_dir() for p in config.RECORD_DIR.iterdir())))
        except OSError:
            self.record_card_val.setText('—')

    def _on_tray_activated(self, reason):
        if reason == QSystemTrayIcon.ActivationReason.DoubleClick:
            self.showNormal()
            self.raise_()

    def closeEvent(self, event):
        if QSystemTrayIcon.isSystemTrayAvailable():
            import security
            security.audit('window_closed_to_tray')
            self.hide()
            event.ignore()
        else:
            self._quit_app()
            event.accept()

    def _shutdown(self):
        if self._monitor_thread and self._monitor_thread.isRunning():
            self._monitor_thread.stop()
            self._monitor_thread.wait()  # never destroy a running QThread

    def _quit_app(self):
        self._shutdown()
        QCoreApplication.quit()


def main():
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    window = SentinelFaceApp()
    window.show()
    return app.exec()


if __name__ == '__main__':
    sys.exit(main())
