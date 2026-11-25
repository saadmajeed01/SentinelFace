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
import guard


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
        unique_ids = np.unique(people)
        for pid in unique_ids:
            mask = people == pid
            count = int(mask.sum())
            name = names[pid] if names is not None and pid < len(names) else f"Person {pid+1}"
            item = QListWidgetItem(f"{name}  ({count} samples)")
            item.setData(Qt.ItemDataRole.UserRole, int(pid))
            item.setData(Qt.ItemDataRole.UserRole + 1, count)
            # thumbnail
            thumb = config.FACES_DIR / f"person_{int(pid)}.png"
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
        from gui.enrollment_wizard import EnrollmentWizard
        data = enroll.load_owner()
        dlg = EnrollmentWizard(self, merge_with=data)
        if dlg.exec():
            self.refresh()

    def remove_selected(self):
        items = self.list.selectedItems()
        if not items:
            QMessageBox.information(self, "Remove face", "Select a face to remove.")
            return
        item = items[0]
        pid = item.data(Qt.ItemDataRole.UserRole)
        name = item.text().split("  (")[0]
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
        mask = people != pid
        new_emb = embeddings[mask]
        new_people = people[mask]
        # renumber remaining ids to 0..n-1
        unique_ids = np.unique(new_people)
        remap = {int(old): i for i, old in enumerate(unique_ids)}
        new_people = np.asarray([remap[int(p)] for p in new_people], dtype=np.int16)
        new_names = None
        if names is not None:
            kept = [names[int(p)] for p in people if int(p) != pid]
            new_names = np.asarray(kept, dtype=object)
        enroll._write_owner(new_emb, new_people, names=new_names)
        # remove orphan thumbnail
        thumb = config.FACES_DIR / f"person_{pid}.png"
        if thumb.exists():
            thumb.unlink()
        self.refresh()
