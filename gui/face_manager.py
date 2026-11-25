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
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QListWidget, QListWidgetItem, QMessageBox, QInputDialog, QScrollArea,
)

import config
import enroll
from . import enrollment_wizard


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
        self.btnRefresh = QPushButton("Refresh")
        self.btnRefresh.setProperty("class", "ghost")
        self.btnRefresh.clicked.connect(self.refresh)
        btnRow.addWidget(self.btnAdd)
        btnRow.addWidget(self.btnRefresh)
        btnRow.addStretch(1)
        btnRow.addWidget(self.btnRemove)
        lay.addLayout(btnRow)

        self.lblStatus = QLabel("")
        self.lblStatus.setObjectName("stepHint")
        lay.addWidget(self.lblStatus)

    def refresh(self):
        """Refresh the widget display from owner.npz.

        Fixes the latent indexing bug: names is stored as a per-sample array,
        so we derive display names by unique person id rather than using pid
        as a direct index into the names array.
        """
        self.list.clear()
        data = enroll.load_owner()
        self._data = data
        if data is None:
            self.lblStatus.setText("No faces enrolled yet.")
            self.btnRemove.setEnabled(False)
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
                idx = int(np.where(people == pid)[0][0])
                self._person_names[int(pid)] = str(names[idx])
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
                item.setIcon(pix)
            self.list.addItem(item)
        self.lblStatus.setText(
            f"{len(unique_ids)} face(s) enrolled — "
            f"threshold {float(data['threshold']):.3f}"
        )
        self.btnRemove.setEnabled(len(unique_ids) > 0)

    def add_face(self):
        """Open enrollment wizard for a new person, merging with existing."""
        data = enroll.load_owner()
        dlg = enrollment_wizard.EnrollmentWizard(self, merge_with=data)
        if dlg.exec():
            # After enrollment, refresh from persistence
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

        reply = QMessageBox.question(
            self, "Remove face",
            f"Remove {name} from enrollment? This cannot be undone.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        data = enroll.load_owner()
        if data is None:
            return
        embeddings = data["embeddings"]
        people = np.asarray(data["people"])
        names = data.get("names", None)

        # Keep all people except the selected one
        keep_mask = people != pid
        new_emb = embeddings[keep_mask]
        new_people = people[keep_mask].astype(np.int16)

        # Remap remaining person ids to be contiguous 0..N-1
        unique_ids = np.unique(new_people)
        old_to_new = {}
        for new_idx, old_pid in enumerate(unique_ids):
            old_to_new[int(old_pid)] = new_idx
        new_people = np.asarray([old_to_new[int(p)] for p in new_people], dtype=np.int16)

        # Remap names: keep names for remaining persons, using old ids to look up
        new_names = None
        if names is not None:
            kept_names = []
            # Build a reverse map: old pid -> first occurrence name
            old_to_name = {}
            for i, p in enumerate(people):
                if int(p) not in old_to_name:
                    old_to_name[int(p)] = str(names[i])
            for old_pid in unique_ids:
                if old_pid == pid:
                    continue
                kept_names.append(old_to_name[old_pid])
            if kept_names:
                new_names = np.asarray(kept_names, dtype=object)

        # Rename thumbnail files: remap remaining thumbnails to new ids
        for old_pid, new_pid in old_to_new.items():
            old_thumb = config.FACES_DIR / f"person_{old_pid}.png"
            new_thumb = config.FACES_DIR / f"person_{new_pid}.png"
            if old_thumb.exists() and not new_thumb.exists():
                import shutil
                shutil.move(str(old_thumb), str(new_thumb))

        # Remove the selected person's thumbnail
        selected_thumb = config.FACES_DIR / f"person_{pid}.png"
        if selected_thumb.exists():
            selected_thumb.unlink()

        enroll._write_owner(new_emb, new_people, names=new_names)
        self.refresh()