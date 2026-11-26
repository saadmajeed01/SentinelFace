"""
SentinelFace monitor thread.

Runs the duty-cycled face-aware recording loop headlessly in a QThread so
the GUI stays responsive. Emits signals for status changes, detection
events, and recording lifecycle. Wraps guard.py primitives (camera open,
face analysis, Recorder) without touching any GUI widgets.
"""

import cv2
import datetime as dt
import os
import time
from pathlib import Path

from PyQt6.QtCore import QThread, pyqtSignal

import config
import security
try:
    from gui import guard  # when the gui package is importable (source runs)
except ImportError:  # frozen (PyInstaller) onefile builds
    import guard


class MonitorThread(QThread):
    """Headless duty-cycled monitor."""

    statusChanged = pyqtSignal(str)          # "idle" / "monitoring" / "stopped"
    detectionEvent = pyqtSignal(bool, int)   # stranger_found, face_count
    detectionStats = pyqtSignal(float, int, str, bool)  # confidence, faces, state, stable
    recordingStarted = pyqtSignal(str)       # session dir
    recordingStopped = pyqtSignal(str, float)  # session dir, duration
    errorOccurred = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._running = False
        self._paused = False
        self._camera_index = 0
        self._no_preview = True
        self._duration = 0.0
        self._rec = None
        self._cap = None
        self._sct = None
        self._monitor = None
        self._threshold_override = None
        self._camera_error_reported = False
        self._confidence = 0.0
        self._stranger_streak = 0
        self._last_stats_emit = 0.0

    def set_threshold_override(self, threshold):
        """Override the detection threshold (SFace cosine) while running."""
        self._threshold_override = threshold

    def _update_stats(self, scores, stranger_found, face_count):
        """Smooth confidence with an EMA and debounce state changes."""
        raw = guard.detection_confidence(scores, self._threshold_override)
        self._confidence = 0.65 * self._confidence + 0.35 * raw
        self._stranger_streak = (
            self._stranger_streak + 1 if stranger_found else 0)
        state = "stranger" if self._stranger_streak >= 2 else "clear"
        stable = self._stranger_streak >= 2 or self._stranger_streak == 0
        now = time.time()
        if now - self._last_stats_emit >= 0.25:
            self._last_stats_emit = now
            self.detectionStats.emit(round(self._confidence, 1), face_count,
                                     state, stable)

    # ---------------------------------------------------------------- control
    def start_monitoring(self, camera_index=0, duration=0.0):
        self._camera_index = camera_index
        self._duration = duration
        self._paused = False
        self._running = True
        self._camera_error_reported = False
        if not self.isRunning():
            self.start()

    def pause(self):
        self._paused = True

    def resume(self):
        self._paused = False

    def stop(self):
        self._running = False
        self._paused = False
        self.wait(3000)

    # ---------------------------------------------------------------- run
    def run(self):
        try:
            self._loop()
        except Exception as e:
            self.errorOccurred.emit(str(e))
        finally:
            self.statusChanged.emit("stopped")

    # ---------------------------------------------------------------- core loop
    def _loop(self):
        import mss

        # Do not claim "monitoring" until a camera has actually opened.
        self.statusChanged.emit("starting")
        rec = guard.Recorder(config.RECORD_DIR)
        sct = mss.MSS()
        monitor = sct.monitors[1]
        t0 = time.time()
        printed_cam = False
        cap = None

        try:
            while self._running:
                if self._paused:
                    time.sleep(0.2)
                    continue

                # ---- IDLE: wait for next sample ----
                wait_until = time.time() + config.CYCLE_SECONDS
                while time.time() < wait_until and self._running and not self._paused:
                    time.sleep(0.1)
                if self._duration > 0 and (time.time() - t0) > self._duration:
                    break

                # ---- SAMPLE: open camera briefly ----
                try:
                    cap, idx = guard.open_camera(self._camera_index)
                    if self._camera_error_reported or not printed_cam:
                        self._camera_error_reported = False
                        self.statusChanged.emit("monitoring")
                except RuntimeError as e:
                    # Report a missing camera ONCE. Repeating a modal error
                    # from this worker thread would spam dialogs and make the
                    # app look hung/closed. Keep retrying quietly instead.
                    if not self._camera_error_reported:
                        self._camera_error_reported = True
                        self.errorOccurred.emit(str(e))
                    self.statusChanged.emit("no-camera")
                    time.sleep(max(config.CYCLE_SECONDS, 5.0))
                    continue

                if not printed_cam:
                    printed_cam = True

                hits = 0
                frame = None
                for _ in range(config.SAMPLE_FRAMES):
                    if not self._running or self._paused:
                        break
                    ok, frame = cap.read()
                    if not ok:
                        break
                    triggers, owners, scores = guard.analyze(
                        frame, threshold=self._threshold_override,
                        with_scores=True)
                    self._update_stats(scores, bool(triggers), len(triggers))
                    if triggers:
                        hits += 1
                    if hits >= config.MIN_SAMPLE_HITS:
                        break

                if hits >= config.MIN_SAMPLE_HITS and frame is not None:
                    self.detectionEvent.emit(True, len(triggers))
                    quit_requested = self._record_session(
                        cap, frame, rec, sct, monitor, t0
                    )
                    self.detectionEvent.emit(False, 0)
                    if quit_requested:
                        break
                    self.statusChanged.emit("monitoring")

                if cap is not None:
                    cap.release()
                    cap = None
                    try:
                        security.write_state("camera_off")
                    except Exception:
                        pass
        finally:
            rec.stop()
            if cap is not None:
                cap.release()

    def _record_session(self, cap, first_frame, rec, sct, monitor, t0):
        """Record until STALE_SECONDS with no triggering face."""
        rec.start(first_frame)
        last_seen = time.time()
        bad_reads = 0
        self.recordingStarted.emit(str(rec.session_dir))

        try:
            while self._running and not self._paused:
                ok, frame = cap.read()
                if not ok:
                    bad_reads += 1
                    if bad_reads > config.MAX_BAD_READS:
                        rec.stop()
                        self.recordingStopped.emit(str(rec.session_dir),
                                                   time.time() - rec.started)
                        return False
                    time.sleep(0.1)
                    continue
                bad_reads = 0

                now = time.time()
                if self._duration > 0 and (time.time() - t0) > self._duration:
                    return True

                triggers, owners, scores = guard.analyze(
                    frame, threshold=self._threshold_override,
                    with_scores=True)
                self._update_stats(scores, bool(triggers), len(triggers))
                found = bool(triggers)
                if found:
                    last_seen = now
                    try:
                        guard.save_intruder_snapshot(frame)
                    except Exception as e:
                        print(f"[monitor] intruder snapshot failed: {e}")
                if not found and now - last_seen > config.STALE_SECONDS:
                    rec.stop()
                    self.recordingStopped.emit(str(rec.session_dir),
                                               time.time() - rec.started)
                    return False  # stranger left -> back to idle

                rec.write_cam(frame)
                try:
                    screen = guard.grab_screen(sct, monitor)
                except Exception:
                    import numpy as np
                    screen = __import__("numpy").zeros(
                        (config.SCREEN_SIZE[1], config.SCREEN_SIZE[0], 3),
                        np.uint8,
                    )
                rec.write_screen(screen)

                # brief yield so stop/pause is responsive
                time.sleep(0.005)
        finally:
            rec.stop()
            dur = time.time() - rec.started
            self.recordingStopped.emit(str(rec.session_dir), dur)
        return False
