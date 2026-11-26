# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec (GUI onefile).

Build-safe by design:
  * models/ is bundled ONLY when present and hash-verified by
    installer/fetch_models.py; a fresh clone with no models/ still builds.
  * sounddevice is a single module, not a package: collect its submodules
    and PortAudio binaries directly instead of collect_all() (which emits
    the "skipping module, not a package" warning and omits the DLLs).
"""
from pathlib import Path

import cv2
import hashlib
import config
from PyInstaller.utils.hooks import collect_all, collect_submodules

_ROOT = Path(SPECPATH) if 'SPECPATH' in globals() else Path('.')
_cv2_data = Path(cv2.__file__).parent / 'data'

datas = [
    ('gui/icon.ico', 'gui'),
    ('gui/styles.qss', 'gui'),
    ('gui/styles_light.qss', 'gui'),
    (str(_cv2_data), 'cv2/data'),
]

# Conditional model bundling: no error when models/ is absent (the app
# downloads verified models on first run in that case).
models_dir = _ROOT / 'models'
if models_dir.is_dir() and any(models_dir.glob('*.onnx')):
    for model in models_dir.glob('*.onnx'):
        expected = config.MODEL_SHA256.get(model.name)
        if expected is None or hashlib.sha256(model.read_bytes()).hexdigest() != expected:
            raise ValueError(f'Refusing unverified model: {model.name}')
        datas.append((str(model), 'models'))
    print(f'[spec] bundling {len(list(models_dir.glob("*.onnx")))} model(s)')

# PortAudio binaries live alongside the sounddevice module.
try:
    import sounddevice
    _portaudio = Path(sounddevice.__file__).parent / '_sounddevice_data' / \
        'portaudio-binaries'
    if _portaudio.is_dir():
        datas.append((str(_portaudio), '_sounddevice_data/portaudio-binaries'))
except Exception:
    pass

binaries = []
hiddenimports = [
    'config', 'guard', 'enroll', 'main', 'security',
    'gui.main_window', 'gui.monitor_thread', 'gui.face_manager',
    'gui.enrollment_wizard', 'gui.settings_dialog', 'gui.settings_store',
    'gui.theme', 'gui.permissions', 'gui.camera_dialog', 'gui.autostart',
    'PyQt6.QtCore', 'PyQt6.QtGui', 'PyQt6.QtWidgets',
]
hiddenimports += collect_submodules('sounddevice')

ret = collect_all('imageio_ffmpeg')
datas += ret[0]
binaries += ret[1]
hiddenimports += ret[2]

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
