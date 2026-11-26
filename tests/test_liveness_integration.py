"""Advisory liveness is wired into analyze() conservatively.

It may downgrade an otherwise matched owner after repeated low-evidence
observations, but can never promote an unknown face and is off by default.
"""

import unittest
from unittest import mock

import numpy as np

from tests import support  # noqa: F401  (test crypto/QApplication adapter)
import guard

FRAME = np.full((240, 320, 3), 128, np.uint8)
ROW = np.array([20, 20, 100, 100, 50, 50, 90, 50, 70, 70, 50, 95, 90, 95,
                0.65], np.float32)


class LivenessIntegrationTests(unittest.TestCase):
    def setUp(self):
        saved = (guard.FACE_DET, guard.FACE_REC, guard.OWNER_EMB,
                 guard._LIVENESS_ENABLED)
        self.addCleanup(lambda: (
            setattr(guard, 'FACE_DET', saved[0]),
            setattr(guard, 'FACE_REC', saved[1]),
            setattr(guard, 'OWNER_EMB', saved[2]),
            guard.configure_liveness(enabled=saved[3]),
        ))
        guard.configure_liveness(enabled=False)
        self.detector = mock.Mock()
        self.detector.setInputSize = mock.Mock()
        self.detector.detect = mock.Mock(return_value=(
            None, np.asarray([ROW], np.float32)))
        self.recognizer = mock.Mock()
        # Flat crop: no texture, no motion, no blink -> low liveness evidence.
        self.recognizer.alignCrop = mock.Mock(
            return_value=np.full((48, 48, 3), 128, np.uint8))

    def _analyze(self):
        with mock.patch.object(guard, 'FACE_DET', self.detector), \
             mock.patch.object(guard, 'FACE_REC', self.recognizer), \
             mock.patch.object(guard, '_match_owner', return_value=(True, 0.9)):
            return guard.analyze(FRAME, threshold=0.34, strict=True)

    def test_disabled_by_default_owner_stays_owner(self):
        for _ in range(5):
            triggers, owners = self._analyze()
            self.assertEqual(owners, [(20, 20, 100, 100)])
            self.assertEqual(triggers, [])

    def test_repeated_low_evidence_downgrades_owner(self):
        guard.configure_liveness(enabled=True, threshold=0.5)
        triggers, owners = self._analyze()
        self.assertEqual(len(owners), 1)  # neutral while data is insufficient
        self.assertEqual(triggers, [])
        for _ in range(3):
            triggers, owners = self._analyze()
        self.assertEqual(owners, [])
        self.assertEqual(triggers, [(20, 20, 100, 100)])
        result = guard.last_liveness_result()
        self.assertIsNotNone(result)
        self.assertFalse(result.is_live)

    def test_unknown_face_is_never_promoted(self):
        guard.configure_liveness(enabled=True, threshold=0.5)
        triggers = []
        for _ in range(5):
            with mock.patch.object(guard, 'FACE_DET', self.detector), \
                 mock.patch.object(guard, 'FACE_REC', self.recognizer), \
                 mock.patch.object(guard, '_match_owner', return_value=(False, 0.1)):
                found, owners = guard.analyze(FRAME, threshold=0.34, strict=True)
            triggers.extend(found)
            self.assertEqual(owners, [])
        self.assertEqual(len(triggers), 5)
        self.assertEqual(owners, [])


if __name__ == "__main__":
    unittest.main()
