# SentinelFace

Local, face-aware security monitoring for **Windows 10/11 x64**. Trusted
people are excluded; confirmed unknown faces create an event, a snapshot,
and a local camera/screen/microphone recording (when devices are available).
There is no cloud backend or biometric upload.

## Download the Windows application — no Python required

The redesigned Windows executable is available in the verified CI build:

**[Download sentinelface-build.zip](https://github.com/saadmajeed01/SentinelFace/actions/runs/45803674242/artifacts/15107464533)**

1. Sign in to GitHub if prompted and download the artifact (about 310 MB).
2. Close any old SentinelFace app or monitoring service using the camera.
3. Extract the ZIP, then double-click **SentinelFace.exe** at its top level.
   Do not open SentinelFaceService.exe for normal desktop use.
4. Use **Manage Faces → Add Face**, then **Dashboard → Start monitoring**.

This is a portable Windows build, not an installer: launch this extracted
executable rather than an older Start Menu shortcut. Python and the verified
face models are bundled. The executable is unsigned; only use artifacts
from this repository and validate them according to your security policy.
The artifact expires on **2027-02-24**. If the link has expired, use the
[Actions page](https://github.com/saadmajeed01/SentinelFace/actions/workflows/ci.yml)
to find a newer successful build and its `sentinelface-build` artifact.

The previously published **SentinelFace-2.0 installer predates this redesign**.
Downloading that old installer will not install these changes.

> **Behavior change:** monitoring is now continuous. The camera and its LED
> remain on until you stop monitoring. The former five-second camera duty
> cycle, body-triggered alerts, synthetic enrollment poses, and duplicate
> “Enroll Faces” navigation have been removed.
>
> This source revision is not an update to an already-published installer.
> Build from this checkout to obtain these changes. See [AUDIT.md](AUDIT.md)
> for implementation evidence and outstanding hardware/release gates.

## Run from source

Use a supported Python (3.11–3.13), a webcam, and Windows desktop camera
permission. The runtime is a **PyQt6 desktop application**, not a web app.

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python main.py
```

Models are loaded only when starting monitoring or camera enrollment.
Missing models are downloaded from the official allowlisted OpenCV source,
with bounded connection waits and pinned SHA-256 verification. For offline
use, provision the verified models in advance:

```powershell
python installer/fetch_models.py models
```

The same pins are checked at packaging time and before runtime loading.
Missing or invalid face models prevent monitoring from starting; the app
never silently switches to body detection or claims an unexamined feed is clear.

Linux can run the offscreen tests and desktop UI smoke tests. Actual
biometric saving remains **Windows-only** because production encryption
requires DPAPI; there is deliberately no plaintext fallback.

## Everyday use

### Dashboard

- **Start monitoring** opens the camera continuously. The status changes to
  Monitoring only after models and camera are ready.
- A brief unknown detection does not alert. A confirmed unknown creates one
  event and starts recording; a continuously visible track does not alert
  on every frame. Recent activity is bounded to 100 entries in the UI.
- **Stop monitoring** cooperatively releases the camera and finalizes files.
  The interface remains responsive while recording finalization completes.
- **Recordings** opens the local recording folder.
- The live activity bar is a heuristic detection score, **not a calibrated
  probability of identity or accuracy**.
- Closing the window hides it only when a system tray is available. Use
  tray **Quit** to shut down. Without a tray, closing exits safely.
- Keyboard: `Ctrl+S` starts; `Ctrl+Shift+S` stops.

### Manage Faces — the only enrollment location

1. Choose **Add Face** and consent to local biometric storage.
2. Optionally enter a name. Start the camera and keep **one person** visible.
3. Follow the forward/slight-left/slight-right prompts. Capture uses real
   YuNet landmarks and SFace alignment, never artificial poses or landmarks.
4. The preview shows the relevant face crop when detected, or the actual
   camera view when no single face is available. There are no sample faces
   or decorative preview collections.
5. Quality checks require a sufficiently large, well-lit, sharp face with
   detector confidence at least 0.9. After 24 accepted samples, inspect the
   preview and choose **Save face**.

Add, rename, or remove people here (up to 50). Removing a person preserves
other people's IDs, names and thumbnails. Changes update in-memory matching
and encrypted storage. Opening Manage Faces stops monitoring first so
camera capture, enrollment and erasure cannot race within the GUI.
**Restart monitoring explicitly after editing.**

Corrupt enrollment is not silently overwritten. Restore the original file,
or explicitly use Remove All to reset unreadable enrollment. Erase All Data
also removes local recordings and snapshots after two confirmations.

### Settings

Choose a camera index, recognition threshold, audio/desktop alerts, recording
stale timeout, login startup and System/Light/Dark theme. Values persist
atomically; write failures are shown rather than reported as success.

The SFace cosine threshold ranges from 0.25 to 0.45 (default 0.34).
**Higher means a stricter identity match**: fewer unknown people accepted as
trusted, but potentially more trusted people rejected. Lower thresholds
accept more faces as trusted. Validate with your actual people, camera,
lighting and angles; there is no universal error-free threshold.

## Monitoring design

`monitoring.MonitorEngine` is shared by the Qt worker, command line and
Windows service. `guard.py` provides verified inference and media primitives.

- Analysis is capped at **8 Hz**, with one YuNet pass (long side at most 960
  pixels) and normalized SFace cosine comparisons against enrolled samples.
- Boxes **and all five landmark pairs** are transformed back to the original
  image before alignment. Every face is independently classified, including
  mixed known/unknown frames.
- Event candidates require detection confidence >= 0.85, at least a 32-pixel
  face, and **3 consecutive unknown observations**.
- One-to-one spatial IoU tracks retain identity across short missed
  detections for **3 seconds**. Tracks alert once while continuously visible.
- A **20-second scene-event cooldown** groups simultaneous arrivals and
  suppresses rapid lost-track/re-entry duplicates. A distinct new arrival
  during this cooldown can therefore be delayed. After an absence and the
  cooldown, an unknown can legitimately create a new event.
- Recording ends after the configured interval with no confirmed unknown
  (default 10 seconds). Known faces never start or sustain it.
- One snapshot is saved per event, not per analyzed frame.
- Camera disconnects trigger a five-second reconnect delay. Inference errors
  stop monitoring with an explicit error. Screen capture is lazy; a missing
  desktop does not prevent camera recording.
- Storage is checked during recording; monitoring stops with an explicit error
  below 64 MiB free rather than silently continuing on a full disk.
- Camera, screen, microphone and video-writer resources are closed on exit
  and on partial setup failures. GUI stop is asynchronous; quitting waits
  for the worker rather than forcibly terminating it.

Spatial tracking is not persistent biometric identification of unknown
people. Long occlusions, fast crossings and re-entry can create new tracks.
Severe occlusion/lighting may prevent detection. SFace is **not a liveness or
anti-photo-spoof model**; this application is not a substitute for a lock
screen, access-control system, or certified surveillance product.

## Recordings and privacy

Data resides under `%LOCALAPPDATA%\SentinelFace`:

| Path | Contents |
|---|---|
| `owner.npz` | Per-sample SFace embeddings and labels, DPAPI-encrypted for the Windows account |
| `faces/` | Cropped enrollment thumbnails (ACL-protected, not encrypted) |
| `snapshots/` | One timestamped event JPEG |
| `Recordings/session_…/` | Camera and screen AVI streams; WAV when microphone is available; MP4 outputs when mux succeeds |
| `settings.json` | Validated preferences |
| `audit.log`, `guard.log`, `state.json` | Local lifecycle/diagnostic information |

Camera and screen recordings are separate streams, sharing microphone audio
when muxed. Video writers are paced to real time; ffmpeg failure retains the
original AVI/WAV files. The in-memory microphone buffer is capped at 15 minutes;
silent padding prevents shorter/capped audio from truncating longer video.
Media is not automatically deleted: monitor disk space and delete sessions
as appropriate. Media and thumbnails have Windows user/SYSTEM ACLs but are
not encrypted. Use full-disk encryption where appropriate.

**Starting monitoring permits automatic recording of screen contents and
microphone audio during unknown-face events.** Obtain all legally required
consents and monitor only equipment you are authorized to use. See
[PRIVACY.md](PRIVACY.md).

## CLI and Windows service

```powershell
python main.py --monitor            # background UI/tray monitor
python guard.py --no-preview        # shared headless engine
python guard.py --duration 60 --no-beep
python enroll.py --name Alice       # same consent-based Add Face dialog
```

Optional Windows service (elevated terminal):

```powershell
python service.py install
sc start SentinelFaceMonitor
sc query SentinelFaceMonitor
sc stop SentinelFaceMonitor
python service.py remove
```

Check registration in `services.msc`. The service DACL allows SYSTEM and
Administrators only. Service and interactive GUI must **not compete for the
same camera**. A service running as LocalSystem has different profile paths
and DPAPI keys than your interactive account: it does not automatically
inherit that account's enrolled identities. Session 0 generally cannot
capture the interactive desktop. Use login startup for normal per-user use;
validate account/device/session permissions before deploying the service.

## Test and build

```powershell
$env:QT_QPA_PLATFORM = "offscreen"
python -m unittest discover -s tests -v
python -m pip check
python -m pip install ruff pyinstaller
ruff check --select F --exclude tests .
python installer/fetch_models.py models
python -m PyInstaller --noconfirm SentinelFace.spec
```

Tests use temporary personal-data directories and mocked camera/model
observations. On Windows encryption tests exercise real DPAPI. On Linux,
`tests/support.py` installs an explicit **test-only** authenticated adapter;
application code never imports it. CI retains Windows tests/scans/builds and
adds Ubuntu Python 3.11/3.13 regression checks.

The spec permits a development build without models; a release must bundle
verified models and complete the Windows/hardware gates in [GONOGO.md](GONOGO.md).
Use `build.ps1` for Windows packaging. Do not treat offscreen tests as proof
of real-world recognition accuracy or Windows installer readiness.
