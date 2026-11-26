"""Focused, consent-based enrollment using genuine YuNet landmarks only."""
import time
import logging

import cv2
import numpy as np
from PyQt6.QtCore import QThread, QTimer, Qt
from PyQt6.QtGui import QImage, QPixmap
from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QLineEdit,
    QProgressBar, QFrame, QMessageBox, QWidget, QCheckBox, QScrollArea,
)

import config
import enroll
import guard
import security
from gui.settings_store import load_settings


def frame_to_pixmap(frame):
    rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
    h, w, channels = rgb.shape
    return QPixmap.fromImage(QImage(rgb.data, w, h, channels * w,
                                    QImage.Format.Format_RGB888).copy())


def crop_face(frame, box, pad=24):
    x, y, w, h = map(int, box[:4])
    height, width = frame.shape[:2]
    return frame[max(0, y-pad):min(height, y+h+pad),
                 max(0, x-pad):min(width, x+w+pad)].copy()


class CameraSetup(QThread):
    def __init__(self, index, parent):
        super().__init__(parent)
        self.index = index
        self.cap = None
        self.error = None

    def run(self):
        try:
            guard.initialize_models()
            self.cap, _ = guard.open_camera(self.index)
        except Exception as exc:
            self.error = str(exc)


class EnrollmentWizard(QDialog):
    """One real face, one preview, one explicit save. No simulated poses."""
    POSES = [('Face forward', 'Look into the camera in even lighting.'),
             ('Turn slightly left', 'Move slowly; keep both eyes visible.'),
             ('Turn slightly right', 'Move slowly; keep both eyes visible.')]
    SAMPLES_PER_POSE = 8
    CAPTURE_INTERVAL = 0.4

    def __init__(self, parent=None, merge_with=None, camera_index=None):
        super().__init__(parent)
        self.setWindowTitle(f'Add Face — {config.APP_NAME}')
        self.resize(660, 720)
        self.setMinimumSize(440, 520)
        self.merge_with = merge_with
        self.camera_index = load_settings()["camera_index"] if camera_index is None else camera_index
        self.all_feats, self.all_person_labels, self.person_names = [], [], []
        self.people_count, self.current_person = 1, 0
        self.cap, self._worker = None, None
        self._closing = False
        self._last_frame, self._face_box, self._face_row = None, None, None
        self._thumbnail = None
        self._screen = 'consent'
        self.last_capture = 0.0
        self.step_index = 0
        self._bad_reads = 0
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._grab_frame)
        self.root = QVBoxLayout(self)
        self.root.setContentsMargins(24, 24, 24, 20)
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._content = QWidget()
        self._content.setLayout(QVBoxLayout())
        self._content.layout().setSpacing(12)
        self.scroll.setWidget(self._content)
        self.root.addWidget(self.scroll)
        buttons = QHBoxLayout()
        self.btnCancel = QPushButton('Cancel', clicked=self.reject)
        self.btnNext = QPushButton('Continue', clicked=self._next_step)
        self.btnNext.setProperty('class', 'primary')
        buttons.addWidget(self.btnCancel)
        buttons.addStretch()
        buttons.addWidget(self.btnNext)
        self.root.addLayout(buttons)
        self._show_consent_step()

    def _clear_content(self):
        layout = self._content.layout()
        while layout.count():
            widget = layout.takeAt(0).widget()
            if widget:
                widget.hide()
                widget.deleteLater()

    def _show_consent_step(self):
        self._clear_content()
        lay = self._content.layout()
        lay.addWidget(QLabel('Add a trusted face', objectName='dialogHeading'))
        body = QLabel('Your face embeddings are encrypted for your Windows account and '
                      'stored on this device. A face thumbnail is stored locally with '
                      'restricted access. Nothing is uploaded.\n\n'
                      'Registered faces are ignored by unknown-face alerts. Remove your '
                      'enrollment at any time in Manage Faces. Only enroll people who consent.')
        body.setWordWrap(True)
        lay.addWidget(body)
        self.consentCheck = QCheckBox('I consent to local biometric capture and storage.')
        self.consentCheck.toggled.connect(self.btnNext.setEnabled)
        lay.addWidget(self.consentCheck)
        lay.addStretch()
        self.btnNext.setEnabled(False)

    def _next_step(self):
        if self._screen == 'consent' and self.consentCheck.isChecked():
            security.audit('enrollment_consent_given')
            self._show_person_step()
        elif self._screen == 'person' and len(self.all_feats) >= config.MIN_PERSON_SAMPLES:
            self._save_all()

    def _show_person_step(self):
        self._clear_content()
        self._screen = 'person'
        lay = self._content.layout()
        lay.addWidget(QLabel('Capture your face', objectName='dialogHeading'))
        hint = QLabel('One person only. Remove sunglasses, use even lighting, and follow '
                      'the prompts. Only real camera samples are saved.')
        hint.setWordWrap(True)
        lay.addWidget(hint)
        self.editName = QLineEdit()
        self.editName.setPlaceholderText('Display name (optional)')
        self.editName.setMaxLength(80)
        self.editName.setText(getattr(self, '_initial_name', None) or '')
        self.editName.setAccessibleName('Face display name')
        lay.addWidget(self.editName)
        self.preview = QLabel('Your camera preview will appear here.')
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview.setMinimumHeight(210)
        self.preview.setObjectName('cameraPreview')
        lay.addWidget(self.preview, 1)
        self.lblQuality = QLabel('Camera is off.')
        self.lblStepTitle = QLabel('Ready to capture', objectName='cardTitle')
        self.lblStepHint = QLabel('Keep your face centered, then start the camera.')
        self.lblStepHint.setWordWrap(True)
        self.progress = QProgressBar()
        self.progress.setRange(0, len(self.POSES) * self.SAMPLES_PER_POSE)
        self.lblError = QLabel('')
        self.lblError.setWordWrap(True)
        self.lblError.setObjectName('errorLabel')
        self.btnStartCam = QPushButton('Start camera', clicked=self._start_camera)
        for widget in (self.lblQuality, self.lblStepTitle, self.lblStepHint,
                       self.progress, self.lblError, self.btnStartCam):
            lay.addWidget(widget)
        self.btnNext.setText('Save face')
        self.btnNext.setEnabled(False)

    def _start_camera(self):
        if self._worker and self._worker.isRunning():
            return
        self.btnStartCam.setEnabled(False)
        self.lblQuality.setText('Preparing verified models and camera…')
        self.lblError.clear()
        self._worker = CameraSetup(self.camera_index, self)
        self._worker.finished.connect(self._camera_ready)
        self._worker.start()

    def _camera_ready(self):
        if self._closing:
            if self._worker.cap:
                self._worker.cap.release()
            super().done(QDialog.DialogCode.Rejected)
            return
        if self._worker.error:
            self.lblError.setText(self._worker.error)
            self.lblQuality.setText('Camera unavailable. Check permissions and retry.')
            self.btnStartCam.setEnabled(True)
            return
        self.cap = self._worker.cap
        self.timer.start(125)

    def _grab_frame(self):
        if self.cap is None:
            return
        ok, frame = self.cap.read()
        if not ok:
            self._bad_reads += 1
            if self._bad_reads >= 10:
                self._release_camera()
                self.lblError.setText('Camera stopped delivering frames. Reconnect and retry.')
                self.btnStartCam.setEnabled(True)
            return
        self._bad_reads = 0
        self._last_frame = frame
        try:
            self._update_preview_and_quality(frame)
            if self._face_row is not None and time.monotonic() - self.last_capture >= self.CAPTURE_INTERVAL:
                self._try_capture_pose(frame)
        except Exception:
            logging.exception('enrollment capture failed')
            self.lblError.setText('Face processing failed. Check models, lighting, and try again.')
            self._release_camera()
            self.btnStartCam.setEnabled(True)

    def _update_preview_and_quality(self, frame):
        self._face_row, self._face_box = None, None
        with guard.MODEL_LOCK:
            guard.FACE_DET.setInputSize((frame.shape[1], frame.shape[0]))
            _, faces = guard.FACE_DET.detect(frame)
        if faces is None or len(faces) != 1:
            self.lblQuality.setText('No face detected.' if faces is None else 'Keep exactly one face in view.')
            shown = frame
        else:
            row = faces[0]
            crop = crop_face(frame, row)
            shown = crop if crop.size else frame
            gray = cv2.cvtColor(shown, cv2.COLOR_BGR2GRAY)
            brightness = float(gray.mean())
            sharpness = float(cv2.Laplacian(gray, cv2.CV_64F).var())
            valid = row[-1] >= 0.9 and min(row[2:4]) >= 80 and 40 <= brightness <= 220 and sharpness >= 45
            if valid:
                self._face_row, self._face_box = row.copy(), tuple(row[:4])
                self.lblQuality.setText('Good quality • one face in view')
            else:
                self.lblQuality.setText('Move closer, improve lighting, and hold still.')
        self.preview.setPixmap(frame_to_pixmap(shown).scaled(
            self.preview.size(), Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation))

    def _try_capture_pose(self, frame):
        if self._face_row is None:
            return
        with guard.MODEL_LOCK:
            feat = enroll._embed(frame, self._face_row)
        # SFace should cluster these samples; do not reject valid stationary
        # samples solely because they resemble their own face closely.
        if self.all_feats and float(feat @ self.all_feats[0]) < 0.25:
            self.lblError.setText('Face changed substantially. Use Cancel and capture one person again.')
            return
        self.lblError.clear()
        self.last_capture = time.monotonic()
        self.all_feats.append(feat)
        self.all_person_labels.append(0)
        self._thumbnail = crop_face(frame, self._face_row)
        count = len(self.all_feats)
        self.progress.setValue(count)
        self.step_index = min(count // self.SAMPLES_PER_POSE, len(self.POSES)-1)
        title, hint = self.POSES[self.step_index]
        self.lblStepTitle.setText(title)
        self.lblStepHint.setText(hint)
        if count >= self.progress.maximum():
            self._release_camera()
            self.lblQuality.setText('Capture complete • camera released')
            self.lblStepTitle.setText('Ready to save')
            self.lblStepHint.setText('Check the face and name, then save.')
            self.btnStartCam.hide()
            self.btnNext.setEnabled(True)

    def _save_all(self, merge_with=None):
        if not self.all_feats:
            return
        try:
            # Load latest persistence, not a stale dialog snapshot.
            existing = enroll.load_owner()
            if guard.OWNER_PATH.exists() and existing is None:
                raise ValueError('Existing enrollment cannot be read. Restore it or explicitly remove it before adding faces.')
            name = (self.editName.text().strip() if hasattr(self, 'editName') else '') or 'Trusted person'
            if self.person_names:
                name = self.person_names[0]
            pid = int(np.max(existing["people"])) + 1 if existing is not None and len(existing["people"]) else 0
            summary = enroll.add_face(np.stack(self.all_feats), name, existing=existing)
            if self._thumbnail is not None and self._thumbnail.size:
                path = config.FACES_DIR / f'person_{pid}.png'
                try:
                    if not cv2.imwrite(str(path), self._thumbnail):
                        raise OSError("thumbnail write failed")
                    security.harden(path)
                except Exception:
                    logging.warning("Face saved without optional thumbnail", exc_info=True)
            security.audit('enrollment_saved', faces=summary['people'], samples=summary['samples'])
        except Exception as exc:
            logging.exception('enrollment save failed')
            QMessageBox.warning(self, 'Could not save face', str(exc))
            return
        self.accept()

    def _release_camera(self):
        self.timer.stop()
        if self.cap is not None:
            self.cap.release()
            self.cap = None

    def done(self, result):
        self._release_camera()
        if self._worker and self._worker.isRunning():
            self._closing = True
            self.btnCancel.setEnabled(False)
            self.btnNext.setEnabled(False)
            self.lblQuality.setText('Finishing camera setup safely…')
            return
        super().done(result)

    def closeEvent(self, event):
        self.reject()
        event.accept() if not self._closing else event.ignore()
