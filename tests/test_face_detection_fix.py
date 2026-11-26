"""Regression coverage: ordinary unknown faces must still trigger recording.

The detector used to be created with a 0.85 score floor and analyze() also
dropped every detection below 0.85. Real people walking into view are often
moving, at an angle or partly occluded and score well below that, so nobody
was ever recorded. Owner exclusion is decided by SFace and must remain
independent of the detector score floor.
"""
import sys
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from tests import support  # noqa: F401  (test crypto/QApplication adapter)
import guard
from monitoring import MonitorEngine

BOX = (20, 20, 100, 100)
FRAME = np.full((240, 320, 3), 128, np.uint8)


def row(confidence=0.65, box=BOX):
    return np.array([*box, 50, 50, 90, 50, 70, 70, 50, 95, 90, 95,
                     confidence], np.float32)


class DetectorFloorTests(unittest.TestCase):
    def test_detector_is_created_with_low_score_floor(self):
        saved = (guard.FACE_DET, guard.FACE_REC,
                 guard.OWNER_EMB, guard.OWNER_THRESHOLD)
        self.addCleanup(lambda: (
            setattr(guard, 'FACE_DET', saved[0]),
            setattr(guard, 'FACE_REC', saved[1]),
            setattr(guard, 'OWNER_EMB', saved[2]),
            setattr(guard, 'OWNER_THRESHOLD', saved[3]),
        ))
        with mock.patch.object(guard, '_verified_find',
                               side_effect=[Path('yunet.onnx'), Path('sface.onnx')]), \
             mock.patch.object(guard, '_find', return_value=None), \
             mock.patch.object(guard.cv2, 'FaceDetectorYN_create') as make_det, \
             mock.patch.object(guard.cv2, 'FaceRecognizerSF_create'):
            guard._init_detectors()
        args = make_det.call_args.args
        self.assertEqual(args[3], guard.DETECT_SCORE_MIN)
        self.assertLessEqual(args[3], 0.6)
        self.assertGreaterEqual(args[4], 0.4)   # relaxed NMS keeps neighbours

    def test_moderate_confidence_unknown_face_is_an_alert_candidate(self):
        detector = mock.Mock()
        detector.setInputSize = mock.Mock()
        detector.detect = mock.Mock(return_value=(
            None, np.asarray([row(0.65)], np.float32)))
        with mock.patch.object(guard, 'FACE_DET', detector), \
             mock.patch.object(guard, '_match_owner', return_value=(False, 0.1)):
            triggers, owners, scores = guard.analyze(
                FRAME, threshold=0.34, with_scores=True, strict=True)
        self.assertEqual(len(triggers), 1)
        self.assertEqual(owners, [])
        self.assertAlmostEqual(scores[0][0], 0.65, places=2)

    def test_moderate_confidence_owner_face_is_still_excluded(self):
        detector = mock.Mock()
        detector.setInputSize = mock.Mock()
        detector.detect = mock.Mock(return_value=(
            None, np.asarray([row(0.65)], np.float32)))
        with mock.patch.object(guard, 'FACE_DET', detector), \
             mock.patch.object(guard, '_match_owner', return_value=(True, 0.9)):
            triggers, owners = guard.analyze(FRAME, threshold=0.34, strict=True)
        self.assertEqual(triggers, [])
        self.assertEqual(len(owners), 1)

    def test_borderline_score_stays_below_the_floor(self):
        detector = mock.Mock()
        detector.setInputSize = mock.Mock()
        detector.detect = mock.Mock(return_value=(None, np.asarray(
            [row(guard.DETECT_SCORE_MIN)], np.float32)))
        with mock.patch.object(guard, 'FACE_DET', detector), \
             mock.patch.object(guard, '_match_owner') as match:
            self.assertEqual(([], []), guard.analyze(FRAME, threshold=0.34, strict=True))
        match.assert_not_called()


class WalkInRecordingTests(unittest.TestCase):
    def test_walk_in_with_moderate_confidence_starts_recording(self):
        events = []
        clock = [0.0]
        frames = [0]
        cap = mock.Mock()
        cap.read.side_effect = lambda: (frames.__setitem__(0, frames[0] + 1),
                                        (True, FRAME.copy()))[1]
        recorder = mock.Mock(session_dir=Path('session'))
        recorder.active = False
        detector = mock.Mock()
        detector.setInputSize = mock.Mock()
        detector.detect = mock.Mock(
            return_value=(None, np.asarray([row(0.65)], np.float32)))

        engine = MonitorEngine(
            {'sensitivity': 0.34, 'audio_alerts': False,
             'visual_alerts': False, 'stale_seconds': 60},
            emit=lambda *args: events.append(args),
            stop_check=lambda: any(e[0] == 'recordingStarted' for e in events))
        engine.stopped.wait = lambda seconds: clock.__setitem__(
            0, clock[0] + max(seconds, 0.125))
        with mock.patch('monitoring.time.monotonic', side_effect=lambda: clock[0]), \
             mock.patch.object(guard, 'initialize_models'), \
             mock.patch.object(guard, 'reload_owner'), \
             mock.patch.object(guard, 'open_camera', return_value=(cap, 0)), \
             mock.patch.object(guard, 'FACE_DET', detector), \
             mock.patch.object(guard, 'FACE_REC', mock.Mock()), \
             mock.patch.object(guard, 'OWNER_EMB', None), \
             mock.patch.object(guard, 'Recorder', return_value=recorder), \
             mock.patch.object(guard, 'save_intruder_snapshot'), \
             mock.patch.object(guard, 'grab_screen', return_value=FRAME), \
             mock.patch('mss.MSS', side_effect=RuntimeError('no desktop')), \
             mock.patch('security.write_state'), mock.patch('security.audit'):
            engine.run()
        recorder.start.assert_called_once()
        self.assertIn(('recordingStarted', 'session'),
                      [(e[0], str(e[1])) for e in events])
        self.assertTrue(any(e[0] == 'detectionEvent' for e in events))


if __name__ == '__main__':
    unittest.main()
