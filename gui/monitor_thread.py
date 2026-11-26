"""Qt signal adapter for the shared continuous unknown-face engine."""
from PyQt6.QtCore import QThread, pyqtSignal

from gui.settings_store import load_settings
from monitoring import MonitorEngine


class MonitorThread(QThread):
    statusChanged = pyqtSignal(str)
    detectionEvent = pyqtSignal(bool, int)
    detectionStats = pyqtSignal(float, int, str, bool)
    recordingStarted = pyqtSignal(str)
    recordingStopped = pyqtSignal(str, float)
    errorOccurred = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._threshold_override = None
        self.engine = MonitorEngine(load_settings(), emit=self._emit)

    def _emit(self, signal, *args):
        getattr(self, signal).emit(*args)

    def set_threshold_override(self, threshold):
        self._threshold_override = threshold
        self.engine.settings['sensitivity'] = threshold

    def start_monitoring(self, camera_index=0, duration=0.0):
        if self.isRunning():
            return
        self.engine.settings['camera_index'] = camera_index
        self.engine.duration = duration
        self.engine.stopped.clear()
        self.start()

    def pause(self):
        self.engine.paused.set()

    def resume(self):
        self.engine.paused.clear()

    def stop(self):
        """Request cooperative shutdown; UI stays responsive while files finalize."""
        self.engine.stop()

    def run(self):
        try:
            self.engine.run()
        except Exception as exc:
            import logging
            logging.exception('monitor stopped after failure')
            self.errorOccurred.emit(str(exc))
