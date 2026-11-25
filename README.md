# SentinelFace

A face-aware, duty-cycled security monitor for your own Windows laptop that
records **video + audio together** in real time:

- **Privacy-LED duty cycling** — the camera is *off* (LED dark) most of the
  time; it wakes for a ~1 s sample every 5 s, so the light never sits
  permanently on.
- **Face enrollment** — run the setup wizard once per person: guided
  multi-angle + expression checkpoints. Enrolled faces are **ignored**;
  any unknown face triggers recording.
- **Audio + video recorded together** — microphone, webcam and screen are
  captured simultaneously and muxed into a single **MP4 (H.264 + AAC)** that
  plays back at **normal speed** (never fast-forwarded or slowed).
- **Correct trigger rules** — recording *starts and continues* while any
  unrecognized face is in frame (even if a recognized face is also present),
  and *stops only* when the frame holds exclusively recognized faces (or none).
- **Enrollment persists** — trained faces are stored in
  `%LOCALAPPDATA%\SentinelFace\owner.npz` and reused on every later run. The
  wizard offers **keep / retrain / add new faces** instead of forcing a reset.
- **Auto-start** — a Startup shortcut launches the hidden monitor at every
  login (no window, no console).

## The .exe

```
SentinelFace.exe            # setup wizard: enroll/keep faces, install
                            # auto-start, start the monitor
SentinelFace.exe monitor    # hidden monitor (what the Startup shortcut runs)
```

On first run the wizard downloads the face models (~38 MB), then walks you
through enrollment. On later runs it detects the existing enrollment and
asks what you want to do:

| Key | Action |
|---|---|
| `1` | **keep** – reuse the saved faces, no retraining |
| `2` | **retrain** – replace every enrolled face |
| `3` | **add** – enroll extra people and keep the existing ones |
| `ESC` | cancel |

## Running from source

```powershell
pip install -r requirements.txt
python main.py                # setup wizard
python main.py monitor        # hidden monitor
python enroll.py --people 2   # enrollment only
python enroll.py --people 1 --merge   # add one face to the existing set
python verify_face.py <photo> # self-test: owner vs stranger scoring
```

Models (~38 MB, YuNet + SFace) are downloaded on first run.

## Files

Everything lives in `%LOCALAPPDATA%\SentinelFace`:

| Path | Purpose |
|---|---|
| `models\` | face detection + recognition models |
| `owner.npz` | enrolled face embeddings + threshold (persists across runs) |
| `Recordings\session_*\camera_*.mp4` | webcam + mic (H.264 + AAC) |
| `Recordings\session_*\screen_*.mp4`  | screen + mic (H.264 + AAC) |
| `Recordings\session_*\audio_*.wav`   | kept only if MP4 muxing is unavailable |
| `guard.log` | activity log (works with no console) |
| `guard.pid` | running monitor's PID |

## How it decides

1. Every 5 s the camera opens for 8 frames (LED off between samples).
2. YuNet finds faces; SFace scores each against every enrolled sample
   (cosine, threshold calibrated at enrollment, clamped to 0.25–0.42).
3. A below-threshold face = **stranger** → recording starts (beep + red REC).
4. While **any** stranger face is visible the recording continues — even when
   recognized faces are in the same frame. Enrolled faces alone never start
   or sustain a recording.
5. Recording stops only after 10 s with **no** stranger visible (i.e. only
   recognized faces, or an empty frame).

Because enrolled mode is face-based, a stranger must be **facing the
camera** to be caught (they will be — they have to look at the screen).

## Real-time audio + video

Camera frames are written on a fixed wall-clock schedule (20 fps) and the
screen at 10 fps, so the frame count always matches elapsed time — playback
is real time. The microphone is captured in parallel (44.1 kHz) and, at
stop, ffmpeg (bundled via `imageio-ffmpeg`) remuxes each AVI into an MP4 with
an AAC audio track. If audio or ffmpeg is unavailable, the AVI (and a WAV)
are kept instead.

## Building the .exe

```powershell
powershell -ExecutionPolicy Bypass -File .\build.ps1
```

The script installs the dependencies, then runs PyInstaller to produce a
single self-contained `dist\SentinelFace.exe` (bundles Python, OpenCV, the
face models, ffmpeg and PortAudio — no installation needed on the target
machine). Result: `dist\SentinelFace.exe`.

Manual equivalent:

```powershell
pip install -r requirements.txt pyinstaller
$cv2data = python -c "import cv2, os; print(os.path.join(os.path.dirname(cv2.__file__), 'data'))"
pyinstaller --onefile --noconsole --name SentinelFace `
            --add-data "models;models" `
            --add-data "$cv2data;cv2/data" `
            --collect-all imageio_ffmpeg `
            --collect-all sounddevice `
            main.py
```

> **Antivirus note:** unsigned PyInstaller executables that open a camera
> are frequently flagged by SmartScreen/Defender heuristics. Expect an
> "unrecognized app" prompt; add an exclusion or sign the binary if you
> want it quiet.

## Privacy & legality

This tool records **your own laptop** to catch **other people** using it.
Recording people without their consent can be illegal depending on where
and how the laptop is used (bathrooms, private spaces, two-party consent
jurisdictions, etc.). Know the law where you live before deploying it.

## License

Use responsibly. No warranty.
