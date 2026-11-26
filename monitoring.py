"""Continuous unknown-face monitoring shared by desktop, CLI and service.

Tracks are ephemeral spatial identities, not a second biometric database.
An alert requires consecutive observations; brief missed detections retain
identity. A visible track alerts once, and re-entry is cooldown protected.
"""
from dataclasses import dataclass
import logging
import shutil
import threading
import time

import numpy as np

import config
import guard
import retention
import security


@dataclass
class Track:
    box: tuple
    last_seen: float
    hits: int = 1
    alerted: bool = False


def overlap(a, b):
    x, y = max(a[0], b[0]), max(a[1], b[1])
    right, bottom = min(a[0] + a[2], b[0] + b[2]), min(a[1] + a[3], b[1] + b[3])
    area = max(0, right - x) * max(0, bottom - y)
    return area / max(1, a[2] * a[3] + b[2] * b[3] - area)


class UnknownTracker:
    """Bounded, one-to-one IoU tracking with confirmation and re-arm delay."""
    def __init__(self, min_hits=config.CONFIRMATION_HITS, grace=config.TRACK_GRACE_SECONDS,
                 cooldown=config.EVENT_COOLDOWN_SECONDS):
        self.min_hits = min_hits
        self.grace = grace
        self.cooldown = cooldown
        self.tracks = {}
        self._next_id = 1
        self._last_event = float('-inf')

    def update(self, unknown, known=(), now=None):
        now = time.monotonic() if now is None else now
        self.tracks = {key: track for key, track in self.tracks.items()
                       if now - track.last_seen <= self.grace}
        # A positive recognition resets any overlapping unknown hypothesis.
        for key in list(self.tracks):
            if any(overlap(self.tracks[key].box, box) >= 0.3 for box in known):
                del self.tracks[key]
        available = set(self.tracks)
        visible = []
        for box in unknown:
            key = max(available, key=lambda k: overlap(self.tracks[k].box, box), default=None)
            if key is not None and overlap(self.tracks[key].box, box) >= 0.25:
                available.remove(key)
                track = self.tracks[key]
                track.hits = track.hits + 1 if now - track.last_seen <= 1.0 else 1
                track.box, track.last_seen = tuple(box), now
            else:
                key = self._next_id
                self._next_id += 1
                self.tracks[key] = Track(tuple(box), now)
            visible.append(key)
        for key in available:
            self.tracks[key].hits = 0
        confirmed = [key for key in visible if self.tracks[key].hits >= self.min_hits]
        fresh = [key for key in confirmed if not self.tracks[key].alerted]
        # Group simultaneous unknowns into one event, not one event per frame.
        event = bool(fresh) and now - self._last_event >= self.cooldown
        if event:
            self._last_event = now
            for key in fresh:
                self.tracks[key].alerted = True
        return event, len(confirmed)


class MonitorEngine:
    """Hardware loop. All optional capture resources are lazy and closed once."""
    def __init__(self, settings, emit=None, stop_check=None, duration=0):
        self.settings = dict(settings)
        self.emit = emit or (lambda *args: None)
        self.stop_check = stop_check or (lambda: False)
        self.duration = duration
        self.stopped = threading.Event()
        self.paused = threading.Event()
        self.tracker = UnknownTracker()

    def stop(self):
        self.stopped.set()

    def _done(self):
        return self.stopped.is_set() or self.stop_check() or (
            self.duration > 0 and time.monotonic() - self.started >= self.duration)

    def run(self):
        self.started = time.monotonic()
        self.tracker = UnknownTracker()
        cap, screen = None, None
        recorder = guard.Recorder(config.RECORD_DIR)
        last_unknown, last_reload, last_stats, last_screen = 0.0, 0.0, 0.0, 0.0
        retry_at = 0.0
        last_disk_check = 0.0
        reads_failed = 0
        owner_signature = None
        recording = False
        session = None
        record_started = 0.0

        def apply_retention():
            """Prune old/oversized media using the validated settings."""
            try:
                retention.sweep(
                    max_age_days=self.settings.get('retention_max_days',
                                                  config.RETENTION_MAX_DAYS),
                    max_size_mib=self.settings.get('retention_max_mib',
                                                   config.RETENTION_MAX_MIB),
                    grace_seconds=config.RETENTION_GRACE_SECONDS)
            except Exception:
                logging.exception('media retention sweep failed')

        def finish_recording():
            nonlocal recording
            if recording:
                try:
                    recorder.stop()
                    if recorder.protection_failures:
                        self.emit('errorOccurred',
                                  'Some recordings could not be encrypted and '
                                  'were discarded. Check the log for details.')
                finally:
                    recording = False
                    self.emit('recordingStopped', str(session), time.monotonic() - record_started)
                    apply_retention()

        self.emit('statusChanged', 'starting')
        try:
            guard.initialize_models()
            guard.configure_liveness(
                enabled=self.settings.get('liveness_enabled', config.LIVENESS_ENABLED))
            apply_retention()
            while not self._done():
                now = time.monotonic()
                if self.paused.is_set():
                    finish_recording()
                    if cap is not None:
                        cap.release()
                        cap = None
                    self.stopped.wait(0.1)
                    continue
                if cap is None:
                    if now < retry_at:
                        self.stopped.wait(0.1)
                        continue
                    try:
                        cap, _ = guard.open_camera(self.settings.get('camera_index', 0))
                    except RuntimeError as exc:
                        self.emit('errorOccurred', str(exc))
                        self.emit('statusChanged', 'no-camera')
                        retry_at = now + 5.0
                        continue
                    self.emit('statusChanged', 'monitoring')
                    security.write_state('monitoring')
                ok, frame = cap.read()
                if not ok or frame is None:
                    reads_failed += 1
                    if reads_failed >= config.MAX_BAD_READS:
                        finish_recording()
                        cap.release()
                        cap = None
                        reads_failed = 0
                        retry_at = now + 5.0
                        self.emit('errorOccurred', 'Camera stopped delivering frames; reconnecting.')
                        self.emit('statusChanged', 'no-camera')
                    self.stopped.wait(0.1)
                    continue
                reads_failed = 0
                if now - last_reload >= 1:
                    last_reload = now
                    try:
                        stat = guard.OWNER_PATH.stat()
                        signature = (stat.st_mtime_ns, stat.st_size)
                    except FileNotFoundError:
                        signature = None
                    if signature != owner_signature:
                        guard.reload_owner()
                        owner_signature = signature
                        self.tracker = UnknownTracker()
                unknown, known, scores = guard.analyze(
                    frame, threshold=self.settings.get('sensitivity'), with_scores=True,
                    strict=True)
                event, confirmed = self.tracker.update(unknown, known, now)
                if confirmed:
                    last_unknown = now
                if now - last_stats >= 0.25:
                    last_stats = now
                    self.emit('detectionStats', guard.detection_confidence(scores),
                              len(unknown) + len(known),
                              'stranger' if confirmed else 'clear', not unknown or bool(confirmed))
                if event:
                    security.audit('unknown_face_event', faces=confirmed)
                    self.emit('detectionEvent', True, confirmed)
                    try:
                        guard.save_intruder_snapshot(frame)
                    except OSError:
                        logging.exception('event snapshot failed')
                        self.emit('errorOccurred', 'Unable to save event snapshot; check disk space.')
                    if self.settings.get('audio_alerts', True):
                        guard.beep()
                    if not recording:
                        recorder.start(frame)
                        session = recorder.session_dir
                        record_started = time.monotonic()
                        recording = True
                        self.emit('recordingStarted', str(session))
                if recording:
                    if now - last_disk_check >= 5:
                        last_disk_check = now
                        if shutil.disk_usage(config.RECORD_DIR).free < 64 * 1024 * 1024:
                            raise OSError('Storage almost full; monitoring stopped to protect recordings.')
                    if now - last_unknown >= self.settings.get('stale_seconds', 10):
                        finish_recording()
                        self.emit('statusChanged', 'monitoring')
                    else:
                        if self.settings.get('visual_alerts', True):
                            guard.stamp_overlay(frame, True, bool(confirmed))
                        recorder.write_cam(frame)
                        if now - last_screen >= 1 / config.SCR_FPS:
                            last_screen = now
                            image = np.zeros((config.SCREEN_SIZE[1], config.SCREEN_SIZE[0], 3), np.uint8)
                            if screen is None:
                                try:
                                    import mss
                                    screen = mss.MSS()
                                except Exception:
                                    # Camera security must work without a desktop (service/session 0).
                                    screen = False
                                    self.emit('errorOccurred', 'Screen capture unavailable; camera recording continues.')
                            if screen:
                                try:
                                    image = guard.grab_screen(screen, screen.monitors[1])
                                except Exception:
                                    logging.warning('screen capture failed')
                            recorder.write_screen(image)
                # Cap analysis at 8 Hz; camera stays open until explicitly stopped.
                self.stopped.wait(max(0, 1 / config.ANALYSIS_FPS - (time.monotonic() - now)))
        finally:
            try:
                finish_recording()
            finally:
                guard.configure_liveness(enabled=False)
                if cap is not None:
                    cap.release()
                if screen:
                    screen.close()
                security.write_state('stopped')
                self.emit('statusChanged', 'stopped')
