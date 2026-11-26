"""Test-only platform adapters; NEVER imported by application code.

Linux cannot provide DPAPI. Exercise storage logic with an authenticated,
reversible test double; Windows runs the actual DPAPI integration tests.
Keep one strong QApplication reference for the whole test process.
"""
import hashlib
import hmac
import os

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import security
from PyQt6.QtWidgets import QApplication

APP = QApplication.instance() or QApplication([])

if os.name != 'nt':
    _KEY = b'SentinelFace test-only crypto adapter, not production encryption'

    def _protect(data):
        masked = bytes(value ^ 0xA7 for value in data)
        return hmac.digest(_KEY, masked, hashlib.sha256) + masked

    def _unprotect(data):
        if len(data) < 32 or not hmac.compare_digest(data[:32], hmac.digest(_KEY, data[32:], hashlib.sha256)):
            raise security.CryptoError('test payload authentication failed')
        return bytes(value ^ 0xA7 for value in data[32:])

    security._protect = _protect
    security._unprotect = _unprotect
