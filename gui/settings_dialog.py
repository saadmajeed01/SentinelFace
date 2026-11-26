"""
SentinelFace settings dialog.

Detection sensitivity, audio/visual alerts, and auto-start configuration.
"""

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QSlider, QCheckBox, QGroupBox, QFormLayout, QSpinBox, QComboBox, QScrollArea, QWidget, QFrame,
)

import config


class SettingsDialog(QDialog):
    def __init__(self, parent=None, sensitivity=0.34, audio_alerts=True,
                 visual_alerts=True, stale_seconds=10.0,
                 auto_start=False, theme="dark", camera_index=0,
                 retention_max_mib=None, retention_max_days=None,
                 liveness_enabled=None):
        super().__init__(parent)
        self.setWindowTitle(f"Settings — {config.APP_NAME}")
        self.setMinimumWidth(440)
        self.resize(560, 700)
        self._sensitivity = sensitivity
        self._audio_alerts = audio_alerts
        self._visual_alerts = visual_alerts
        self._stale_seconds = stale_seconds
        self._auto_start = auto_start
        self._theme = theme
        self._camera_index = camera_index
        self._retention_max_mib = (config.RETENTION_MAX_MIB
                                   if retention_max_mib is None else retention_max_mib)
        self._retention_max_days = (config.RETENTION_MAX_DAYS
                                    if retention_max_days is None else retention_max_days)
        self._liveness_enabled = (config.LIVENESS_ENABLED
                                  if liveness_enabled is None else liveness_enabled)
        self._build_ui()

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 20, 20, 20)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        content = QWidget()
        lay = QVBoxLayout(content)
        lay.setContentsMargins(0, 0, 10, 0)
        scroll.setWidget(content)
        root.addWidget(scroll)
        lay.setSpacing(16)

        # Detection sensitivity
        sensBox = QGroupBox("Detection Sensitivity")
        sensBox.setTitle("Detection Sensitivity")
        sensLay = QVBoxLayout(sensBox)
        self.sensSlider = QSlider(Qt.Orientation.Horizontal)
        self.sensSlider.setRange(0, 100)
        # map sensitivity threshold (0.25-0.45) to slider (high sensitivity = low threshold)
        self.sensSlider.setValue(int((0.45 - self._sensitivity) / 0.20 * 100))
        self.lblSens = QLabel("Medium (balanced)")
        self.sensSlider.valueChanged.connect(self._on_sens)
        sensLay.addWidget(self.lblSens)
        sensLay.addWidget(self.sensSlider)
        self._on_sens(self.sensSlider.value())
        helpText = QLabel("Higher thresholds require a closer identity match. Lower thresholds accept more faces as trusted.")
        helpText.setWordWrap(True)
        sensLay.addWidget(helpText)
        lay.addWidget(sensBox)

        # Alerts
        alertBox = QGroupBox("Alerts")
        alertLay = QVBoxLayout(alertBox)
        self.chkAudio = QCheckBox("Play audio alert (beep) when recording starts")
        self.chkAudio.setChecked(self._audio_alerts)
        self.chkVisual = QCheckBox("Show desktop alert and recording timestamp")
        self.chkVisual.setChecked(self._visual_alerts)
        alertLay.addWidget(self.chkAudio)
        alertLay.addWidget(self.chkVisual)
        lay.addWidget(alertBox)

        # Timing
        timeBox = QGroupBox("Timing")
        timeLay = QFormLayout(timeBox)
        self.spnStale = QSpinBox()
        self.spnStale.setRange(3, 120)
        self.spnStale.setSuffix(" s")
        self.spnStale.setValue(int(self._stale_seconds))
        self.spnStale.setToolTip("Stop recording this long after the last unrecognized face disappears")
        self.spnCamera = QSpinBox()
        self.spnCamera.setRange(0, 16)
        self.spnCamera.setValue(self._camera_index)
        timeLay.addRow("Camera index (restart monitor to apply)", self.spnCamera)
        timeLay.addRow("Auto-stop after stranger leaves", self.spnStale)
        lay.addWidget(timeBox)

        # Auto-start
        startBox = QGroupBox("Startup")
        startLay = QVBoxLayout(startBox)
        self.chkAutoStart = QCheckBox("Start monitoring automatically at login")
        self.chkAutoStart.setChecked(self._auto_start)
        startLay.addWidget(self.chkAutoStart)
        lay.addWidget(startBox)

        # Media retention (0 disables the corresponding limit)
        keepBox = QGroupBox("Recording storage")
        keepLay = QFormLayout(keepBox)
        self.spnRetentionMib = QSpinBox()
        self.spnRetentionMib.setRange(0, 100000)
        self.spnRetentionMib.setSuffix(" MiB")
        self.spnRetentionMib.setValue(int(self._retention_max_mib))
        self.spnRetentionDays = QSpinBox()
        self.spnRetentionDays.setRange(0, 3650)
        self.spnRetentionDays.setSuffix(" days")
        self.spnRetentionDays.setValue(int(self._retention_max_days))
        keepLay.addRow("Maximum media kept", self.spnRetentionMib)
        keepLay.addRow("Delete media older than", self.spnRetentionDays)
        keepHint = QLabel(
            "Oldest recordings and snapshots are removed first. Set 0 to "
            "disable a limit. You are responsible for your retention policy "
            "and any recording consents required where you live.")
        keepHint.setObjectName("dialogHint")
        keepHint.setWordWrap(True)
        keepLay.addRow(keepHint)
        lay.addWidget(keepBox)

        # Advisory liveness signal (not security)
        liveBox = QGroupBox("Liveness check (experimental)")
        liveLay = QVBoxLayout(liveBox)
        self.chkLiveness = QCheckBox("Use a lightweight liveness signal before alerting")
        self.chkLiveness.setChecked(bool(self._liveness_enabled))
        liveLay.addWidget(self.chkLiveness)
        liveHint = QLabel(
            "Checks blink, image texture and motion as advisory signals. It "
            "is NOT anti-spoof or authentication protection: photos, masks "
            "and replayed video can still defeat it. Do not rely on it as a "
            "security control.")
        liveHint.setObjectName("dialogHint")
        liveHint.setWordWrap(True)
        liveLay.addWidget(liveHint)
        lay.addWidget(liveBox)

        # Theme
        themeBox = QGroupBox("Appearance")
        themeLay = QVBoxLayout(themeBox)
        self.cmbTheme = QComboBox()
        from gui import theme as theme_mod
        for value, label in theme_mod.CHOICES:
            self.cmbTheme.addItem(label, value)
        idx = self.cmbTheme.findData(str(self._theme or "system").lower())
        self.cmbTheme.setCurrentIndex(idx if idx >= 0 else 0)
        themeLay.addWidget(self.cmbTheme)
        hint = QLabel(
            "System Default follows your Windows Light/Dark setting "
            "automatically. Manual choices are remembered.")
        hint.setObjectName("dialogHint")
        hint.setWordWrap(True)
        themeLay.addWidget(hint)
        lay.addWidget(themeBox)

        lay.addStretch(1)

        btnRow = QHBoxLayout()
        btnRow.addStretch(1)
        btnCancel = QPushButton("Cancel")
        btnCancel.setProperty("class", "ghost")
        btnCancel.clicked.connect(self.reject)
        btnOk = QPushButton("Save")
        btnOk.setProperty("class", "primary")
        btnOk.clicked.connect(self.accept)
        btnRow.addWidget(btnCancel)
        btnRow.addWidget(btnOk)
        root.addLayout(btnRow)

    def _on_sens(self, value):
        # slider 0..100 -> threshold 0.45 down to 0.25
        thr = 0.45 - (value / 100.0) * 0.20
        self._sensitivity = round(thr, 3)
        if self._sensitivity >= 0.42:
            self.lblSens.setText("Low (strict)")
        elif self._sensitivity >= 0.30:
            self.lblSens.setText("Medium (balanced)")
        else:
            self.lblSens.setText("High (sensitive)")

    def values(self):
        return {
            "camera_index": self.spnCamera.value(),
            "sensitivity": self._sensitivity,
            "audio_alerts": self.chkAudio.isChecked(),
            "visual_alerts": self.chkVisual.isChecked(),
            "stale_seconds": float(self.spnStale.value()),
            "auto_start": self.chkAutoStart.isChecked(),
            "theme": self.cmbTheme.currentData() or "dark",
            "retention_max_mib": self.spnRetentionMib.value(),
            "retention_max_days": self.spnRetentionDays.value(),
            "liveness_enabled": self.chkLiveness.isChecked(),
        }
