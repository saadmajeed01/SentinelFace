"""Reusable, user-friendly camera error dialog with actionable options."""

from PyQt6.QtWidgets import QMessageBox

from gui import permissions


def show_camera_error(parent, message, detail="", title="Camera unavailable"):
    """Ask the user what to do about a camera failure.

    Windows does not let applications change the camera privacy toggle.
    "Enable Now" therefore opens the Settings page and returns ``'awaiting'``
    so the caller shows a persistent "toggle it on, then Retry" state instead
    of pretending access was granted.

    Returns 'retry', 'settings', 'awaiting' or 'cancel'.
    """
    box = QMessageBox(parent)
    box.setWindowTitle(title)
    box.setIcon(QMessageBox.Icon.Warning)
    box.setText(message + "\n\nWindows privacy settings must be changed by "
                "you: press 'Enable Now' to open Settings, turn ON 'Let "
                "desktop apps access your camera', then press Retry.")
    if detail:
        box.setDetailedText(detail)
    btn_enable = box.addButton("Enable Now",
                               QMessageBox.ButtonRole.ActionRole)
    btn_settings = box.addButton("Open Settings",
                                 QMessageBox.ButtonRole.ActionRole)
    btn_retry = box.addButton("Retry", QMessageBox.ButtonRole.ActionRole)
    box.addButton(QMessageBox.StandardButton.Cancel)
    box.setDefaultButton(btn_retry)
    box.exec()
    clicked = box.clickedButton()
    if clicked == btn_enable:
        ok, msg = permissions.enable_camera_access()
        QMessageBox.information(
            parent, "Settings opened" if not ok else "Camera access",
            msg + "\n\nPress Retry after turning the toggle ON.")
        return "awaiting"
    if clicked == btn_settings:
        permissions.open_camera_settings()
        return "settings"
    if clicked == btn_retry:
        return "retry"
    return "cancel"
