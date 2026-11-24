# Laptop Guard

A face-aware, duty-cycled security monitor for your own Windows laptop:

- **Privacy-LED duty cycling** — the camera is *off* (LED dark) most of the
  time; it wakes for a ~1 s sample every 5 s, so the light never sits
  permanently on.
- **Face enrollment** — run the setup wizard once per person: 10 guided
  checkpoints (poses + expressions). Enrolled faces are **ignored**;
  any unknown face starts recording.
- **Simultaneous webcam + screen capture** — timestamped AVI pairs with a
  burned-in `REC` badge and clock, auto-split every 5 minutes.
- **Auto-stop** — recording ends 10 s after the last unknown face disappears.
- **Nothing else can use the camera** — setup denies camera consent for every
  other Store and desktop app (Windows Settings → Privacy → Camera).
- **Starts at login**, hidden (no window, no console).

## The .exe

```
LaptopGuard.exe            # setup wizard: pick 1-4 faces, guided capture,
                           # installs auto-start, starts the monitor
LaptopGuard.exe monitor    # hidden monitor (what the Startup shortcut runs)
```

Every run of the setup wizard **replaces** the previous enrollment with
fresh faces. Re-run it whenever you want to train a different person.

## Running from source

```powershell
pip install -r requirements.txt
python main.py                # setup wizard
python main.py monitor        # hidden monitor
python enroll.py --people 2   # enrollment only
python verify_face.py <photo> # self-test: owner vs stranger scoring
```

Models (~38 MB, YuNet + SFace) are downloaded on first run.

## Files

Everything lives in `%LOCALAPPDATA%\LaptopGuard`:

| Path | Purpose |
|---|---|
| `models\` | face detection + recognition models |
| `owner.npz` | enrolled face embeddings + threshold |
| `Recordings\` | `session_*/camera_*.avi` + `screen_*.avi` |
| `guard.log` | activity log (works with no console) |
| `guard.pid` | running monitor's PID |

## How it decides

1. Every 5 s the camera opens for 8 frames.
2. YuNet finds faces; SFace scores each against every enrolled sample
   (cosine, threshold calibrated at enrollment, clamped to 0.32–0.50).
3. A below-threshold face = stranger → recording starts (beep + red REC).
4. Recording continues while any stranger face is visible; stops 10 s after
   they're gone. Enrolled faces alone never start or sustain a recording.

Because enrolled mode is face-based, a stranger must be **facing the
camera** to be caught (they will be — they have to look at the screen).

## Building the .exe

```powershell
pip install pyinstaller
$cv2data = python -c "import cv2, os; print(os.path.join(os.path.dirname(cv2.__file__), 'data'))"
pyinstaller --onefile --noconsole --name LaptopGuard `
            --add-data "models;models" `
            --add-data "$cv2data;cv2/data" main.py
```

Result: `dist\LaptopGuard.exe` (single file, bundles Python, OpenCV and
the face models — no installation needed on the target machine).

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
