"""
SentinelFace main application.

Entry point: python main.py   (shows the setup/entrypoint wizard)
Also runs as a system service via: python main.py monitor  (hidden duty-cycled monitor)
"""

import ctypes
import os
import signal
import sys
import time
from pathlib import Path

import numpy as np
from PyQt6.QtCore import QCoreApplication, QTimer, Qt
from PyQt6.QtGui import QAction, QIcon, QCloseEvent
from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QSystemTrayIcon, QMessageBox,
    QMenu, QLabel, QFrame, QVBoxLayout, QHBoxLayout, QWidget,
)

import config
import guard
import enroll
try:
    from gui import monitor_thread
    from gui import face_manager
    from gui import settings_dialog
    from gui import enrollment_wizard
    from gui import settings_store
except ImportError:  # frozen (PyInstaller) onefile builds
    import monitor_thread
    import face_manager
    import settings_dialog
    import enrollment_wizard
    import settings_store


def load_stylesheet(theme="dark"):
    """Load the theme stylesheet (gui/styles.qss or gui/styles_light.qss);
    frozen-safe. Returns "" when the file cannot be found."""
    name = "styles.qss" if str(theme).lower() != "light" else "styles_light.qss"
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
    """Main GUI window for SentinelFace."""

    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"{config.APP_NAME} — Security Monitor")
        self.resize(1024, 720)
        self._apply_theme()
        self._setup_system_tray()
        self._setup_menus()
        self._setup_ui()

        # monitoring state
        self._monitor_thread = None
        self._recording_session = None
        # initial state: monitor stopped, so Start is enabled and Stop is not
        self.actStartMonitor.setEnabled(True)
        self.actStopMonitor.setEnabled(False)

    def _apply_theme(self):
        """Apply the saved theme (dark by default)."""
        try:
            theme = settings_store.load_settings().get("theme", "dark")
        except Exception:
            theme = "dark"
        self.setStyleSheet(load_stylesheet(theme))

    # ---------------------------------------------------------------- tray
    def _setup_system_tray(self):
        self.tray = QSystemTrayIcon(self)
        icon_path = Path(__file__).resolve().parent / "icon.ico"
        if icon_path.exists():
            self.tray.setIcon(QIcon(str(icon_path)))
        else:
            self.tray.setIcon(QIcon.fromTheme("security-high"))
        self.tray.setToolTip(f"{config.APP_NAME} — Monitor idle")
        # menu
        show_act = QAction("Show", self, triggered=self.show)
        quit_act = QAction("Quit", self, triggered=self._quit_app)
        tray_menu = QMenu(self)
        tray_menu.addAction(show_act)
        tray_menu.addAction(quit_act)
        self.tray.setContextMenu(tray_menu)
        self.tray.activated.connect(self._on_tray_activated)
        self.tray.show()

    def _setup_menus(self):
        menubar = self.menuBar()
        # File menu
        file_menu = menubar.addMenu("File")
        exit_act = QAction("Exit", self, triggered=self._quit_app)
        file_menu.addAction(exit_act)

        # Enrollment menu
        enroll_menu = menubar.addMenu("Enrollment")
        enroll_act = QAction("Enroll New Faces", self, triggered=self._enroll)
        manage_act = QAction("Manage / Remove Faces", self, triggered=self._manage_faces)
        retrain_act = QAction("Retrain All Faces", self, triggered=self._retrain)
        enroll_menu.addAction(enroll_act)
        enroll_menu.addAction(manage_act)
        enroll_menu.addAction(retrain_act)

        # Monitor menu (start/stop the duty-cycled monitor thread)
        monitor_menu = menubar.addMenu("Monitor")
        self.actStartMonitor = QAction("Start Monitor", self,
                                       triggered=self._start_monitor)
        self.actStopMonitor = QAction("Stop Monitor", self,
                                      triggered=self._stop_monitor)
        monitor_menu.addAction(self.actStartMonitor)
        monitor_menu.addAction(self.actStopMonitor)

        # Settings menu
        settings_menu = menubar.addMenu("Settings")
        settings_act = QAction("Settings", self, triggered=self._open_settings)
        settings_menu.addAction(settings_act)

        # Help menu
        help_menu = menubar.addMenu("Help")
        about_act = QAction("About", self, triggered=self._about)
        help_menu.addAction(about_act)

    def _setup_ui(self):
        # Central stacked widget (simplified: just hold the status cards)
        self.central = QWidget()
        self.setCentralWidget(self.central)
        lay = QVBoxLayout(self.central)
        lay.setContentsMargins(24, 24, 24, 24)
        lay.setSpacing(24)

        # Header info
        self.header = QFrame()
        self.header.setObjectName("header")
        hlay = QHBoxLayout(self.header)
        self.titleLbl = QLabel(f"{config.APP_NAME} — Status")
        self.titleLbl.setObjectName("pageTitle")
        self.statusDot = QLabel("inactive")
        self.statusDot.setObjectName("statusDot")
        self.statusDot.setProperty("id", "inactive")
        hlay.addWidget(self.titleLbl)
        hlay.addStretch(1)
        hlay.addWidget(self.statusDot)
        lay.addWidget(self.header)

        # Stats cards row
        self.cards = QFrame()
        self.cards.setObjectName("cards")
        cl = QHBoxLayout(self.cards)
        cl.setSpacing(20)
        self.face_card_val = self._build_card(cl, "Faces Enrolled", "0", "#16a34a")
        self.record_card_val = self._build_card(cl, "Recordings", "0", "#3b82f6")
        self.last_card_val = self._build_card(cl, "Last Recording", "—", "#eab308")
        lay.addWidget(self.cards)

        # Bottom status line
        self.statusLine = QLabel("System idle — camera released, LED off between samples")
        self.statusLine.setObjectName("stepHint")
        self.statusLine.setToolTip(
            "Duty-cycled monitor: the camera opens for a ~1 s sample every "
            "5 s and stays off (LED dark) between samples. When anyone "
            "unrecognized is spotted, webcam + screen recording starts "
            "automatically and stops after the last stranger is gone."
        )
        lay.addWidget(self.statusLine)

    def _build_card(self, parent, title, value, accent, value_key=""):
        card = QFrame()
        card.setObjectName("card")
        cl = QVBoxLayout(card)
        cl.setSpacing(6)
        cl.addWidget(QLabel(title, objectName="cardTitle"))
        val = QLabel(value, objectName="cardValue")
        val.setProperty("class", "cardValue")
        cl.addWidget(val)
        cl.addStretch(1)
        parent.addWidget(card)
        return val

    # ---------------------------------------------------------------- actions
    def _quit_app(self):
        if self._monitor_thread and self._monitor_thread.isRunning():
            self._monitor_thread.stop()
        QCoreApplication.quit()

    def _on_tray_activated(self, reason):
        if reason == QSystemTrayIcon.ActivationReason.DoubleClick:
            self.showNormal()
            self.raise_()

    def _enroll(self):
        data = enroll.load_owner()
        dlg = enrollment_wizard.EnrollmentWizard(self, merge_with=data)
        if dlg.exec():
            self._refresh_stats()

    def _manage_faces(self):
        from PyQt6.QtWidgets import QDialog, QVBoxLayout
        dlg = QDialog(self)
        dlg.setWindowTitle(f"Manage Faces — {config.APP_NAME}")
        dlg.resize(640, 520)
        lay = QVBoxLayout(dlg)
        fm = face_manager.FaceManager(dlg)
        lay.addWidget(fm)
        dlg.exec()
        self._refresh_stats()

    def _retrain(self):
        if QMessageBox.question(
            self, "Retrain faces",
            "This will replace all existing enrolled faces. Continue?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            return
        # just re-enroll starting fresh — user will walk through wizard
        self._enroll()

    def _open_settings(self):
        data = enroll.load_owner()
        current_sens = 0.34
        if data is not None:
            current_sens = float(data["threshold"])
        st = settings_store.load_settings()
        sdlg = settings_dialog.SettingsDialog(
            self,
            sensitivity=current_sens,
            cycle_seconds=config.CYCLE_SECONDS,
            stale_seconds=config.STALE_SECONDS,
            auto_start=st.get("auto_start", False),
            theme=st.get("theme", "dark"),
        )
        if sdlg.exec():
            vals = sdlg.values()
            # apply new settings
            config.STALE_SECONDS = vals["stale_seconds"]
            config.CYCLE_SECONDS = vals["cycle_seconds"]
            settings_store.save_settings(vals)
            # persist the sensitivity threshold to owner.npz and, while the
            # monitor is running, override the threshold used by guard.analyze()
            sens = vals.get("sensitivity")
            if sens is not None:
                enroll.set_threshold(sens)
                if self._monitor_thread is not None:
                    self._monitor_thread.set_threshold_override(sens)
                    if self._monitor_thread.isRunning():
                        self.statusLine.setText(
                            f"Sensitivity updated to {sens:.2f}"
                        )
            if vals.get("theme"):
                self._apply_theme()
            self._refresh_stats()

    def _about(self):
        QMessageBox.about(
            self,
            f"About {config.APP_NAME}",
            f"{config.APP_NAME} v2.0\n\n"
            "Face-aware, duty-cycled security monitor for Windows laptops.\n"
            "Enroll trusted faces (1–50); strangers trigger simultaneous "
            "audio+video recording, muxed to real-time MP4 with "
            "timestamped intruder snapshots.\n\n"
            f"Source: {config.APP_DIR}\n\n"
            "Open-source. For authorized use only."
        )

    # ---------------------------------------------------------------- monitoring
    def _start_monitor(self):
        if self._monitor_thread and self._monitor_thread.isRunning():
            return
        duration = 0.0
        self._monitor_thread = monitor_thread.MonitorThread()
        sens = settings_store.load_settings().get("sensitivity")
        if sens is not None:
            self._monitor_thread.set_threshold_override(sens)
        self.actStartMonitor.setEnabled(True)
        self.actStopMonitor.setEnabled(False)
        self._monitor_thread.statusChanged.connect(self._on_status)
        self._monitor_thread.detectionEvent.connect(self._on_detection)
        self._monitor_thread.recordingStarted.connect(self._on_record_start)
        self._monitor_thread.recordingStopped.connect(self._on_record_stop)
        self._monitor_thread.errorOccurred.connect(self._on_error)
        self._monitor_thread.start_monitoring(
            camera_index=config.CAMERA_INDEX,
            duration=duration,
        )
        self.statusDot.setProperty("id", "active")
        self.statusDot.setStyleSheet(
            "background: #16a34a; color: #ffffff; border-radius: 10px; padding: 2px 10px;"
        )
        self.statusLine.setText("Monitor active — camera samples every 5 s")
        self._refresh_stats()
        self.tray.setToolTip(f"{config.APP_NAME} — Monitoring active")

    def _stop_monitor(self):
        self.actStartMonitor.setEnabled(True)
        self.actStopMonitor.setEnabled(False)
        if self._monitor_thread and self._monitor_thread.isRunning():
            self._monitor_thread.stop()
        self.statusDot.setProperty("id", "inactive")
        self.statusDot.setStyleSheet(
            "background: #ef4444; color: #ffffff; border-radius: 10px; padding: 2px 10px;"
        )
        self.statusLine.setText("Monitor stopped — camera released, LED off")
        self._refresh_stats()
        self.tray.setToolTip(f"{config.APP_NAME} — Monitor idle")

    def _on_status(self, status):
        # map internal status to UI
        mapping = {"monitoring": "active", "idle": "inactive", "stopped": "inactive"}
        mapped = mapping.get(status, "inactive")
        self.statusDot.setProperty("id", mapped)
        # re-apply style
        self.statusDot.styleSheetChanged.emit() if hasattr(
            self.statusDot.styleSheetChanged.emit, '__call__') else None
        # simple re-style:
        self._refresh_status_style(mapped)

    def _refresh_status_style(self, state):
        colors = {
            "active": "#16a34a",
            "inactive": "#ef4444",
            "paused": "#eab308",
        }
        c = colors.get(state, "#6b7280")
        self.statusDot.setStyleSheet(
            f"background: {c}; color: #ffffff; border-radius: 10px; padding: 2px 10px;"
        )

    def _on_detection(self, stranger_found, face_count):
        """Called when a sample period detects strangers."""
        if stranger_found:
            # visual feedback on main window
            self.statusLine.setText(
                f"Stranger detected! ({face_count} face(s) unrecognized)"
            )
        else:
            self.statusLine.setText(
                "Stranger left — recording stopping"
            )

    def _on_record_start(self, session_dir):
        self._recording_session = session_dir
        self._refresh_stats()
        # update tray
        self.tray.setToolTip(
            f"{config.APP_NAME} — Recording ({session_dir})"
        )

    def _on_record_stop(self, session_dir, duration):
        self._recording_session = None
        self._refresh_stats()
        self.statusLine.setText(
            f"Recording stopped ({duration:.1f}s) — saved to {session_dir}"
        )
        self.tray.setToolTip(f"{config.APP_NAME} — Monitor idle")

    def _on_error(self, msg):
        QMessageBox.critical(self, "SentinelFace error", msg)
        self.tray.setToolTip(f"{config.APP_NAME} — Error")

    # ---------------------------------------------------------------- legacy: run as monitor

    def _refresh_stats(self):
        data = enroll.load_owner()
        if data is not None:
            unique = int(len(np.unique(data["people"])))
            self.face_card_val.setText(str(unique))
            self.face_card_val.setToolTip(
                f"Enrolled faces ({unique}). Monitor ignores them; strangers trigger recording."
            )
        # count recordings in RECORD_DIR
        try:
            from pathlib import Path
            rec_dir = Path(config.RECORD_DIR)
            if rec_dir.exists():
                count = len([p for p in rec_dir.iterdir() if p.is_dir()])
            else:
                count = 0
            self.record_card_val.setText(str(count))
        except Exception:
            self.record_card_val.setText("0")
        # last recording timestamp/duration
        try:
            from pathlib import Path
            last_rec = Path(config.RECORD_DIR) / "last_session.txt"
            if last_rec.exists():
                txt = last_rec.read_text().strip()
                self.last_card_val.setText(txt)
            else:
                self.last_card_val.setText("—")
        except Exception:
            self.last_card_val.setText("—")

    # ----------------------------------------------------------------

def main():
    app = QApplication(sys.argv)
    app.setApplicationName(config.APP_NAME)
    app.setOrganizationName(config.ORGANIZATION)

    window = SentinelFaceApp()
    window.show()
    # initially idle
    window._refresh_status_style("inactive")
    window.statusLine.setText(
        "System idle — camera released, LED off between samples"
    )
    sys.exit(app.exec())


if __name__ == "__main__":
    main()