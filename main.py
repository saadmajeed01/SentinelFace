#!/usr/bin/env python
"""
SentinelFace — Face-aware security monitor for Windows laptops.

Entry points:
    python main.py                                    # show the modern GUI
    python main.py monitor                            # hidden monitor loop
    python main.py enroll                             # enrollment wizard only
"""

import sys
from pathlib import Path

import config

# Ensure the gui package can import its siblings
PROJECT_DIR = Path(__file__).resolve().parent
if str(PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR))
if str(PROJECT_DIR / "gui") not in sys.path:
    sys.path.insert(0, str(PROJECT_DIR / "gui"))

from gui.main_window import SentinelFaceApp
from gui.monitor_thread import MonitorThread
import guard


def run_gui():
    """Show the main SentinelFace GUI window."""
    from PyQt6.QtWidgets import QApplication

    app = QApplication.instance()
    if app is None:
        app = QApplication(sys.argv)
    # Closing the dashboard window must NOT end monitoring (it hides to
    # the tray); only an explicit Quit stops everything.
    app.setQuitOnLastWindowClosed(False)
    # Note: Qt6 enables high-DPI scaling by default; the PyQt5-era
    # AA_EnableHighDpiScaling attribute no longer exists in PyQt6 and would
    # raise AttributeError, so nothing is set here.
    window = SentinelFaceApp()
    window.show()
    window._refresh_status_style("inactive")
    window.statusLine.setText(
        "System idle — camera released, LED off between samples"
    )
    return app.exec()


def run_monitor():
    """Run the hidden duty-cycled monitor (no GUI)."""
    from PyQt6.QtWidgets import QApplication

    app = QApplication.instance()
    if app is None:
        app = QApplication(sys.argv)
    # Qt6 enables high-DPI scaling by default (see run_gui note).

    win = SentinelFaceApp()
    win._start_monitor()
    # hide the main window; the monitor thread runs in the background
    win.hide()
    win.tray.setToolTip(f"{config.APP_NAME} — Monitor starting (hidden)")
    return app.exec()


def run_enroll():
    """Run the enrollment wizard only."""
    from PyQt6.QtWidgets import QApplication

    app = QApplication.instance()
    if app is None:
        app = QApplication(sys.argv)
    from gui.enrollment_wizard import EnrollmentWizard
    dlg = EnrollmentWizard()
    dlg.exec()
    return True


def cli():
    import argparse

    ap = argparse.ArgumentParser(
        description="SentinelFace — Face-aware security monitor"
    )
    ap.add_argument("--monitor", action="store_true",
                    help="Run the hidden duty-cycled monitor (no GUI)")
    ap.add_argument("--enroll", action="store_true",
                    help="Run the enrollment wizard only")
    args = ap.parse_args()

    if args.enroll:
        run_enroll()
        # After enrollment, fall back to the main GUI
        return run_gui()

    if args.monitor:
        return run_monitor()

    # default: show the modern GUI
    return run_gui()


if __name__ == "__main__":
    sys.exit(cli())