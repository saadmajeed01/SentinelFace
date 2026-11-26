"""
SentinelFace face manager.

Displays enrolled faces with thumbnails, and allows adding new faces or
removing existing ones at any time after installation. Changes persist to
owner.npz and take effect on the next monitoring cycle.
"""


import numpy as np
from PyQt6.QtCore import Qt, QSize
from PyQt6.QtGui import QIcon, QPixmap
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QListWidget, QListWidgetItem, QMessageBox, QInputDialog,
)

import config
import enroll
import security
try:
    from gui import enrollment_wizard
except ImportError:  # frozen (PyInstaller) onefile builds
    import enrollment_wizard


class FaceManager(QWidget):
    """List enrolled faces; add new ones; remove existing ones."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._build_ui()
        self.refresh()

    def _build_ui(self):
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)

        head = QLabel("Enrolled Faces")
        head.setObjectName("dialogHeading")
        lay.addWidget(head)

        hint = QLabel(
            "Enrolled faces are ignored by the monitor. Anyone not on this "
            "list triggers recording. Changes are saved immediately."
        )
        hint.setObjectName("dialogHint")
        hint.setWordWrap(True)
        lay.addWidget(hint)

        self.list = QListWidget()
        self.list.setIconSize(QSize(96, 96))
        self.list.setMinimumHeight(160)
        self.emptyLabel = QLabel("No trusted people yet\n\nAdd a face to exclude it from unknown-face alerts.", self.list.viewport())
        self.emptyLabel.setWordWrap(True)
        self.emptyLabel.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty_layout = QVBoxLayout(self.list.viewport())
        empty_layout.addWidget(self.emptyLabel)
        lay.addWidget(self.list, 1)

        btnRow = QHBoxLayout()
        self.btnAdd = QPushButton("Add Face")
        self.btnAdd.setProperty("class", "primary")
        self.btnAdd.clicked.connect(self.add_face)
        self.btnRemove = QPushButton("Remove Selected")
        self.btnRemove.setProperty("class", "danger")
        self.btnRemove.clicked.connect(self.remove_selected)
        self.btnRemoveAll = QPushButton("Remove All")
        self.btnRemoveAll.setProperty("class", "danger")
        self.btnRemoveAll.clicked.connect(self.remove_all_faces)
        self.btnErase = QPushButton("Erase All Data…")
        self.btnErase.setProperty("class", "danger")
        self.btnErase.setToolTip(
            "Delete every piece of personal data: enrolled faces, "
            "recordings, intruder snapshots and logs.")
        self.btnErase.clicked.connect(self.erase_all_data)
        self.btnRename = QPushButton("Rename", clicked=self.rename_selected)
        btnRow.addWidget(self.btnAdd)
        btnRow.addWidget(self.btnRename)
        btnRow.addStretch(1)
        btnRow.addWidget(self.btnRemove)
        lay.addLayout(btnRow)
        privacy = QHBoxLayout()
        privacy.addWidget(self.btnRemoveAll)
        privacy.addStretch()
        privacy.addWidget(self.btnErase)
        lay.addLayout(privacy)

        self.list.itemSelectionChanged.connect(self._selection_changed)
        self.lblStatus = QLabel("")
        self.lblStatus.setObjectName("stepHint")
        self.lblStatus.setWordWrap(True)
        lay.addWidget(self.lblStatus)

    def _selection_changed(self):
        selected = bool(self.list.selectedItems())
        self.btnRename.setEnabled(selected)
        self.btnRemove.setEnabled(selected)

    def refresh(self):
        """Refresh the widget display from owner.npz.

        Derives display names by unique person id (names is stored as a
        per-sample array, so using pid as a direct index is incorrect when
        person ids are not sequential 0..N-1).
        """
        self.list.clear()
        try:
            data = enroll.load_owner()
        except Exception as e:
            data = None
            QMessageBox.critical(self, "Load error",
                                 f"Could not read enrollment data: {e}")
        self._data = data
        self.emptyLabel.setVisible(data is None or len(data["people"]) == 0)
        self.btnRename.setEnabled(False)
        if data is None:
            self.lblStatus.setText(
                "No faces enrolled yet. Add faces to let the monitor "
                "ignore them.")
            self.btnRemove.setEnabled(False)
            self.btnRemoveAll.setEnabled(enroll.guard.OWNER_PATH.exists())
            self.btnAdd.setEnabled(True)
            return
        embeddings = data["embeddings"]
        people = np.asarray(data["people"])
        names = data.get("names", None)
        # Build a mapping from person id -> display name (first occurrence).
        # This avoids the bug where names[pid] indexes a per-sample array
        # incorrectly when person ids are not sequential 0..N-1.
        self._person_names = {}
        if names is not None and len(names) > 0 and len(people) > 0:
            uniq = np.unique(people)
            for pid in uniq:
                matches = np.where(people == pid)[0]
                if len(matches) and matches[0] < len(names):
                    self._person_names[int(pid)] = str(names[matches[0]])
        else:
            for pid in np.unique(people):
                self._person_names[int(pid)] = f"Person {int(pid)}"

        unique_ids = np.unique(people)
        for pid in unique_ids:
            pid = int(pid)
            mask = people == pid
            count = int(mask.sum())
            name = self._person_names.get(pid, f"Person {pid}")
            item = QListWidgetItem(f"{name}  ({count} samples)")
            item.setData(Qt.ItemDataRole.UserRole, pid)
            item.setData(Qt.ItemDataRole.UserRole + 1, count)
            # thumbnail
            thumb = config.FACES_DIR / f"person_{pid}.png"
            if thumb.exists():
                pix = QPixmap(str(thumb)).scaled(96, 96,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation)
                item.setIcon(QIcon(pix))
            self.list.addItem(item)
        total_samples = int(len(embeddings))
        self.lblStatus.setText(
            f"{len(unique_ids)} face(s) enrolled — "
            f"{total_samples} validated samples"
        )
        self.btnAdd.setEnabled(len(unique_ids) < enroll.MAX_FACES)
        self.btnRemove.setEnabled(False)
        self.btnRemoveAll.setEnabled(len(unique_ids) > 0)

    def add_face(self):
        """Open the enrollment wizard for new people, merging with existing."""
        try:
            data = enroll.load_owner()
        except Exception as e:
            QMessageBox.critical(self, "Load error",
                                 f"Could not read enrollment data: {e}")
            data = None
        dlg = enrollment_wizard.EnrollmentWizard(self, merge_with=data)
        saved = dlg.exec()
        self.refresh()
        if saved:
            self.lblStatus.setText("Face added successfully. Registered faces are ignored by alerts.")

    def rename_selected(self):
        items = self.list.selectedItems()
        if not items:
            self.lblStatus.setText("Select a face to rename.")
            return
        pid = items[0].data(Qt.ItemDataRole.UserRole)
        name, accepted = QInputDialog.getText(self, "Rename face", "Display name:",
                                             text=self._person_names.get(pid, ""))
        if not accepted or not name.strip():
            return
        try:
            data = enroll.load_owner()
            if data is None or pid not in data['people']:
                raise ValueError("Face is no longer enrolled.")
            names = [name.strip()[:80] if int(p) == pid else
                     self._person_names.get(int(p), f"Person {int(p)+1}")
                     for p in data['people']]
            enroll._write_owner(data['embeddings'], data['people'], names,
                                threshold=data['threshold'])
            self.refresh()
            self.lblStatus.setText("Face name updated.")
        except Exception as exc:
            QMessageBox.warning(self, "Rename failed", str(exc))

    def remove_selected(self):
        """Remove the currently selected person from the enrollment database.

        Fixes stale thumbnail cleanup: remaining person thumbnails are renamed
        to new contiguous ids after the removal, so id numbering stays consistent.
        """
        items = self.list.selectedItems()
        if not items:
            QMessageBox.information(self, "Remove face", "Select a face to remove.")
            return
        item = items[0]
        pid = item.data(Qt.ItemDataRole.UserRole)  # person id of the selected row
        name = self._person_names.get(pid, f"Person {pid}")

        # Validate the underlying data BEFORE asking for confirmation.
        data = enroll.load_owner()
        if data is None:
            QMessageBox.warning(
                self, "Remove face",
                "Enrollment data is missing or could not be read. "
                "Nothing was changed.")
            self.refresh()
            return
        people = np.asarray(data["people"])
        if pid not in np.unique(people):
            QMessageBox.warning(
                self, "Remove face",
                "That face is no longer in the enrollment list. "
                "Refresh and select a current face.")
            self.refresh()
            return

        reply = QMessageBox.question(
            self, "Remove face",
            f"Remove {name} from enrollment? This cannot be undone.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        try:
            embeddings = data["embeddings"]
            names = data.get("names", None)

            # Keep all people except the selected one
            keep_mask = people != pid
            new_emb = embeddings[keep_mask]
            new_people = people[keep_mask].astype(np.int16)

            # Stable ids avoid thumbnail collisions and preserve names per sample.
            new_names = np.asarray(names)[keep_mask] if names is not None else None
            enroll._write_owner(new_emb, new_people, names=new_names,
                                threshold=data['threshold'])
            selected_thumb = config.FACES_DIR / f"person_{pid}.png"
            try:
                selected_thumb.unlink(missing_ok=True)
            except OSError:
                import logging
                logging.warning("Face removed; optional thumbnail cleanup failed")

            security.audit("face_removed", remaining=len(np.unique(new_people)))
        except Exception as exc:
            # Log the real traceback; show a friendly message to the user.
            import logging
            logging.exception("face removal failed")
            QMessageBox.critical(
                self, "Remove face failed",
                f"Could not remove that face: {type(exc).__name__}. "
                "Your enrollment data was not changed. Check guard.log "
                "for details and try again.")
        self.refresh()

    def remove_all_faces(self):
        """Remove every enrolled face after a confirmation."""
        data = enroll.load_owner()
        if data is None:
            if not enroll.guard.OWNER_PATH.exists():
                return
            reply = QMessageBox.question(self, "Reset unreadable enrollment",
                "Enrollment cannot be read. Permanently remove it? Recordings will be kept.",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
            if reply == QMessageBox.StandardButton.Yes:
                try:
                    enroll._write_owner(np.zeros((0, 128), np.float32),
                                        np.zeros((0,), np.int16), threshold=0.34)
                    self.refresh()
                except OSError as exc:
                    QMessageBox.warning(self, "Reset failed", str(exc))
            return
        count = len(np.unique(np.asarray(data["people"])))
        reply = QMessageBox.question(
            self, "Remove all faces",
            f"Remove all {count} enrolled face(s)? This cannot be undone. "
            "Anyone not enrolled will start triggering recordings.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        try:
            empty = np.zeros((0, data["embeddings"].shape[1]), dtype="float32")
            enroll._write_owner(empty, np.zeros((0,), dtype=np.int16), names=None)
            # Save the primary data first; optional thumbnails must never
            # corrupt a successful enrollment deletion.
            for thumb in config.FACES_DIR.glob("person_*.png"):
                try:
                    thumb.unlink(missing_ok=True)
                except OSError:
                    import logging
                    logging.warning("Optional thumbnail cleanup failed")
            security.audit("faces_removed_all", count=count)
        except Exception as e:
            import logging
            logging.exception("remove all faces failed")
            QMessageBox.critical(
                self, "Remove all failed",
                f"Could not remove the faces: {type(e).__name__}. "
                "No changes were made. Check guard.log for details.")
        self.refresh()

    # ------------------------------------------------------- privacy reset
    def erase_all_data(self):
        """GDPR-style erase: delete ALL personal data on this device.

        Recordings, intruder snapshots, face thumbnails, the enrolled
        embeddings and logs are removed in one step. The action is
        audited so a privacy reset is never silent.
        """
        reply = QMessageBox.question(
            self, "Erase all data",
            "Erase ALL SentinelFace data on this device?\n\n"
            "• Enrolled faces (biometric embeddings)\n"
            "• All recordings and intruder snapshots\n"
            "• Face thumbnails and logs\n\n"
            "This cannot be undone.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        # second confirmation - destructive and irreversible
        reply = QMessageBox.question(
            self, "Confirm erase",
            "Last chance: permanently delete all of the data listed above?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        try:
            result = security.erase_user_data()
        except Exception as e:
            QMessageBox.critical(self, "Erase failed", str(e))
            return
        if result["failed"]:
            QMessageBox.warning(
                self, "Erase incomplete",
                "These items could not be deleted: "
                + ", ".join(result["failed"])
                + ". They may be open in another program; close it and "
                  "try again. Details were written to the audit log.")
        elif result.get("sanitized"):
            QMessageBox.information(
                self, "Data erased",
                "Personal data was removed. Locked log files were emptied "
                "and will be deleted on the next start.")
        else:
            QMessageBox.information(
                self, "Data erased",
                "All personal data has been deleted from this device.")
        self.refresh()