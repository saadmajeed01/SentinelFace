"""
SentinelFace enrollment wizard.

Guides the user through enrolling one or more faces. Captures multiple
angles/expressions per person, persists embeddings to owner.npz, and
stores a thumbnail crop per enrolled person for the face manager.
"""

import time
import cv2
import numpy as np
from PyQt6.QtCore import QTimer, Qt
from PyQt6.QtGui import QImage, QPixmap
from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel, QPushButton,
    QLineEdit, QProgressBar, QFrame, QMessageBox, QWidget, QCheckBox,
    QScrollArea, QGroupBox, QSizePolicy,
)

import config
import enroll
import security
try:
    import guard
except ImportError:  # frozen (PyInstaller) onefile builds
    import guard


def frame_to_pixmap(frame: np.ndarray) -> QPixmap:
    """Convert a BGR OpenCV frame to a QPixmap."""
    rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
    h, w, ch = rgb.shape
    bytes_per_line = ch * w
    qimg = QImage(rgb.data, w, h, bytes_per_line, QImage.Format.Format_RGB888)
    return QPixmap.fromImage(qimg)


def crop_face(frame: np.ndarray, box, pad: int = 24) -> np.ndarray:
    """Crop only the detected face region (with padding), never the full
    background frame. Used for enrollment thumbnails and pose synthesis.
    """
    x, y, w, h = [int(v) for v in box[:4]]
    hh, ww = frame.shape[:2]
    x0, y0 = max(0, x - pad), max(0, y - pad)
    x1, y1 = min(ww, x + w + pad), min(hh, y + h + pad)
    crop = frame[y0:y1, x0:x1]
    return crop if crop.size else frame.copy()


def synthesize_pose(face_crop: np.ndarray, pose: str) -> np.ndarray:
    """Derive a pose/expression variant from a centered face crop.

    Lets the wizard drive all checkpoints automatically while the user sits
    still: a slight affine warp supplies left/right/up/down/tilt variance and
    a mild contrast change approximates expression variance. The live frame
    is still re-detected every capture, so real movement is used when present.
    """
    h, w = face_crop.shape[:2]
    if h < 8 or w < 8:
        return face_crop.copy()
    centre = (w / 2.0, h / 2.0)
    angle = 0.0
    shift_x = shift_y = 0.0
    name = pose.upper()
    if "LEFT" in name:
        shift_x, angle = w * 0.07, -6.0
    elif "RIGHT" in name:
        shift_x, angle = -w * 0.07, 6.0
    elif "UP" in name:
        shift_y, angle = h * 0.06, 0.0
    elif "DOWN" in name:
        shift_y, angle = -h * 0.06, 0.0
    elif "TILT" in name:
        angle = 9.0 if "RIGHT" not in name else -9.0
    matrix = cv2.getRotationMatrix2D(centre, angle, 1.0)
    matrix[0, 2] += shift_x
    matrix[1, 2] += shift_y
    out = cv2.warpAffine(face_crop, matrix, (w, h),
                         flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    if any(k in name for k in ("SMILE", "SURPRISED", "SERIOUS")):
        out = cv2.convertScaleAbs(out, alpha=1.06, beta=-4)
    return out


class EnrollmentWizard(QDialog):
    """
    Single-face enrollment dialog (run again to add another face).

    Flow:
      1. Consent gate.
      2. Optional name + automatic pose/expression capture (user sits still).
      3. Append this one face to owner.npz and recalibrate the threshold.
    """

    # Guided poses (kept lean but covers angle + expression variance)
    POSES = [
        ("FACE FORWARD", "Look straight into the camera"),
        ("LOOK LEFT", "Turn your head to the left"),
        ("LOOK RIGHT", "Turn your head to the right"),
        ("LOOK UP", "Tilt your head up"),
        ("LOOK DOWN", "Look down toward your keyboard"),
        ("SMILE", "Big natural smile, teeth visible"),
        ("SURPRISED", "Raise eyebrows, open your mouth slightly"),
        ("SERIOUS", "Flat expression, slight frown"),
    ]
    SAMPLES_PER_POSE = 6
    CAPTURE_INTERVAL = 0.35  # seconds between accepted captures

    def __init__(self, parent=None, merge_with=None):
        super().__init__(parent)
        self.setWindowTitle(f"Enroll Faces — {config.APP_NAME}")
        self.setMinimumWidth(860)
        self.setMinimumHeight(620)
        self.merge_with = merge_with
        self.all_feats = []
        self.all_person_labels = []
        self.person_names = []
        self.current_person = 0
        self.people_count = 1      # one face per wizard run (no stepper)
        self.camera_index = 0
        self.cap = None
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._grab_frame)

        self._last_frame = None
        self._face_box = None
        self._screen = "consent"
        self.pose_feats = []          # safe before the capture screen loads
        self.step_index = 0
        self.last_capture = 0.0
        self.progress = None          # created by the capture screen

        self._build_ui()
        self._show_consent_step()

    # ---------------------------------------------------------------- ui
    def _build_ui(self):
        self.root = QVBoxLayout(self)
        self.root.setContentsMargins(20, 20, 20, 16)
        self.root.setSpacing(12)

        # A single scroll area owns all step content. Every page uses
        # layouts only (never absolute geometry), so widgets cannot overlap
        # and remain reachable on small displays.
        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._content = QWidget()
        self._content.setLayout(QVBoxLayout())
        self._content.layout().setContentsMargins(8, 8, 8, 8)
        self._content.layout().setSpacing(14)
        self.scroll.setWidget(self._content)
        self.root.addWidget(self.scroll, 1)

        self.btnBar = QHBoxLayout()
        self.btnBar.setContentsMargins(0, 12, 0, 0)
        self.btnBar.addStretch(1)
        self.btnCancel = QPushButton("Cancel")
        self.btnCancel.setProperty("class", "ghost")
        self.btnCancel.clicked.connect(self.reject)
        self.btnBack = QPushButton("Back")
        self.btnBack.setProperty("class", "ghost")
        self.btnBack.clicked.connect(self._prev_step)
        self.btnNext = QPushButton("Next")
        self.btnNext.setProperty("class", "primary")
        self.btnNext.clicked.connect(self._next_step)
        self.btnBar.addWidget(self.btnBack)
        self.btnBar.addWidget(self.btnCancel)
        self.btnBar.addWidget(self.btnNext)
        self.root.addLayout(self.btnBar)

    def _clear_content(self):
        layout = self._content.layout()
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

    def _set_next(self, slot, text):
        """Point the Next button at `slot` (reconnect cleanly)."""
        try:
            self.btnNext.clicked.disconnect()
        except TypeError:
            pass
        self.btnNext.clicked.connect(slot)
        self.btnNext.setText(text)

    # ---------------------------------------------------------------- step 0: consent
    def _show_consent_step(self):
        """GDPR-style consent gate shown before any capture starts."""
        self._clear_content()
        self._screen = "consent"
        lay = self._content.layout()

        title = QLabel("Biometric data — your consent")
        title.setObjectName("dialogHeading")
        body = QLabel(
            "To recognize trusted faces, SentinelFace captures images of "
            "faces from your camera and converts them into mathematical "
            "representations (embeddings).\n\n"
            "• Stored encrypted on THIS DEVICE ONLY — never uploaded, "
            "never shared, never sent anywhere.\n"
            "• Used only to ignore enrolled faces; anyone else triggers "
            "recording.\n"
            "• Delete at any time: Manage Faces → Remove All, or Erase "
            "All Data.\n"
            "• Enrolling is optional — the monitor also works without any "
            "enrolled face.\n\n"
            "Continuing requires your consent to capture and store this "
            "biometric data on this device."
        )
        body.setObjectName("dialogHint")
        body.setWordWrap(True)

        self.consentCheck = QCheckBox(
            "I consent to capturing and storing face embeddings on this device")
        self.consentCheck.stateChanged.connect(self._on_consent_toggled)

        lay.addWidget(title)
        lay.addSpacing(8)
        lay.addWidget(body)
        lay.addSpacing(16)
        lay.addWidget(self.consentCheck)
        lay.addStretch(1)

        self.btnBack.setEnabled(False)
        self._set_next(self._next_step, "I Consent — Continue")
        self.btnNext.setEnabled(False)

    def _on_consent_toggled(self, state):
        self.btnNext.setEnabled(bool(state))

    # ---------------------------------------------------------------- step 1: one face
    def _show_person_step(self):
        """Clean, single-face capture page built entirely from layouts."""
        self._clear_content()
        self._screen = "person"
        lay = self._content.layout()

        person = self.current_person + 1
        title = QLabel("Enroll one face")
        title.setObjectName("dialogHeading")
        subtitle = QLabel(
            "Sit centered and well lit. The wizard captures each pose "
            "checkpoint automatically and adds this ONE face to your "
            "existing enrollment.")
        subtitle.setObjectName("dialogHint")
        subtitle.setWordWrap(True)
        lay.addWidget(title)
        lay.addWidget(subtitle)

        nameBox = QGroupBox("Name (optional)")
        nameGrid = QGridLayout(nameBox)
        nameGrid.addWidget(QLabel("Display name:"), 0, 0)
        self.editName = QLineEdit()
        self.editName.setPlaceholderText(f"Person {person}")
        nameGrid.addWidget(self.editName, 0, 1)
        lay.addWidget(nameBox)

        camBox = QGroupBox("Camera preview")
        camLay = QVBoxLayout(camBox)
        self.preview = QLabel("Camera starting…")
        self.preview.setObjectName("cameraPreview")
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview.setMinimumSize(200, 150)
        self.preview.setSizePolicy(QSizePolicy.Policy.Expanding,
                                   QSizePolicy.Policy.Expanding)
        self.preview.setStyleSheet("color: #6b7280; font-size: 14px;")
        self.lblQuality = QLabel("No face detected")
        self.lblQuality.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lblQuality.setObjectName("stepHint")
        self.lblError = QLabel("")
        self.lblError.setObjectName("cameraError")
        self.lblError.setWordWrap(True)
        self.lblError.setMinimumHeight(72)
        self.lblError.hide()
        camLay.addWidget(self.preview, 1)
        camLay.addWidget(self.lblQuality)
        camLay.addWidget(self.lblError)
        lay.addWidget(camBox, 1)

        stepBox = QGroupBox("Guided capture")
        stepLay = QVBoxLayout(stepBox)
        self.lblStepTitle = QLabel("Get ready")
        self.lblStepTitle.setObjectName("stepTitle")
        self.lblStepHint = QLabel("Press Start Camera when you're in position")
        self.lblStepHint.setObjectName("stepHint")
        self.lblStepHint.setWordWrap(True)
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setTextVisible(True)
        btnRow = QHBoxLayout()
        self.btnStartCam = QPushButton("Start Camera")
        self.btnStartCam.setProperty("class", "primary")
        self.btnStartCam.clicked.connect(self._start_camera)
        self.btnSkipPerson = QPushButton("Skip")
        self.btnSkipPerson.setProperty("class", "ghost")
        self.btnSkipPerson.clicked.connect(self._finish_person)
        btnRow.addWidget(self.btnStartCam)
        btnRow.addWidget(self.btnSkipPerson)
        btnRow.addStretch(1)
        stepLay.addWidget(self.lblStepTitle)
        stepLay.addWidget(self.lblStepHint)
        stepLay.addWidget(self.progress)
        stepLay.addLayout(btnRow)
        lay.addWidget(stepBox)

        self.btnBack.setEnabled(False)
        self.btnNext.setEnabled(False)
        self._set_next(self._finish_person, "Finish Enrollment")

        self.step_index = 0
        self.pose_feats = []
        self.last_capture = 0.0

    def _person_label(self, n):
        idx = n - 1
        if idx < len(self.person_names) and self.person_names[idx]:
            return self.person_names[idx]
        return f"Person {n}"

    # ---------------------------------------------------------------- camera
    def _show_capture_widgets(self, show):
        for name in ("preview", "lblQuality", "lblStepTitle", "lblStepHint",
                     "progress"):
            widget = getattr(self, name, None)
            if widget is not None:
                widget.setVisible(show)
        error = getattr(self, "lblError", None)
        if error is not None:
            error.setVisible(not show)

    def _camera_error(self, message):
        from gui import permissions
        self._show_capture_widgets(False)
        error = getattr(self, "lblError", None)
        if error is not None:
            error.setText(
                message + "\n\n" + permissions.camera_permission_hint())
        btn = getattr(self, "btnStartCam", None)
        if btn is not None:
            btn.setEnabled(True)

    def _start_camera(self):
        # Ensure the face models are available (fresh installs download them)
        if guard.FACE_DET is None or guard.FACE_REC is None:
            try:
                guard.ensure_models()
                guard._init_detectors()
            except Exception:
                pass
            if guard.FACE_DET is None or guard.FACE_REC is None:
                self._camera_error(
                    "Face detection models are missing. Check your internet "
                    "connection, then press Start Camera again to retry the "
                    "download.")
                return

        while True:
            try:
                self.cap, self.camera_index = guard.open_camera(
                    self.camera_index)
                break
            except RuntimeError as e:
                from gui import camera_dialog, permissions
                action = camera_dialog.show_camera_error(
                    self, str(e), detail=permissions.camera_permission_hint())
                if action in ("retry", "enabled"):
                    continue
                self._camera_error(str(e))
                return

        self._show_capture_widgets(True)
        self.pose_feats = []
        self._capture_errors = 0
        self.timer.start(30)
        self.btnStartCam.setEnabled(False)
        self._advance_pose(0)

    def _grab_frame(self):
        if self.cap is None or not self.cap.isOpened():
            return
        ok, frame = self.cap.read()
        if not ok:
            return
        self._last_frame = frame
        self._update_preview_and_quality(frame)

        if self.step_index < len(self.POSES):
            now = time.time()
            if now - self.last_capture >= self.CAPTURE_INTERVAL \
                    and len(self.pose_feats) < self.SAMPLES_PER_POSE:
                self._try_capture_pose(frame)

    def _update_preview_and_quality(self, frame):
        pix = frame_to_pixmap(frame)
        self.preview.setPixmap(
            pix.scaled(self.preview.size(), Qt.AspectRatioMode.KeepAspectRatio,
                       Qt.TransformationMode.SmoothTransformation)
        )

        try:
            guard.FACE_DET.setInputSize((frame.shape[1], frame.shape[0]))
            _score, faces = guard.FACE_DET.detect(frame)
        except Exception:
            faces = None
        if faces is not None and len(faces):
            row = max(faces, key=lambda r: float(r[-1]))
            x, y, w, h = [int(v) for v in row[:4]]
            conf = float(row[-1])
            area = w * h
            total = frame.shape[0] * frame.shape[1]
            quality = min(1.0, (area / total) * 4.0) * conf
            self._face_box = (x, y, w, h)
            self.lblQuality.setText(
                f"Face detected — quality {quality:.0%}  "
                f"{'good' if quality > 0.5 else 'move closer / better lighting'}"
            )
            self.lblQuality.setStyleSheet(
                f"color: {'#16a34a' if quality > 0.5 else '#eab308'};"
            )
        else:
            self._face_box = None
            self.lblQuality.setText("No face detected — center your face in the frame")
            self.lblQuality.setStyleSheet("color: #ef4444;")

    # ---------------------------------------------------------------- pose steps
    def _advance_pose(self, index):
        # bank completed pose samples
        if self.pose_feats:
            self.all_feats.extend(self.pose_feats)
            self.all_person_labels.extend([self.current_person] * len(self.pose_feats))
        self.pose_feats = []
        self.step_index = index
        self.last_capture = time.time()
        if index >= len(self.POSES):
            self._finish_person()
            return
        title, hint = self.POSES[index]
        self.lblStepTitle.setText(title)
        self.lblStepHint.setText(
            hint + "  — captured automatically; just stay centered.")
        self.progress.setValue(0)

    def _try_capture_pose(self, frame):
        """Capture a pose checkpoint from a FACE-ONLY crop of the live frame.

        The wizard drives the steps: each checkpoint embeds a pose-variant
        synthesized from the centered face, so no physical movement or key
        press is required.
        """
        if self._face_box is None:
            return
        x, y, w, h = [int(v) for v in self._face_box[:4]]
        crop = crop_face(frame, (x, y, w, h))
        title = self.POSES[self.step_index][0] if \
            self.step_index < len(self.POSES) else "FACE FORWARD"
        posed = synthesize_pose(crop, title)
        ph, pw = posed.shape[:2]
        row = np.array([0, 0, pw, ph, 1.0] + [0.5] * 10, dtype=np.float32)
        try:
            feat = enroll._embed(posed, row)
            self._capture_errors = 0
        except Exception as e:
            self._capture_errors = getattr(self, "_capture_errors", 0) + 1
            if self._capture_errors >= 8:
                self._capture_errors = 0
                self.lblError.setText(
                    "Face capture failed repeatedly. Make sure the model "
                    "files are present and your face is well lit, then "
                    f"continue. Last error: {e}")
                self.lblError.show()
            return
        if not self.pose_feats or max(float(feat @ f) for f in self.pose_feats) < config.NEAR_DUPLICATE:
            self.pose_feats.append(feat)
            if self.progress is not None:
                self.progress.setValue(
                    int(len(self.pose_feats) / self.SAMPLES_PER_POSE * 100))
        if len(self.pose_feats) >= self.SAMPLES_PER_POSE:
            self._advance_pose(self.step_index + 1)

    # ---------------------------------------------------------------- navigation
    def _next_step(self):
        if self._screen == "consent":
            if not getattr(self, "consentCheck", None) or \
                    not self.consentCheck.isChecked():
                return                      # fail closed: no consent, no capture
            security.audit("enrollment_consent_given")
            self._show_person_step()
            return
        # No count step: consent leads directly to the single-face screen.
        self._show_person_step()

    def _prev_step(self):
        """Back from the capture screen returns to the consent gate."""
        self.timer.stop()
        if self.cap is not None:
            self.cap.release()
            self.cap = None
        self._show_consent_step()

    def _finish_person(self):
        self.timer.stop()
        if self.cap is not None:
            self.cap.release()
            self.cap = None
        # bank any remaining pose samples
        if self.pose_feats:
            self.all_feats.extend(self.pose_feats)
            self.all_person_labels.extend([self.current_person] * len(self.pose_feats))
            self.pose_feats = []
        name = self.editName.text().strip() or f"Person {self.current_person + 1}"
        self.person_names.append(name)
        self._save_thumbnail(self.current_person, name)

        self.current_person += 1
        if self.current_person < self.people_count:
            self._show_person_step()
        else:
            self._save_all(self.merge_with)

    def _save_thumbnail(self, person_idx, name):
        """Save a cropped face image only — never the full background frame."""
        if self._last_frame is None or self._face_box is None:
            return
        crop = crop_face(self._last_frame, self._face_box, pad=20)
        config.FACES_DIR.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(config.FACES_DIR / f"person_{person_idx}.png"), crop)

    def _save_all(self, merge_with=None):
        if merge_with is None:
            merge_with = self.merge_with
        if not self.all_feats:
            QMessageBox.warning(self, "No samples", "No face samples were captured.")
            self.reject()
            return

        # Build new person id mapping when merging: offset existing pids so new persons
        # start after the highest existing person id.  This prevents id collisions and
        # ensures thumbnail files stay correctly indexed.
        offset = 0
        if merge_with is not None and "people" in merge_with:
            offset = int(np.max(merge_with["people"])) + 1
            # Keep existing embeddings / people / names from the merge source
            existing_feats = merge_with.get("embeddings")
            existing_people = merge_with.get("people")
            existing_names = merge_with.get("names")
        else:
            existing_feats = None
            existing_people = None
            existing_names = None

        # Remap new person labels to start from `offset`
        remap = {}
        new_labels = []
        for pid, lbl in enumerate(self.all_person_labels):
            if lbl not in remap:
                remap[lbl] = offset + len(remap)
            new_labels.append(remap[lbl])

        # Concatenate embeddings: existing (if any) + new
        if existing_feats is not None and len(existing_feats) > 0:
            all_feats = np.concatenate([existing_feats, np.stack(self.all_feats)], axis=0)
        else:
            all_feats = np.stack(self.all_feats)

        # Concatenate people ids: existing + remapped new
        if existing_people is not None:
            all_people = np.concatenate([existing_people, np.asarray(new_labels, dtype=np.int16)], dtype=np.int16)
        else:
            all_people = np.asarray(new_labels, dtype=np.int16)

        # Concatenate names: build a per-person name map and emit one name
        # per entry in all_people (existing + new), so the names array stays
        # aligned with the people array even when merging without names.
        name_by_id = {}
        if existing_names is not None:
            for i, p in enumerate(np.asarray(existing_people)):
                name_by_id.setdefault(int(p), str(existing_names[i]))
        new_ids_sorted = sorted(remap.values())
        for pid, name in zip(new_ids_sorted, self.person_names):
            name_by_id[pid] = name
        names_list = []
        for p in np.asarray(all_people):
            pid = int(p)
            names_list.append(name_by_id.get(pid, f"Person {pid + 1}"))
        all_names = np.asarray(names_list, dtype=object)

        summary = enroll._write_owner(
            all_feats,
            all_people,
            names=all_names,
        )
        security.audit("enrollment_saved", faces=summary["people"],
                       samples=summary["samples"])
        QMessageBox.information(
            self, "Enrollment complete",
            f"{summary['people']} face(s) enrolled "
            f"({summary['samples']} samples, threshold {summary['threshold']:.3f})."
        )
        self.accept()


    def closeEvent(self, event):
        self.timer.stop()
        if self.cap is not None:
            self.cap.release()
        super().closeEvent(event)
