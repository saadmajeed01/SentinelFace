"""
SentinelFace main application window.

A single-window dashboard with a navigation sidebar, quick actions, live
status cards, and a non-blocking status banner. The duty-cycled monitor runs
in a worker thread (see gui/monitor_thread.py) and reports status through
Qt signals.
"""

import sys
from pathlib import Path

import numpy as np
from PyQt6.QtCore import QCoreApplication, QTimer, Qt
from PyQt6.QtGui import QAction, QIcon
from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QSystemTrayIcon, QMessageBox,
    QMenu, QLabel, QFrame, QVBoxLayout, QHBoxLayout, QWidget,
    QToolButton, QSizePolicy, QProgressBar,
)

import config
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


def app_icon():
    """Return the SentinelFace QIcon (frozen-safe)."""
    from PyQt6.QtGui import QIcon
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
    """Main GUI window for SentinelFace."""

    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"{config.APP_NAME} — Security Monitor")
        self.setWindowIcon(app_icon())
        self.resize(1120, 760)
        self.setMinimumSize(940, 640)
        self._apply_theme()
        # Follow Windows theme changes when "System Default" is selected
        self._themeTimer = QTimer(self)
        self._themeTimer.timeout.connect(self._check_system_theme)
        self._themeTimer.start(5000)
        self._setup_system_tray()
        self._setup_actions()
        self._setup_ui()

        # monitoring state
        self._monitor_thread = None
        self._recording_session = None
        self.actStartMonitor.setEnabled(True)
        self.actStopMonitor.setEnabled(False)

    def _apply_theme(self):
        """Apply the selected theme to the whole application."""
        from gui import theme as theme_mod
        try:
            selection = settings_store.load_settings().get(
                "theme", theme_mod.SYSTEM)
        except Exception:
            selection = theme_mod.SYSTEM
        resolved = theme_mod.resolve_theme(selection)
        css = load_stylesheet(selection)
        app = QApplication.instance()
        if app is not None:
            app.setStyleSheet(css)
            app.setWindowIcon(app_icon())
        self.setStyleSheet(css)
        self._applied_theme = resolved
        self._themeSelection = selection

    def _check_system_theme(self):
        from gui import theme as theme_mod
        if getattr(self, "_themeSelection", None) != theme_mod.SYSTEM:
            return
        actual = theme_mod.system_theme()
        if actual != getattr(self, "_applied_theme", None):
            self._apply_theme()

    # ---------------------------------------------------------------- tray
    def _setup_system_tray(self):
        self.tray = QSystemTrayIcon(self)
        icon_path = Path(__file__).resolve().parent / "icon.ico"
        if icon_path.exists():
            self.tray.setIcon(QIcon(str(icon_path)))
        else:
            self.tray.setIcon(QIcon.fromTheme("security-high"))
        self.tray.setToolTip(f"{config.APP_NAME} — Monitor idle")
        show_act = QAction("Show", self, triggered=self.show)
        quit_act = QAction("Quit", self, triggered=self._quit_app)
        tray_menu = QMenu(self)
        tray_menu.addAction(show_act)
        tray_menu.addAction(quit_act)
        self.tray.setContextMenu(tray_menu)
        self.tray.activated.connect(self._on_tray_activated)
        self.tray.show()

    def _setup_actions(self):
        """Actions live on the sidebar/buttons only — no duplicate menu bar."""
        from PyQt6.QtGui import QKeySequence
        self.actStartMonitor = QAction("Start Monitor", self,
                                       triggered=self._start_monitor)
        self.actStartMonitor.setShortcut(QKeySequence("Ctrl+S"))
        self.actStopMonitor = QAction("Stop Monitor", self,
                                      triggered=self._stop_monitor)
        self.actStopMonitor.setShortcut(QKeySequence("Ctrl+Q"))
        self.addAction(self.actStartMonitor)
        self.addAction(self.actStopMonitor)

    # ---------------------------------------------------------------- ui
    def _setup_ui(self):
        self.central = QWidget()
        self.setCentralWidget(self.central)
        root = QHBoxLayout(self.central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        # -------------------------------- sidebar
        sidebar = QFrame(objectName="sidebar")
        side = QVBoxLayout(sidebar)
        side.setContentsMargins(0, 0, 0, 16)
        side.setSpacing(4)
        brand = QWidget()
        brandLay = QHBoxLayout(brand)
        brandLay.setContentsMargins(18, 18, 12, 16)
        brandLay.setSpacing(10)
        icon_path = Path(__file__).resolve().parent / "icon.ico"
        if icon_path.exists():
            from PyQt6.QtGui import QPixmap
            logo = QLabel()
            logo.setPixmap(QPixmap(str(icon_path)).scaled(
                36, 36, Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation))
            brandLay.addWidget(logo)
        brandLay.addWidget(QLabel(config.APP_NAME, objectName="appTitle"))
        side.addWidget(brand)
        self.navButtons = {}
        for label, slot in (
            ("Dashboard", self._show_dashboard),
            ("Enroll Faces", self._enroll),
            ("Manage Faces", self._manage_faces),
            ("Settings", self._open_settings),
            ("About", self._about),
        ):
            btn = QToolButton()
            btn.setText(label)
            btn.setObjectName("navItem")
            btn.setProperty("class", "navItem")
            btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
            btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            btn.clicked.connect(slot)
            side.addWidget(btn)
            self.navButtons[label] = btn
        self.navButtons["Dashboard"].setCheckable(True)
        self.navButtons["Dashboard"].setChecked(True)
        side.addStretch(1)
        foot = QLabel("  v2.0  •  Private by design", objectName="sideFoot")
        side.addWidget(foot)
        root.addWidget(sidebar)

        # -------------------------------- content
        content = QWidget()
        lay = QVBoxLayout(content)
        lay.setContentsMargins(30, 26, 30, 26)
        lay.setSpacing(18)

        self.header = QFrame(objectName="header")
        hlay = QHBoxLayout(self.header)
        hlay.setContentsMargins(0, 0, 0, 0)
        self.titleLbl = QLabel("Dashboard", objectName="pageTitle")
        self.subtitleLbl = QLabel("Your laptop, monitored only when it matters",
                                  objectName="pageSubtitle")
        headText = QVBoxLayout()
        headText.addWidget(self.titleLbl)
        headText.addWidget(self.subtitleLbl)
        hlay.addLayout(headText)
        hlay.addStretch(1)
        self.statusDot = QLabel("inactive", objectName="statusDot")
        self.statusDot.setProperty("id", "inactive")
        hlay.addWidget(self.statusDot, alignment=Qt.AlignmentFlag.AlignVCenter)
        lay.addWidget(self.header)

        # Status banner — non-blocking replacement for modal error dialogs
        self.statusBanner = QLabel(
            "Ready — enroll trusted faces, then start the monitor.",
            objectName="statusBanner")
        self.statusBanner.setWordWrap(True)
        self.statusBanner.setToolTip(
            "SentinelFace keeps the camera off between short samples. "
            "Enrolled faces are ignored; unknown faces start recording.")
        lay.addWidget(self.statusBanner)

        # Quick actions
        actions = QFrame(objectName="heroCard")
        actions.setProperty("class", "card")
        alay = QVBoxLayout(actions)
        alay.setContentsMargins(22, 20, 22, 20)
        alay.setSpacing(12)
        lead = QLabel("Take control", objectName="cardTitle")
        alay.addWidget(lead)
        btnrow = QHBoxLayout()
        self.btnStart = QToolButton()
        self.btnStart.setText("▶  Start Monitor")
        self.btnStart.setProperty("class", "primary")
        self.btnStart.setObjectName("actionPrimary")
        self.btnStart.clicked.connect(self._start_monitor)
        self.btnStop = QToolButton()
        self.btnStop.setText("■  Stop Monitor")
        self.btnStop.setProperty("class", "ghost")
        self.btnStop.setObjectName("actionGhost")
        self.btnStop.clicked.connect(self._stop_monitor)
        self.btnOpen = QToolButton()
        self.btnOpen.setText("Open Recordings")
        self.btnOpen.setProperty("class", "ghost")
        self.btnOpen.setObjectName("actionGhost")
        self.btnOpen.clicked.connect(self._open_recordings)
        self.btnFixCam = QToolButton()
        self.btnFixCam.setText("Fix Camera Access")
        self.btnFixCam.setProperty("class", "ghost")
        self.btnFixCam.setObjectName("actionGhost")
        self.btnFixCam.clicked.connect(self._fix_camera)
        self.btnFixCam.hide()
        for b in (self.btnStart, self.btnStop, self.btnOpen, self.btnFixCam):
            b.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
            b.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            btnrow.addWidget(b)
        self.btnStop.setEnabled(False)
        alay.addLayout(btnrow)
        lay.addWidget(actions)

        # Stats cards
        self.cards = QFrame(objectName="cards")
        cl = QHBoxLayout(self.cards)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(18)
        self.face_card_val = self._build_card(
            cl, "Faces Enrolled", "0", "trusted people")
        self.record_card_val = self._build_card(
            cl, "Recordings", "0", "captured sessions")
        self.last_card_val = self._build_card(
            cl, "Last Recording", "—", "most recent session")
        lay.addWidget(self.cards)

        # Detection stability (live metrics from the monitor thread)
        stability = QFrame(objectName="heroCard")
        stability.setProperty("class", "card")
        sl = QHBoxLayout(stability)
        sl.setContentsMargins(20, 14, 20, 14)
        sl.setSpacing(20)
        self.stabConfLbl = QLabel("0%", objectName="cardValue")
        self.stabConfLbl.setMinimumWidth(74)
        self.stabBar = QProgressBar()
        self.stabBar.setRange(0, 100)
        self.stabBar.setValue(0)
        self.stabBar.setObjectName("stabilityBar")
        self.stabStateLbl = QLabel("Clear", objectName="cardTitle")
        self.stabStateLbl.setMinimumWidth(90)
        self.stabStableLbl = QLabel("Waiting", objectName="cardSubtitle")
        self.stabStableLbl.setMinimumWidth(90)
        info = QVBoxLayout()
        info.addWidget(self.stabStateLbl)
        info.addWidget(self.stabStableLbl)
        head = QVBoxLayout()
        head.addWidget(QLabel("Detection Stability", objectName="cardTitle"))
        cap = QLabel("Live confidence and tracking stability",
                     objectName="cardSubtitle")
        cap.setWordWrap(True)
        head.addWidget(cap)
        sl.addLayout(head, 2)
        sl.addWidget(self.stabConfLbl)
        sl.addWidget(self.stabBar, 3)
        sl.addLayout(info, 1)
        lay.addWidget(stability)

        # How it works
        guide = QFrame(objectName="heroCard")
        guide.setProperty("class", "card")
        gl = QVBoxLayout(guide)
        gl.setContentsMargins(20, 16, 20, 16)
        gl.setSpacing(8)
        gl.addWidget(QLabel("How it works", objectName="cardTitle"))
        for step in (
            "1   Enroll the people who may use your laptop.",
            "2   The camera wakes briefly every 5 s (LED off between samples).",
            "3   Unknown faces start a timestamped A/V recording automatically.",
        ):
            s = QLabel(step, objectName="cardSubtitle")
            gl.addWidget(s)
        lay.addWidget(guide)

        # Bottom status line
        self.statusLine = QLabel(
            "System idle — camera released, LED off between samples")
        self.statusLine.setObjectName("stepHint")
        self.statusLine.setWordWrap(True)
        self.statusLine.setToolTip(
            "The camera opens for a ~1 s sample every 5 s and stays off "
            "(LED dark) between samples. Unknown faces start recording; "
            "enrolled faces never do.")
        lay.addWidget(self.statusLine)
        lay.addStretch(1)

        root.addWidget(content, 1)
        self._refresh_stats()

    def _build_card(self, parent, title, value, subtitle=""):
        card = QFrame(objectName="card")
        card.setProperty("class", "card")
        card.setMinimumHeight(120)
        cl = QVBoxLayout(card)
        cl.setContentsMargins(18, 16, 18, 16)
        cl.setSpacing(4)
        cl.addWidget(QLabel(title, objectName="cardTitle"))
        val = QLabel(value, objectName="cardValue")
        val.setProperty("class", "cardValue")
        cl.addWidget(val)
        if subtitle:
            cl.addWidget(QLabel(subtitle, objectName="cardSubtitle"))
        cl.addStretch(1)
        parent.addWidget(card)
        return val

    def _show_dashboard(self):
        self.titleLbl.setText("Dashboard")

    def _fix_camera(self):
        from gui import camera_dialog, permissions
        action = camera_dialog.show_camera_error(
            self,
            "SentinelFace needs camera access to detect faces.",
            detail=permissions.camera_permission_hint(),
            title="Enable camera access")
        if action in ("enabled", "retry"):
            self._set_banner("Camera access changed — checking again…")
            if self._monitor_thread and self._monitor_thread.isRunning():
                self._stop_monitor()
            self._start_monitor()
        elif action in ("awaiting", "settings"):
            # Windows privacy toggles cannot be set by the app: the user must
            # flip the setting, so wait for an explicit Retry instead of
            # spinning/restarting the monitor now.
            self._set_banner(
                "Settings opened — turn ON 'Let desktop apps access your "
                "camera', then press Fix Camera Access (Retry).")
            self.statusLine.setText(
                "Waiting for camera permission — monitoring resumes on Retry.")
            self.btnFixCam.show()

    def _open_recordings(self):
        """Open the recordings folder in Windows Explorer."""
        try:
            import os
            rec = Path(config.RECORD_DIR)
            rec.mkdir(parents=True, exist_ok=True)
            os.startfile(str(rec))
        except Exception as e:
            self._set_banner(f"Could not open the recordings folder: {e}")

    # ---------------------------------------------------------------- actions
    def closeEvent(self, event):
        """Window close (X) hides to the tray — monitoring keeps running.

        Only the explicit Quit action (tray menu / app exit) stops the
        monitor and ends the process.
        """
        import security
        security.audit("window_closed_to_tray",
                       monitoring=bool(self._monitor_thread and
                                       self._monitor_thread.isRunning()))
        self.hide()
        event.ignore()

    def _quit_app(self):
        if self._monitor_thread and self._monitor_thread.isRunning():
            self._monitor_thread.stop()
        QCoreApplication.quit()

    def _on_tray_activated(self, reason):
        if reason == QSystemTrayIcon.ActivationReason.DoubleClick:
            self.showNormal()
            self.raise_()

    def _enroll(self):
        try:
            data = enroll.load_owner()
        except Exception:
            data = None
        dlg = enrollment_wizard.EnrollmentWizard(self, merge_with=data)
        if dlg.exec():
            self._refresh_stats()

    def _manage_faces(self):
        from PyQt6.QtWidgets import QDialog
        dlg = QDialog(self)
        dlg.setWindowTitle(f"Manage Faces — {config.APP_NAME}")
        dlg.resize(720, 540)
        lay = QVBoxLayout(dlg)
        lay.addWidget(face_manager.FaceManager(dlg))
        dlg.exec()
        self._refresh_stats()

    def _retrain(self):
        if QMessageBox.question(
            self, "Retrain faces",
            "This will replace all existing enrolled faces. Continue?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        ) != QMessageBox.StandardButton.Yes:
            return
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
            config.STALE_SECONDS = vals["stale_seconds"]
            config.CYCLE_SECONDS = vals["cycle_seconds"]
            settings_store.save_settings(vals)
            from gui import autostart
            ok, msg = autostart.apply(bool(vals.get("auto_start")))
            if not ok:
                self._set_banner(f"Settings saved, but {msg}")
            sens = vals.get("sensitivity")
            if sens is not None:
                enroll.set_threshold(sens)
                if self._monitor_thread is not None:
                    self._monitor_thread.set_threshold_override(sens)
            if vals.get("theme"):
                self._apply_theme()
            self._refresh_stats()

    def _about(self):
        QMessageBox.about(
            self, f"About {config.APP_NAME}",
            f"{config.APP_NAME} v2.0\n\n"
            "Face-aware, duty-cycled security monitor for Windows laptops.\n"
            "Enroll trusted faces (1–50); strangers trigger simultaneous "
            "audio+video recording with timestamped intruder snapshots.\n\n"
            f"Data: {config.APP_DIR}\n\nOpen-source. For authorized use only.")

    # ---------------------------------------------------------------- monitoring
    def _start_monitor(self):
        if self._monitor_thread and self._monitor_thread.isRunning():
            return
        import security
        security.audit("monitor_start_requested", source="gui")
        self._monitor_thread = monitor_thread.MonitorThread()
        sens = settings_store.load_settings().get("sensitivity")
        if sens is not None:
            self._monitor_thread.set_threshold_override(sens)
        self.actStartMonitor.setEnabled(False)
        self.actStopMonitor.setEnabled(True)
        self.btnStart.setEnabled(False)
        self.btnStop.setEnabled(True)
        self._monitor_thread.statusChanged.connect(self._on_status)
        self._monitor_thread.detectionEvent.connect(self._on_detection)
        self._monitor_thread.detectionStats.connect(self._on_detection_stats)
        self._monitor_thread.recordingStarted.connect(self._on_record_start)
        self._monitor_thread.recordingStopped.connect(self._on_record_stop)
        self._monitor_thread.errorOccurred.connect(self._on_error)
        self._monitor_thread.start_monitoring(camera_index=config.CAMERA_INDEX)
        self._refresh_status_style("active")
        self.statusDot.setText("active")
        self._set_banner("Starting monitor — checking camera…")
        self.statusLine.setText("Monitor starting — camera will be checked shortly")
        self.tray.setToolTip(f"{config.APP_NAME} — Starting monitor")

    def _stop_monitor(self):
        import security
        security.audit("monitor_stop_requested", source="gui")
        self.actStartMonitor.setEnabled(True)
        self.actStopMonitor.setEnabled(False)
        self.btnStart.setEnabled(True)
        self.btnStop.setEnabled(False)
        if self._monitor_thread and self._monitor_thread.isRunning():
            self._monitor_thread.stop()
        self._refresh_status_style("inactive")
        self.statusDot.setText("inactive")
        self._set_banner("Monitor stopped — your camera is off.")
        self.statusLine.setText("Monitor stopped — camera released, LED off")
        self._refresh_stats()
        self.tray.setToolTip(f"{config.APP_NAME} — Monitor idle")

    def _on_status(self, status):
        mapping = {"monitoring": "active", "starting": "starting",
                   "idle": "inactive", "stopped": "inactive",
                   "no-camera": "paused"}
        mapped = mapping.get(status, "inactive")
        self._refresh_status_style(mapped)
        self.statusDot.setText(mapped)
        if mapped == "starting":
            self._set_banner("Checking camera… the monitor will start as soon as a camera is ready.")
            self.statusLine.setText("Starting — verifying camera access")
        elif mapped == "active":
            self._set_banner("Monitor active — watching for unknown faces.")
            self.statusLine.setText("Monitor active — camera samples every 5 s")
            self.btnFixCam.hide()
        elif mapped == "paused":
            self._set_banner("Camera unavailable — retrying automatically.")
            self.btnFixCam.show()

    def _refresh_status_style(self, state):
        colors = {"active": "#16a34a", "inactive": "#ef4444",
                  "paused": "#eab308", "starting": "#3b82f6"}
        c = colors.get(state, "#6b7280")
        self.statusDot.setStyleSheet(
            f"background: {c}; color: #ffffff; border-radius: 10px; "
            "padding: 2px 10px;")

    def _set_banner(self, text):
        self.statusBanner.setText(text)
        self.statusBanner.setProperty("state", "paused" if "unavailable" in text.lower() else "ok")
        self.statusBanner.style().unpolish(self.statusBanner)
        self.statusBanner.style().polish(self.statusBanner)

    def _on_detection(self, stranger_found, face_count):
        if stranger_found:
            self._set_banner(f"Unknown face detected — recording ({face_count} face(s)).")
            self.statusLine.setText("Recording — an unrecognized face is in frame")
        else:
            self._set_banner("Unknown face left — recording will stop shortly.")
            self.statusLine.setText("Stranger left — recording stopping")

    def _on_detection_stats(self, confidence, face_count, state, stable):
        """Update the Detection Stability panel with smoothed live metrics."""
        self.stabConfLbl.setText(f"{int(round(confidence))}%")
        self.stabBar.setValue(int(round(confidence)))
        self.stabStateLbl.setText(
            f"{'Stranger' if state == 'stranger' else 'Clear'}  ({face_count})")
        self.stabStableLbl.setText(
            "Stable" if stable else "Settling…")

    def _on_record_start(self, session_dir):
        self._recording_session = session_dir
        self._refresh_stats()
        self.tray.setToolTip(f"{config.APP_NAME} — Recording")

    def _on_record_stop(self, session_dir, duration):
        self._recording_session = None
        self._refresh_stats()
        self.statusLine.setText(
            f"Recording stopped ({duration:.1f}s) — saved to {session_dir}")
        self.tray.setToolTip(f"{config.APP_NAME} — Monitor idle")

    def _on_error(self, msg):
        """Non-blocking error handling (no modal dialog storm)."""
        short = str(msg).split("\n")[0]
        self._set_banner(f"⚠ {short} — retrying.\n"
                         "Check Windows camera privacy settings and that no "
                         "other app is using the camera.")
        # The banner carries the detail; keep the secondary line distinct.
        self.statusLine.setText(
            "Waiting for a camera — monitoring resumes automatically.")
        self.btnFixCam.show()
        self.tray.setToolTip(f"{config.APP_NAME} — Camera unavailable")

    # ---------------------------------------------------------------- stats
    def _refresh_stats(self):
        data = enroll.load_owner()
        if data is None:
            self.face_card_val.setText("0")
            self.face_card_val.setToolTip(
                "No faces enrolled — start Enrollment to add trusted faces.")
        else:
            unique = int(len(np.unique(data["people"])))
            self.face_card_val.setText(str(unique))
            self.face_card_val.setToolTip(
                f"Enrolled faces ({unique}). The monitor ignores them; "
                "strangers trigger recording.")
        try:
            rec_dir = Path(config.RECORD_DIR)
            count = len([p for p in rec_dir.iterdir() if p.is_dir()]) if rec_dir.exists() else 0
            self.record_card_val.setText(str(count))
        except Exception:
            self.record_card_val.setText("0")
        try:
            last_rec = Path(config.RECORD_DIR) / "last_session.txt"
            self.last_card_val.setText(
                last_rec.read_text().strip() if last_rec.exists() else "—")
        except Exception:
            self.last_card_val.setText("—")


def main():
    app = QApplication(sys.argv)
    app.setApplicationName(config.APP_NAME)
    app.setOrganizationName(config.ORGANIZATION)
    window = SentinelFaceApp()
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
