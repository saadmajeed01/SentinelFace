# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_all
import os
import cv2

# cv2's haarcascades live in cv2/data - bundle them for the fallback detector
_cv2_data = os.path.join(os.path.dirname(cv2.__file__), "data")

datas = [('models', 'models'),
         ('gui/styles.qss', 'gui'),
         ('gui/styles_light.qss', 'gui'),
         (_cv2_data, 'cv2/data')]
binaries = []
hiddenimports = [
    'config', 'guard', 'enroll', 'main',
    'gui.main_window', 'gui.monitor_thread', 'gui.face_manager',
    'gui.enrollment_wizard', 'gui.settings_dialog', 'gui.settings_store',
    'gui.theme', 'gui.permissions', 'gui.camera_dialog', 'gui.autostart',
    'PyQt6.QtCore', 'PyQt6.QtGui', 'PyQt6.QtWidgets',
]
tmp_ret = collect_all('imageio_ffmpeg')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
tmp_ret = collect_all('sounddevice')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]


a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='SentinelFace',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=['gui/icon.ico'],
)
