"""SentinelFace automated regression suite (isolated personal data)."""
import atexit
import os
import tempfile
_TEST_DATA = tempfile.TemporaryDirectory(prefix='sentinelface-suite-')
os.environ['LOCALAPPDATA'] = _TEST_DATA.name
atexit.register(_TEST_DATA.cleanup)
