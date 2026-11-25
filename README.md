# SentinelFace

A face-aware, duty-cycled security monitor for your own Windows laptop that
records **video + audio together** in real time:

- **Privacy-LED duty cycling** — the camera is *off* (LED dark) most of the
  time; it wakes for a ~1 s sample every 5 s, so the light never sits
  permanently on.
- **Face enrollment** — run the setup wizard once per person: guided
  multi-angle + expression checkpoints. Enrolled faces are **ignored**;
  any unknown face triggers recording.
- **Dynamic face count (1–50)** — add or remove enrolled faces at any time
  from the **Manage Faces** dialog; data persists in
  `%LOCALAPPDATA%\SentinelFace\owner.npz` across restarts.
- **Audio + video recorded together** — microphone, webcam and screen are
  captured simultaneously and muxed into a single **MP4 (H.264 + AAC)** that
  plays back at **normal speed** (never fast-forwarded or slowed).
- **Adjustable sensitivity** — the "Detection Sensitivity" slider maps to
  the SFace cosine threshold (0.25–0.45); changes persist.
- **Friendly dashboard** — sidebar navigation, one-click Start/Stop,
  clear status banner, Dark/Light theme, and tooltips throughout.
- **System tray + start/stop** — minimize the app to the tray, start/stop
  the duty-cycled monitor from the Monitor menu. A missing camera no longer
  opens modal error dialogs: the app shows a clear, non-blocking message and
  keeps retrying in the background.
- **Intruder snapshots** — a timestamped frame is saved per intruder
  detection into `snapshots\`.

## Installation

> **Direct installer download:** https://github.com/saadmajeed01/SentinelFace/releases/download/SentinelFace-2.0/SentinelFace_Setup.exe
>
> The `.exe` is a **GitHub Release asset**, not a file stored in this
> repository. URLs containing `/blob/…SentinelFace_Setup.exe` will 404 —
> always use the `/releases/download/…` link above or the Releases page.

### Option 1 — Installer (recommended)

The easiest path:

1. Download the installer from the
   [SentinelFace-2.0 release page](https://github.com/saadmajeed01/SentinelFace/releases/tag/SentinelFace-2.0)
   (`SentinelFace_Setup.exe`, ~292 MB, unsigned — see [Troubleshooting](#troubleshooting)).
2. Run `SentinelFace_Setup.exe`.

   * **No admin needed** for the per-user default (`%LOCALAPPDATA%\SentinelFace`).
   * **Requirements:** Windows 10/11 (x64), ~600 MB free disk space, and an
     internet connection for the initial model download — *not* required for
     the installer itself.
   * During the first run, the models (~38 MB) are downloaded automatically
     if they are missing from `models\`.

   Optional task (unchecked by default): **"Start the SentinelFace monitor
   automatically at login"** — adds `SentinelFace.lnk` to the Startup folder,
   launching the hidden monitor (`SentinelFace.exe --monitor`).

3. Launch **SentinelFace** from the Start Menu.

The bundled `SentinelFace.exe` is fully self-contained: Python, OpenCV, the
face models (YuNet + SFace), ffmpeg (via `imageio-ffmpeg`) and PortAudio are
all packaged in — nothing is installed system-wide. The installer copies the
app, both ONNX models and the README, so the complete software is ready to
run without a separate prerequisite install.

**Permissions:** the per-user install writes only to `%LOCALAPPDATA%` and
needs no administrator rights. Windows may prompt you (SmartScreen) the
first time the *unsigned* installer runs — click **More info → Run anyway**.
When the app first opens the camera or microphone, Windows may show the
standard *Privacy & security* consent prompt — allow access for desktop
apps so enrollment and recording work. If you want to install for all
users instead, run `SentinelFace_Setup.exe /ALLUSERS` from an elevated
terminal.

### Option 2 — From source

```powershell
pip install -r requirements.txt
python main.py          # modern GUI (enrollment wizard, monitor controls)
python main.py --enroll # wizard only
python main.py --monitor  # hidden duty-cycled monitor
```

Models are auto-downloaded to `%LOCALAPPDATA%\SentinelFace\models` on first
run when missing.

## Usage

### First run

1. **Enrollment** — the wizard asks how many faces to enroll (1–50), then for
   each person: guided pose/expression steps, samples captured at each step.
   All embeddings are saved to `owner.npz` automatically.
2. **Monitor start/stop** — use **Monitor → Start Monitor** (or the tray) to
   begin duty-cycled sampling; **Stop Monitor** releases the camera.
3. **Settings** — sensitivity, timing, auto-start, alerts, and **Appearance**
   (Dark or Light theme — switches the whole GUI instantly).

### Managing faces (at any time)

Menu → **Enrollment → Manage / Remove Faces**:

- lists every enrolled face with a thumbnail, name and sample count;
- **Add New Face** — opens the enrollment wizard, merging with existing data;
- **Remove Selected** — removes one face (confirm dialog);
- **Remove All** — wipes the enrollment (confirm dialog);
- **Refresh** — re-reads `owner.npz` from disk;

Changes persist immediately; the monitor picks them up on the next cycle.
Camera or capture errors show a clear message dialog.

### How it decides

1. Every ~5 s the camera opens for 8 frames (LED off between samples).
2. YuNet finds faces; SFace scores each against every enrolled sample
   (cosine, threshold calibrated at enrollment, clamped to 0.25–0.42).
3. A below-threshold face = **stranger** → recording starts.
4. While **any** stranger face is visible the recording continues — even when
   recognized faces are in the same frame. Enrolled faces alone never start
   or sustain a recording.
5. Recording stops only after ~10 s with **no** stranger visible (i.e. only
   recognized faces, or an empty frame).

### Real-time audio + video

Camera frames are written on a fixed wall-clock schedule (20 fps) and the
screen at 10 fps, so the frame count always matches elapsed time — playback
is real time. The microphone is captured in parallel and, at stop, ffmpeg
(bundled via `imageio-ffmpeg`) remuxes each AVI into an MP4 with an AAC
audio track. If audio or ffmpeg is unavailable, the AVI (and a WAV) are kept
instead.

## Windows service (start / stop like any other service)

The installer also places a `SentinelFaceService\` folder (containing
`SentinelFaceService.exe` and its runtime files) in the install folder.
It runs the same monitor engine with **no window and no console**, and can be
controlled from `services.msc`, PowerShell, or the command line:

```powershell
# from an elevated Command Prompt / PowerShell
$svc = "$env:LOCALAPPDATA\SentinelFace\SentinelFaceService\SentinelFaceService.exe"
& $svc install                      # register (manual start)
sc.exe config SentinelFaceMonitor start= auto    # optional: start at boot
sc.exe start  SentinelFaceMonitor
sc.exe stop   SentinelFaceMonitor
sc.exe query  SentinelFaceMonitor
& $svc remove                       # unregister
```

* **Administrator is required** only for `install`, `remove`, and
  `sc.exe config/start/stop` — the service itself runs in the background
  (LocalSystem) and writes recordings to `%LOCALAPPDATA%\SentinelFace`.
* The service uses the privacy-LED duty cycle exactly like the GUI; it never
  opens a window.
* It is built as a small **folder** of files (PyInstaller "onedir"), not a
  single exe — that keeps startup fast enough for the Service Control
  Manager. The installer places it in `SentinelFaceService\`.
* If the camera is not reachable under the default LocalSystem account,
  re-register the service under your own account:
  `& $svc remove` then
  `& $svc install --username "DOMAIN\User" --password "…"` (admin required).
* Activity is logged to `%LOCALAPPDATA%\SentinelFace\guard.log`, and Windows
  Event Viewer → *Application* shows service start/stop and fatal errors.

From source: `pip install -r requirements.txt` (includes `pywin32`), then
`python service.py install`.

## Troubleshooting

- **SmartScreen/Defender warning** — expected for unsigned PyInstaller
  executables; click **More info → Run anyway**. Sign the binary if you want
  it quiet.
- **"No working camera found"** — check *Settings → Privacy & Security →
  Camera → "Let desktop apps access your camera"* is On, and the camera isn't
  already in use by another app. The error text repeats this hint.
- **Audio missing from recordings** — PortAudio (sounddevice) needs access
  to the microphone; check the microphone privacy setting above. A log line
  `audio disabled: ...` appears in `guard.log` when audio is unavailable.
- **Models missing** — `guard.log` gets `downloading <url>` on first run;
  ensure you have internet at least once, or manually copy the two `.onnx`
  files from `models/` into `%LOCALAPPDATA%\SentinelFace\models\`.
- **App not listed in the Startup folder** — enable the optional "Start the
  SentinelFace monitor automatically at login" task during install.
- **Installer/uninstaller issues** — `LOCALAPPDATA\SentinelFace\guard.log`
  and the `is-*.tmp` folders under `LOCALAPPDATA\Temp` hold details.

## Files

Everything lives in `%LOCALAPPDATA%\SentinelFace`:

| Path | Purpose |
|---|---|
| `SentinelFace.exe` (installed app) | frozen, self-contained executable |
| `models\` | face detection + recognition models (YuNet + SFace) |
| `owner.npz` | enrolled face embeddings + threshold (persists across runs) |
| `Recordings\session_*\camera_*.mp4` | webcam + mic (H.264 + AAC) |
| `Recordings\session_*\screen_*.mp4` | screen + mic (H.264 + AAC) |
| `snapshots\intruder_*.jpg` | timestamped intruder frames |
| `faces\person_*.png` | thumbnails for the face manager |
| `settings.json` | GUI settings (sensitivity, timing, auto-start) |
| `guard.log` | activity log (works with no console) |
| `guard.pid` | running monitor's PID |

## Development

```powershell
python -m unittest discover -s tests -v   # run the test suite (23 tests)
powershell -ExecutionPolicy Bypass -File .\build.ps1   # rebuild dist\SentinelFace.exe
"C:\Program Files\Inno Setup 7\ISCC.exe" installer\SentinelFace.iss  # build Setup.exe
```

Notes:

- Source runs use `python main.py` — same as the exe, with live models in
  `models/` (auto-downloaded).
- `tests/` uses only stdlib `unittest` (plus Qt offscreen).
- GUI smoke test: `QT_QPA_PLATFORM=offscreen python -c "import main; from PyQt6.QtWidgets import QApplication; app=QApplication([]); from gui.main_window import SentinelFaceApp; w=SentinelFaceApp(); w._refresh_stats(); w.close()"`.

## Building

### The standalone .exe

```powershell
powershell -ExecutionPolicy Bypass -File .\build.ps1
# -> dist\SentinelFace.exe (self-contained, ~166 MB)
```

Manual equivalent:

```powershell
pip install -r requirements.txt pyinstaller
$cv2data = python -c "import cv2, os; print(os.path.join(os.path.dirname(cv2.__file__), 'data'))"
python -m PyInstaller --onefile --noconsole --name SentinelFace `
    --add-data "models;models" --add-data "$cv2data;cv2/data" `
    --collect-all imageio_ffmpeg --collect-all sounddevice `
    main.py
```

### The installer

Requires **Inno Setup 7** (download from <https://jrsoftware.org/isdl.php>).
Then:

```powershell
& "C:\Program Files\Inno Setup 7\ISCC.exe" installer\SentinelFace.iss
# -> installer\Output\SentinelFace_Setup.exe (~292 MB, includes the service)
```

The script installs `dist\SentinelFace.exe`, `models\*.onnx` and
`README.md`, creates the Start Menu entry, optionally a Desktop entry and
the Startup entry, and registers the uninstaller (`unins000.exe`).

## Privacy & legality

This tool records **your own laptop** to catch **other people** using it.
Recording people without their consent can be illegal depending on where and
how the laptop is used (bathrooms, private spaces, two-party consent
jurisdictions, etc.). Know the law where you live before deploying it.

## License

Use responsibly. No warranty.
