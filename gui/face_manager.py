"""
SentinelFace face manager.

Displays enrolled faces with thumbnails, and allows adding new faces or
removing existing ones at any time after installation. Changes persist to
owner.npz and take effect on the next monitoring cycle.
"""

from pathlib import Path

import cv2
import numpy as np
from PyQt6.QtCore import Qt, QSize
from PyQt6.QtGui import QIcon, QPixmap
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QListWidget, QListWidgetItem, QMessageBox, QInputDialog, QScrollArea,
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
        self.list.setMinimumHeight(300)
        lay.addWidget(self.list, 1)

        btnRow = QHBoxLayout()
        self.btnAdd = QPushButton("Add New Face")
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
        self.btnRefresh = QPushButton("Refresh")
        self.btnRefresh.setProperty("class", "ghost")
        self.btnRefresh.clicked.connect(self.refresh)
        btnRow.addWidget(self.btnAdd)
        btnRow.addWidget(self.btnRefresh)
        btnRow.addStretch(1)
        btnRow.addWidget(self.btnRemove)
        btnRow.addWidget(self.btnRemoveAll)
        btnRow.addWidget(self.btnErase)
        lay.addLayout(btnRow)

        self.lblStatus = QLabel("")
        self.lblStatus.setObjectName("stepHint")
        lay.addWidget(self.lblStatus)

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
        if data is None:
            self.lblStatus.setText(
                "No faces enrolled yet. Add faces to let the monitor "
                "ignore them.")
            self.btnRemove.setEnabled(False)
            self.btnRemoveAll.setEnabled(False)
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
            f"{total_samples} samples total — "
            f"threshold {float(data['threshold']):.3f}"
        )
        self.btnRemove.setEnabled(len(unique_ids) > 0)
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
        if dlg.exec():
            # After enrollment, refresh from persistence
            self.refresh()
        else:
            self.refresh()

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

            # Remap remaining person ids to be contiguous 0..N-1
            unique_ids = np.unique(new_people)
            old_to_new = {int(old): new for new, old in enumerate(unique_ids)}
            new_people = np.asarray([old_to_new[int(p)] for p in new_people],
                                    dtype=np.int16)

            # Remap names only when the stored labels are usable.
            new_names = None
            if names is not None and len(names) >= len(people):
                old_to_name = {}
                for i, p in enumerate(people):
                    old_to_name.setdefault(int(p), str(names[i]))
                kept_names = [old_to_name[int(p)] for p in unique_ids]
                if kept_names:
                    new_names = np.asarray(kept_names, dtype=np.str_)

            # Thumbnails are optional; missing files must never abort removal.
            for old_pid, new_pid in old_to_new.items():
                old_thumb = config.FACES_DIR / f"person_{old_pid}.png"
                new_thumb = config.FACES_DIR / f"person_{new_pid}.png"
                if old_thumb.exists() and not new_thumb.exists():
                    import shutil
                    shutil.move(str(old_thumb), str(new_thumb))
            selected_thumb = config.FACES_DIR / f"person_{pid}.png"
            if selected_thumb.exists():
                selected_thumb.unlink(missing_ok=True)

            enroll._write_owner(new_emb, new_people, names=new_names)
            security.audit("face_removed", remaining=len(unique_ids))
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
            # Delete thumbnails too; embeddings are cleared by saving an
            # empty set.  Re-enroll later with the "Add New Face" button.
            for thumb in config.FACES_DIR.glob("person_*.png"):
                thumb.unlink(missing_ok=True)
            empty = np.zeros((0, data["embeddings"].shape[1]),
                             dtype="float32")
            enroll._write_owner(
                empty, np.zeros((0,), dtype=np.int16), names=None)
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