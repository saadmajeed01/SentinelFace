"""SentinelFace GUI package."""

import os
import sys

# Ensure the project root is importable for root-level modules
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

# Ensure the gui package is importable
sys.path.append(os.path.dirname(os.path.abspath(__file__)))
