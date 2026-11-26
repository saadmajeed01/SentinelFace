"""In-app review of encrypted recordings and event snapshots.

Media on disk is always an authenticated ciphertext envelope. This dialog is
the only UI that turns it back into a readable file: for playback we hand the
OS a decrypted temporary copy through ``media_crypto.readable_path`` and keep
the handle alive until the dialog closes. Nothing is ever decrypted in place.
"""
from __future__ import annotations

import shutil
from datetime import datetime
from pathlib import Path

import config
import licensing
import media_crypto
import security
from PyQt6.QtCore import Qt, QUrl
from PyQt6.QtGui import QDesktopServices, QImage, QPixmap
from PyQt6.QtWidgets import (
    QDialog, QFileDialog, QHBoxLayout, QLabel, QListWidget, QListWidgetItem,
    QMessageBox, QPushButton, QSplitter, QTextBrowser, QVBoxLayout, QWidget,
)

_MEDIA_SUFFIXES = {".avi", ".mp4", ".wav", ".jpg", ".jpeg", ".png"}
_EVENT_ROLE = Qt.ItemDataRole.UserRole + 1


def _human_size(size: int) -> str:
    value = float(size)
    for unit in ("B", "KiB", "MiB", "GiB"):
        if value < 1024 or unit == "GiB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GiB"


def _timestamp(path: Path) -> str:
    try:
        return datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S")
    except OSError:
        return "unknown"


class ReviewDialog(QDialog):
    """List stored events, inspect them, open decrypted media, delete events."""

    def __init__(self, parent=None, record_dir=None, snapshots_dir=None):
        super().__init__(parent)
        self.setWindowTitle("Review events — SentinelFace")
        self.resize(880, 560)
        self.record_dir = Path(record_dir or config.RECORD_DIR)
        self.snapshots_dir = Path(snapshots_dir or config.SNAPSHOTS_DIR)
        self._handles = []          # decrypted temp copies kept alive
        self._active_path = None    # session dir or snapshot file

        self.listWidget = QListWidget()
        self.listWidget.currentItemChanged.connect(self._on_selection)
        self.details = QTextBrowser()
        self.details.setOpenExternalLinks(False)
        self.thumbnail = QLabel("Select an event snapshot to preview it.")
        self.thumbnail.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.thumbnail.setMinimumHeight(180)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.addWidget(self.details, 1)
        right_layout.addWidget(self.thumbnail)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.addWidget(self.listWidget)
        splitter.addWidget(right)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 2)

        self.btnOpen = QPushButton("Open decrypted media", clicked=self._open_media)
        self.btnFolder = QPushButton("Open folder", clicked=self._open_folder)
        self.btnExport = QPushButton("Export selected", clicked=self._export_selected)
        self.btnUpgrade = QPushButton("Upgrade to Pro", clicked=self._open_checkout)
        self.btnDelete = QPushButton("Delete selected", clicked=self._delete_selected)
        self.btnClose = QPushButton("Close", clicked=self.close)
        buttons = QHBoxLayout()
        for button in (self.btnOpen, self.btnFolder, self.btnExport,
                       self.btnUpgrade, self.btnDelete, self.btnClose):
            buttons.addWidget(button)
        self.quotaLbl = QLabel("")

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("Recordings are encrypted at rest. Opening creates a private temporary copy for your media player."))
        layout.addWidget(self.quotaLbl)
        layout.addWidget(splitter, 1)
        layout.addLayout(buttons)

        self.refresh()

    # -- population -----------------------------------------------------
    def refresh(self):
        """Reload the event list from disk (newest first)."""
        self.listWidget.clear()
        self.details.clear()
        self.thumbnail.setText("Select an event snapshot to preview it.")
        self._active_path = None

        if self.snapshots_dir.is_dir():
            for path in sorted(self.snapshots_dir.rglob("*"),
                               key=lambda p: p.stat().st_mtime if p.is_file() else 0,
                               reverse=True):
                if not path.is_file() or path.suffix.lower() not in _MEDIA_SUFFIXES:
                    continue
                item = QListWidgetItem(f"Event snapshot · {_timestamp(path)}")
                item.setData(_EVENT_ROLE, path)
                self.listWidget.addItem(item)

        if self.record_dir.is_dir():
            sessions = [p for p in self.record_dir.iterdir()
                        if p.is_dir() and not p.name.startswith(".")]
            for session in sorted(sessions, key=lambda p: p.stat().st_mtime, reverse=True):
                item = QListWidgetItem(f"Session · {session.name}")
                item.setData(_EVENT_ROLE, session)
                self.listWidget.addItem(item)
        if self.listWidget.count() == 0:
            self.listWidget.addItem("No events stored yet.")
        self._refresh_quota_label()

    def _refresh_quota_label(self):
        try:
            status = licensing.check_license()
            paid = status.plan not in (licensing.TIER_FREE, 'trial', None)
        except Exception:
            paid = False
        if paid:
            self.quotaLbl.setText("Pro plan: daily export limits do not apply.")
            return
        used, limit, remaining = licensing.export_quota()
        self.quotaLbl.setText(
            f"Free exports today: {used}/{limit} ({remaining} remaining). "
            "Upgrade to Pro for unlimited exports.")

    # -- selection ------------------------------------------------------
    def _on_selection(self, current, _previous=None):
        if current is None:
            return
        path = current.data(_EVENT_ROLE)
        if not isinstance(path, Path):
            self.details.setPlainText("No event selected.")
            return
        self._active_path = path
        if path.is_dir():
            files = sorted(p for p in path.rglob("*")
                           if p.is_file() and p.suffix.lower() in _MEDIA_SUFFIXES)
            lines = [f"Session: {path.name}",
                     f"Recorded: {_timestamp(path)}",
                     f"Files: {len(files)}"]
            for item in files:
                protected = "encrypted" if media_crypto.is_protected(item) else "PLAINTEXT"
                lines.append(f"  • {item.name} — {_human_size(item.stat().st_size)} ({protected})")
            self.details.setPlainText("\n".join(lines))
            self.thumbnail.setText("Select an event snapshot to preview it.")
        else:
            protected = "encrypted" if media_crypto.is_protected(path) else "PLAINTEXT"
            self.details.setPlainText(
                f"Snapshot: {path.name}\nCaptured: {_timestamp(path)}\n"
                f"Size: {_human_size(path.stat().st_size)} ({protected})")
            self._show_thumbnail(path)

    def _show_thumbnail(self, path: Path):
        try:
            raw = media_crypto.read_media(path)
            image = QImage.fromData(raw)
            if image.isNull():
                self.thumbnail.setText("Preview unavailable for this file.")
                return
            pixmap = QPixmap.fromImage(image)
            self.thumbnail.setPixmap(pixmap.scaledToWidth(
                420, Qt.TransformationMode.SmoothTransformation))
        except Exception:
            self.thumbnail.setText("Preview unavailable — media could not be decrypted.")

    # -- actions --------------------------------------------------------
    def _media_files(self):
        if self._active_path is None:
            return []
        if self._active_path.is_dir():
            return sorted(p for p in self._active_path.rglob("*")
                          if p.is_file() and p.suffix.lower() in _MEDIA_SUFFIXES)
        return [self._active_path]

    def _open_media(self):
        files = self._media_files()
        if not files:
            QMessageBox.information(self, "Review", "Select an event with media to open.")
            return
        try:
            # Keep every handle alive: the OS player may read the temp copy
            # after this method returns, and cleanup must not race it.
            handle = media_crypto.readable_path(files[0])
            self._handles.append(handle)
            if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(handle))):
                raise OSError("no application opened the file")
        except Exception as exc:
            QMessageBox.warning(self, "Review", f"Could not open media: {exc}")

    def _open_folder(self):
        path = self._active_path
        folder = path if (path is not None and path.is_dir()) else (
            path.parent if path is not None else self.record_dir)
        folder.mkdir(parents=True, exist_ok=True)
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder))):
            QMessageBox.warning(self, "Review", "Could not open the folder.")

    def _export_selected(self):
        """Decrypt selected media into a folder the user chooses (free quota)."""
        files = self._media_files()
        if not files:
            QMessageBox.information(self, "Review", "Select an event with media to export.")
            return
        if not licensing.can_export():
            used, limit, _ = licensing.export_quota()
            QMessageBox.information(
                self, "Free export limit",
                f"Today's free export limit is already used ({used}/{limit}). "
                "Upgrade to Pro or try again tomorrow.")
            return
        destination = QFileDialog.getExistingDirectory(
            self, "Export decrypted media", str(Path.home()))
        if not destination:
            return
        folder = Path(destination)
        written = 0
        saved = []
        try:
            folder.mkdir(parents=True, exist_ok=True)
            for source in files:
                raw = media_crypto.read_media(source)
                name = Path(source.name).name or "media.bin"
                target = folder / name
                counter = 1
                while target.exists():
                    target = folder / f"{counter}_{name}"
                    counter += 1
                target.write_bytes(raw)
                saved.append(target)
                written += 1
        except Exception as exc:
            QMessageBox.warning(self, "Review", f"Export failed: {exc}")
            return
        if written and licensing.record_export():
            security.audit("review_export", count=written)
            self._refresh_quota_label()
            QMessageBox.information(
                self, "Review", f"Exported {written} file(s) to {folder}.")
        else:
            for target in saved:
                try:
                    target.unlink()
                except OSError:
                    pass
            QMessageBox.warning(
                self, "Review",
                "Export quota could not be recorded; exported files were removed.")

    def _open_checkout(self):
        """Open the configured upgrade URL; never invent a storefront."""
        url = config.checkout_url()
        if not url:
            QMessageBox.information(
                self, "Upgrade to Pro",
                "No checkout URL is configured. Ask your administrator to set "
                "SENTINELFACE_CHECKOUT_URL to enable upgrades.")
            return False
        qurl = QUrl(url)
        if qurl.scheme() not in ("http", "https") or not qurl.host():
            QMessageBox.warning(
                self, "Upgrade to Pro",
                "The configured checkout URL is not a valid http(s) address.")
            return False
        if not QDesktopServices.openUrl(qurl):
            QMessageBox.warning(
                self, "Upgrade to Pro",
                f"Could not open the upgrade page. URL: {url}")
            return False
        return True

    def _delete_selected(self):
        if self._active_path is None:
            return
        label = "this session" if self._active_path.is_dir() else "this snapshot"
        answer = QMessageBox.question(
            self, "Delete event", f"Permanently delete {label}? This cannot be undone.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if answer != QMessageBox.StandardButton.Yes:
            return
        path = self._active_path
        try:
            if path.is_dir():
                shutil.rmtree(path)
            else:
                path.unlink()
            security.audit("review_delete", count=1)
        except OSError as exc:
            QMessageBox.warning(self, "Review", f"Could not delete: {exc}")
            return
        self._active_path = None
        self.refresh()

    def closeEvent(self, event):
        # Decrypted temp copies are removed when their handles are closed.
        for handle in self._handles:
            handle.close()
        self._handles.clear()
        super().closeEvent(event)
