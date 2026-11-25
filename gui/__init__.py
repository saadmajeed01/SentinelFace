"""SentinelFace GUI package."""

import os
import sys

# The project root (where config.py, guard.py, enroll.py ... live) must be
# importable so the gui package can import the root-level modules.
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
