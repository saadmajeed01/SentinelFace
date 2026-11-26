#!/usr/bin/env python
"""
SentinelFace — Face-aware security monitor for Windows laptops.

Entry points:
    python main.py                                    # show the modern GUI
    python main.py --monitor                            # hidden monitor loop
"""

import sys

import config

from gui.main_window import SentinelFaceApp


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
    return app.exec()


def run_monitor():
    """Run the background continuous monitor (no GUI)."""
    from PyQt6.QtWidgets import QApplication

    app = QApplication.instance()
    if app is None:
        app = QApplication(sys.argv)
    # Qt6 enables high-DPI scaling by default (see run_gui note).

    app.setQuitOnLastWindowClosed(False)
    win = SentinelFaceApp()
    win._start_monitor()
    # hide the main window; the monitor thread runs in the background
    if win.tray.isSystemTrayAvailable():
        win.hide()
    else:
        win.show()  # a background monitor must remain controllable without a tray
    win.tray.setToolTip(f"{config.APP_NAME} — Monitor starting (hidden)")
    return app.exec()


def cli():
    import argparse

    ap = argparse.ArgumentParser(
        description="SentinelFace — Face-aware security monitor"
    )
    ap.add_argument("--monitor", action="store_true",
                    help="Run the background continuous monitor (no GUI)")
    args = ap.parse_args()

    if args.monitor:
        return run_monitor()

    # default: show the modern GUI
    return run_gui()


if __name__ == "__main__":
    sys.exit(cli())