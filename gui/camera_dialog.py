"""Reusable, user-friendly camera error dialog with actionable options."""

from PyQt6.QtWidgets import QMessageBox

from gui import permissions


def show_camera_error(parent, message, detail="", title="Camera unavailable"):
    """Ask the user what to do about a camera failure.

    Returns 'retry', 'settings' or 'cancel'.
    """
    box = QMessageBox(parent)
    box.setWindowTitle(title)
    box.setIcon(QMessageBox.Icon.Warning)
    box.setText(message)
    if detail:
        box.setDetailedText(detail)
    btn_settings = box.addButton("Open Settings",
                                 QMessageBox.ButtonRole.ActionRole)
    btn_retry = box.addButton("Retry", QMessageBox.ButtonRole.ActionRole)
    box.addButton(QMessageBox.StandardButton.Cancel)
    box.setDefaultButton(btn_retry)
    box.exec()
    clicked = box.clickedButton()
    if clicked == btn_settings:
        permissions.open_camera_settings()
        return "settings"
    if clicked == btn_retry:
        return "retry"
    return "cancel"
