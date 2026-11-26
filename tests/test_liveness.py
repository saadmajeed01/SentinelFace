"""Unit tests for the ADVISORY liveness cues (numpy only, no models/camera).

Coverage: pseudo-EAR blinks, no-blink sequences, texture/motion heuristics,
per-track state independence and expiry, score bounds, and the conservative
insufficient-data decision. None of these tests claim spoof protection.
"""
import math
import sys
import unittest
from pathlib import Path

import numpy as np

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import liveness  # noqa: E402


def landmarks(eye_y):
    """A 15-value YuNet row: eyes at eye_y, nose below them, mouth below."""
    return np.array([20, 20, 100, 100,
                     40, eye_y, 80, eye_y, 60, 50, 40, 80, 80, 80,
                     0.8], dtype=np.float32)


OPEN = landmarks(30.0)
CLOSED = landmarks(42.0)


def flat_crop():
    """Uniform gray crop: no detail, no texture."""
    return np.full((64, 64), 110, dtype=np.uint8)


def textured_crop():
    """Deterministic high-detail crop standing in for a sharp face."""
    return np.random.default_rng(7).integers(0, 256, (64, 64), dtype=np.uint8)


class EyeAspectRatioTests(unittest.TestCase):
    def test_open_eye_ratio_is_higher_than_closed(self):
        open_ear = liveness.eye_aspect_ratio(OPEN)
        closed_ear = liveness.eye_aspect_ratio(CLOSED)
        self.assertGreater(open_ear, closed_ear)
        self.assertLessEqual(closed_ear, open_ear * liveness.EAR_CLOSE_RATIO)

    def test_landmark_only_sequence_and_invalid_input(self):
        self.assertAlmostEqual(liveness.eye_aspect_ratio(OPEN[4:14]),
                               liveness.eye_aspect_ratio(OPEN))
        self.assertEqual(0.0, liveness.eye_aspect_ratio(None))
        self.assertEqual(0.0, liveness.eye_aspect_ratio(np.full(15, np.nan)))
        self.assertEqual(0.0, liveness.eye_aspect_ratio([1, 2, 3]))

    def test_blink_is_detected_on_reopen(self):
        tracker = liveness.LivenessTracker()
        results = [tracker.update(1, row) for row in
                   (OPEN, OPEN, CLOSED, CLOSED, OPEN)]
        self.assertEqual(0, results[-2].blinks)   # still closed, not counted
        self.assertEqual(1, results[-1].blinks)   # counted on reopen
        self.assertGreater(results[-1].blink_score, 0.0)

    def test_two_blinks_saturate_blink_score(self):
        tracker = liveness.LivenessTracker()
        rows = [OPEN, CLOSED, OPEN, OPEN, CLOSED, OPEN]
        result = [tracker.update(1, row) for row in rows][-1]
        self.assertEqual(2, result.blinks)
        self.assertAlmostEqual(1.0, result.blink_score)

    def test_flat_no_blink_sequence_produces_no_blink_evidence(self):
        tracker = liveness.LivenessTracker()
        results = [tracker.update(1, OPEN) for _ in range(8)]
        self.assertTrue(all(r.blinks == 0 for r in results))
        self.assertEqual(0.0, results[-1].blink_score)
        self.assertEqual(8, results[-1].frames_seen)


class TextureTests(unittest.TestCase):
    def test_high_detail_scores_above_flat(self):
        flat = liveness.texture_score(flat_crop())
        detailed = liveness.texture_score(textured_crop())
        self.assertAlmostEqual(0.0, flat)
        self.assertGreater(detailed, flat + 0.5)
        self.assertLessEqual(detailed, 1.0)

    def test_invalid_crops_have_no_texture_evidence(self):
        for crop in (None, np.full((2, 2), 5, np.uint8),
                     np.zeros((8, 8, 3), np.uint8),
                     np.full((8, 8), np.nan)):
            self.assertEqual(0.0, liveness.texture_score(crop))


class MotionTests(unittest.TestCase):
    def test_static_vs_moving_crop(self):
        crop = textured_crop()
        self.assertEqual(0.0, liveness.motion_score(crop, crop.copy()))
        moved = liveness.motion_score(crop, np.roll(crop, 3, axis=1))
        self.assertGreater(moved, 0.25)
        self.assertLessEqual(moved, 1.0)

    def test_missing_or_mismatched_crops_are_safe(self):
        self.assertEqual(0.0, liveness.motion_score(None, textured_crop()))
        self.assertEqual(0.0, liveness.motion_score(textured_crop(), None))
        self.assertEqual(0.0, liveness.motion_score(np.zeros((1, 1)),
                                                    np.zeros((2, 2))))
        self.assertEqual(0.0, liveness.motion_score(np.full((4, 4), np.nan),
                                                    np.zeros((4, 4))))
        # Different sizes are centre-cropped to a common region, not crashed.
        self.assertGreaterEqual(liveness.motion_score(
            textured_crop(), textured_crop()[:48, :48]), 0.0)


class TrackerStateTests(unittest.TestCase):
    def test_tracks_are_independent(self):
        tracker = liveness.LivenessTracker()
        for _ in range(3):
            tracker.update("flat", OPEN, flat_crop())
            tracker.update("flat", OPEN, flat_crop())
        for row in (OPEN, CLOSED, OPEN):
            tracker.update("blink", row, textured_crop())
        self.assertEqual(0, tracker._tracks["flat"].blinks)
        self.assertEqual(1, tracker._tracks["blink"].blinks)
        self.assertNotEqual(tracker._tracks["flat"].frames,
                            tracker._tracks["blink"].frames)
        self.assertIn("flat", tracker.track_ids())
        self.assertIn("blink", tracker.track_ids())

    def test_expiry_discards_stale_track(self):
        clock = [0.0]
        tracker = liveness.LivenessTracker(expiry_seconds=2.0,
                                           clock=lambda: clock[0])
        tracker.update(7, OPEN, textured_crop())
        tracker.update(7, OPEN, textured_crop())
        self.assertEqual(2, tracker._tracks[7].frames)
        clock[0] = 3.0
        result = tracker.update(7, OPEN, textured_crop())
        self.assertEqual(1, result.frames_seen)
        self.assertEqual(0, result.blinks)
        self.assertEqual("insufficient_data", result.reason)

    def test_prune_and_explicit_reset(self):
        clock = [0.0]
        tracker = liveness.LivenessTracker(expiry_seconds=2.0,
                                           clock=lambda: clock[0])
        tracker.update("a", OPEN)
        tracker.update("b", OPEN)
        clock[0] = 5.0
        self.assertEqual(2, tracker.prune())
        self.assertEqual((), tracker.track_ids())
        tracker.update("a", OPEN)
        tracker.reset("a")
        self.assertEqual((), tracker.track_ids())
        tracker.update("a", OPEN)
        tracker.reset()
        self.assertEqual((), tracker.track_ids())

    def test_tracker_scores_stay_bounded(self):
        tracker = liveness.LivenessTracker()
        crop = textured_crop()
        for row in (OPEN, CLOSED, OPEN, None, OPEN):
            result = tracker.update(1, row, crop if row is not None else None)
            self.assertTrue(0.0 <= result.score <= 1.0)


class CombinerTests(unittest.TestCase):
    def test_score_bounds_and_input_sanitising(self):
        samples = [(-5, 9, -1), (float("nan"), 0.5, 0.5),
                   (float("inf"), float("-inf"), 3), (0.3, 0.4, 0.2),
                   (1, 1, 1), (0, 0, 0)]
        for cues in samples:
            with self.subTest(cues=cues):
                result = liveness.liveness_signal(*cues, frames_seen=5)
                self.assertTrue(0.0 <= result.score <= 1.0)
                for cue in (result.blink_score, result.texture_score,
                            result.motion_score):
                    self.assertTrue(math.isfinite(cue))
                    self.assertTrue(0.0 <= cue <= 1.0)

    def test_insufficient_data_is_neutral_not_non_live(self):
        result = liveness.liveness_signal(1.0, 1.0, 1.0, frames_seen=1,
                                          min_frames=3)
        self.assertTrue(result.is_live)
        self.assertEqual("insufficient_data", result.reason)
        # Clear non-liveness needs enough observations AND a low score.
        result = liveness.liveness_signal(0.0, 0.0, 0.0, frames_seen=2,
                                          min_frames=3)
        self.assertTrue(result.is_live)
        result = liveness.liveness_signal(0.0, 0.0, 0.0, frames_seen=3,
                                          min_frames=3)
        self.assertFalse(result.is_live)
        self.assertEqual("non_live", result.reason)

    def test_threshold_is_configurable(self):
        cues = dict(blink_score=0.0, texture_score=0.4, motion_score=0.2,
                    frames_seen=6, min_frames=3)
        strict = liveness.liveness_signal(live_threshold=0.6, **cues)
        relaxed = liveness.liveness_signal(live_threshold=0.0, **cues)
        self.assertFalse(strict.is_live)
        self.assertTrue(relaxed.is_live)
        self.assertEqual(strict.score, relaxed.score)
        self.assertEqual("live", liveness.liveness_signal(
            1.0, 1.0, 1.0, frames_seen=6).reason)

    def test_texture_is_required_for_high_score(self):
        without_texture = liveness.liveness_signal(1.0, 0.0, 1.0,
                                                   frames_seen=5)
        with_texture = liveness.liveness_signal(1.0, 1.0, 1.0,
                                                frames_seen=5)
        self.assertLess(without_texture.score, 0.5)
        self.assertAlmostEqual(1.0, with_texture.score)


if __name__ == "__main__":
    unittest.main()
