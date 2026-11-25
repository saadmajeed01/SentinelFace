"""
Laptop Guard setup & launcher - entry point for LaptopGuard.exe.

    LaptopGuard.exe            -> setup wizard: pick how many faces to
                                  enroll, guided pose/expression capture,
                                  install auto-start, start the monitor
    LaptopGuard.exe monitor    -> hidden monitor (what the Startup
                                  shortcut runs at every login)

Dev usage (no packaging needed):
    python main.py              -> same setup wizard
    python main.py monitor      -> hidden monitor
"""

import argparse
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import cv2
import numpy as np

import guard
import enroll

APP_DIR = guard.APP_DIR
FROZEN = getattr(sys, "frozen", False)

# System Python (Microsoft Store) - has camera consent via package identity
SYSTEM_PYTHONW = Path(r"C:\Users\Saad\AppData\Local\Microsoft\WindowsApps\PythonSoftwareFoundation.Python.3.13_qbz5n2kfra8p0\pythonw.exe")

MODEL_URLS = {
    guard.YUNET_NAME:
        "https://media.githubusercontent.com/media/opencv/opencv_zoo/main/"
        "models/face_detection_yunet/face_detection_yunet_2023mar.onnx",
    guard.SFACE_NAME:
        "https://media.githubusercontent.com/media/opencv/opencv_zoo/main/"
        "models/face_recognition_sface/face_recognition_sface_2021dec.onnx",
}


# ---------------------------------------------------------------- models

def _have_models(base):
    try:
        return all((base / n).exists() and (base / n).stat().st_size > 100_000
                   for n in MODEL_URLS)
    except OSError:
        return False


def ensure_models():
    """Models in APP_DIR, else copied from the bundle / legacy install,
    else downloaded (~38 MB). Returns True when models are ready."""
    if _have_models(guard.MODELS_DIR):
        return True

    candidates = []
    if FROZEN:
        candidates.append(Path(getattr(sys, "_MEIPASS", "")) / "models")
    candidates.append(guard.LEGACY_DIR / "models")
    for src in candidates:
        if _have_models(src):
            guard.MODELS_DIR.mkdir(parents=True, exist_ok=True)
            for name in MODEL_URLS:
                shutil.copy2(src / name, guard.MODELS_DIR / name)
            print(f"[setup] models copied from {src}")
            return True

    print("[setup] downloading face models (~38 MB)...")
    guard.MODELS_DIR.mkdir(parents=True, exist_ok=True)

    def progress(blocks, block_size, total, name=[None]):
        if total > 0:
            done = blocks * block_size
            pct = min(100, done * 100 // total)
            print(f"\r[setup] {name[0]}: {pct}%", end="", flush=True)

    try:
        for name, url in MODEL_URLS.items():
            dest = guard.MODELS_DIR / name
            progress.__defaults__ = (name,)
            urllib.request.urlretrieve(url, dest, reporthook=progress)
            print()
        return _have_models(guard.MODELS_DIR)
    except Exception as e:
        print(f"[setup] model download failed: {e}")
        return False


# ------------------------------------------------------------- monitor

def _kill_pid(pid):
    import ctypes
    PROCESS_TERMINATE = 0x0001
    k32 = ctypes.windll.kernel32
    handle = k32.OpenProcess(PROCESS_TERMINATE, False, int(pid))
    if handle:
        k32.TerminateProcess(handle, 0)
        k32.CloseHandle(handle)


def stop_monitor():
    """Stop the running monitor: PID file first, then anything whose
    command line looks like the monitor (covers legacy installs)."""
    try:
        pid = int(guard.PID_FILE.read_text().strip())
        if pid != __import__("os").getpid():
            _kill_pid(pid)
    except Exception:
        pass

    ps = (
        f"$self = {__import__('os').getpid()}; "
        "Get-CimInstance Win32_Process | Where-Object { "
        "$_.ProcessId -ne $self -and $_.CommandLine -and ( "
        "$_.CommandLine -match 'guard\\.py' -or "
        "($_.CommandLine -match 'LaptopGuard' -and $_.CommandLine -match 'monitor') "
        ") } | ForEach-Object { "
        "Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
    )
    subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                   capture_output=True)
    time.sleep(0.7)


def start_monitor():
    # Always use system pythonw.exe (has camera consent via Store package identity)
    if SYSTEM_PYTHONW.exists():
        runner = str(SYSTEM_PYTHONW)
    else:
        # fallback to bundled exe's pythonw (won't have camera consent)
        runner = str(Path(sys.executable).with_name("pythonw.exe"))
    cmd = [runner, str(Path(guard.__file__).resolve()), "--no-preview"]
    return subprocess.Popen(cmd, cwd=str(APP_DIR))


def create_shortcut():
    """Startup-folder shortcut that launches the monitor at every login.
    Uses system pythonw.exe (Store package) which has camera consent.
    """
    if SYSTEM_PYTHONW.exists():
        target = str(SYSTEM_PYTHONW)
    else:
        target = str(Path(sys.executable))
    arguments = f'"{Path(guard.__file__).resolve()}" --no-preview'

    ps1 = APP_DIR / "_mkshortcut.ps1"
    ps1.write_text(
        "$ws = New-Object -ComObject WScript.Shell\n"
        "$startup = [Environment]::GetFolderPath('Startup')\n"
        "$lnk = $ws.CreateShortcut((Join-Path $startup 'LaptopGuard.lnk'))\n"
        f"$lnk.TargetPath = '{target}'\n"
        f"$lnk.Arguments = '{arguments}'\n"
        f"$lnk.WorkingDirectory = '{APP_DIR}'\n"
        "$lnk.Description = 'Laptop Guard - face-aware security monitor'\n"
        "$lnk.Save()\n",
        encoding="utf-8")
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
             "-File", str(ps1)], capture_output=True, text=True)
        if r.returncode != 0:
            print(f"[setup] shortcut creation failed: {r.stderr.strip()}")
            return False
        print("[setup] auto-start shortcut installed (Startup folder)")
        return True
    finally:
        ps1.unlink(missing_ok=True)


# --------------------------------------------------------------- wizard

def choose_people():
    """Fullscreen key menu: how many faces to enroll. None = cancel."""
    while True:
        frame = np.zeros((470, 760, 3), np.uint8)
        lines = [
            ("LAPTOP GUARD SETUP", 60, 1.0, (0, 255, 255), 3),
            ("How many faces should be enrolled?", 120, 0.75,
             (255, 255, 255), 2),
            ("(everyone enrolled is IGNORED by the monitor;", 165, 0.55,
             (180, 180, 180), 1),
            ("everyone else triggers recording)", 195, 0.55,
             (180, 180, 180), 1),
            ("   [ 1 ]   one face", 255, 0.8, (0, 255, 0), 2),
            ("   [ 2 ]   two faces", 295, 0.8, (0, 255, 0), 2),
            ("   [ 3 ]   three faces", 335, 0.8, (0, 255, 0), 2),
            ("   [ 4 ]   four faces", 375, 0.8, (0, 255, 0), 2),
            ("   [ ESC ] cancel", 435, 0.65, (150, 150, 150), 2),
        ]
        for text, y, scale, color, thick in lines:
            cv2.putText(frame, text, (30, y), cv2.FONT_HERSHEY_SIMPLEX,
                        scale, color, thick, cv2.LINE_AA)
        cv2.imshow("Laptop Guard setup", frame)
        key = cv2.waitKey(30) & 0xFF
        if key in (ord("1"), ord("2"), ord("3"), ord("4")):
            cv2.destroyWindow("Laptop Guard setup")
            return int(chr(key))
        if key in (ord("q"), 27):
            cv2.destroyWindow("Laptop Guard setup")
            return None


def choose_existing_menu():
    """Fullscreen key menu shown when an enrollment already exists.

    Returns 'keep', 'retrain', 'add', or None (cancel).
    """
    while True:
        frame = np.zeros((470, 760, 3), np.uint8)
        lines = [
            ("LAPTOP GUARD SETUP", 60, 1.0, (0, 255, 255), 3),
            ("faces are already enrolled", 120, 0.75, (255, 255, 255), 2),
            ("what would you like to do?", 160, 0.6, (180, 180, 180), 1),
            ("   [ 1 ]   keep using them (no retraining)", 240, 0.7,
             (0, 255, 0), 2),
            ("   [ 2 ]   retrain (replace every face)", 290, 0.7,
             (0, 255, 0), 2),
            ("   [ 3 ]   add new faces (keep existing)", 340, 0.7,
             (0, 255, 0), 2),
            ("   [ ESC ] cancel", 435, 0.65, (150, 150, 150), 2),
        ]
        for text, y, scale, color, thick in lines:
            cv2.putText(frame, text, (30, y), cv2.FONT_HERSHEY_SIMPLEX,
                        scale, color, thick, cv2.LINE_AA)
        cv2.imshow("Laptop Guard setup", frame)
        key = cv2.waitKey(30) & 0xFF
        if key == ord("1"):
            cv2.destroyWindow("Laptop Guard setup")
            return "keep"
        if key == ord("2"):
            cv2.destroyWindow("Laptop Guard setup")
            return "retrain"
        if key == ord("3"):
            cv2.destroyWindow("Laptop Guard setup")
            return "add"
        if key in (ord("q"), 27):
            cv2.destroyWindow("Laptop Guard setup")
            return None


def _summary_from(existing):
    """Build a show_result()-compatible summary from load_owner() data."""
    return {
        "people": int(len(np.unique(existing["people"]))),
        "samples": int(len(existing["embeddings"])),
        "threshold": float(existing["threshold"]),
        "path": str(guard.OWNER_PATH),
    }


def show_result(summary):
    frame = np.zeros((400, 760, 3), np.uint8)
    lines = [
        ("SETUP COMPLETE", 70, 1.0, (0, 255, 0), 3),
        (f"{summary['people']} face(s) enrolled  -  "
         f"{summary['samples']} samples", 140, 0.7, (255, 255, 255), 2),
        (f"match threshold: {summary['threshold']:.3f}", 185, 0.65,
         (255, 255, 255), 2),
        ("monitor: running now + starts at every login", 240, 0.65,
         (0, 255, 255), 2),
        (f"recordings: {guard.RECORD_DIR}", 285, 0.55, (180, 180, 180), 1),
        ("re-run this program anytime to enroll different faces", 330, 0.55,
         (180, 180, 180), 1),
        ("press any key to exit", 375, 0.6, (0, 255, 0), 2),
    ]
    for text, y, scale, color, thick in lines:
        cv2.putText(frame, text, (30, y), cv2.FONT_HERSHEY_SIMPLEX,
                    scale, color, thick, cv2.LINE_AA)
    cv2.imshow("Laptop Guard setup", frame)
    cv2.waitKey(0)
    cv2.destroyAllWindows()


def setup():
    print("[setup] starting")
    if not ensure_models():
        print("[setup] models unavailable - cannot continue")
        return 1
    guard._init_detectors()              # (re)load now that models exist

    existing = enroll.load_owner()
    mode = "fresh"
    if existing is not None:
        mode = choose_existing_menu()
        if mode is None:
            print("[setup] cancelled")
            return 0

    if mode == "keep":
        summary = _summary_from(existing)
    else:
        people = choose_people()
        if people is None:
            print("[setup] cancelled")
            return 0
        print(f"[setup] enrolling {people} face(s)...")
        stop_monitor()
        merge = existing if mode == "add" else None
        summary = _enroll(people, merge)
        if summary is None:
            print("[setup] enrollment aborted - restarting previous monitor")
            start_monitor()
            return 1
        # Re-initialize detectors with new owner.npz (new threshold/embeddings)
        guard._init_detectors()

    if mode == "keep":
        stop_monitor()
    create_shortcut()
    start_monitor()
    print(f"[setup] done: {summary}")
    show_result(summary)
    cv2.destroyAllWindows()
    return 0


def _enroll(people, merge):
    """Enroll in-process; if the camera is blocked for this process, retry
    via the system Python (which has camera consent through its package
    identity). Returns a summary dict, or None on failure/abort."""
    try:
        return enroll.run_wizard(people, merge_with=merge)
    except RuntimeError as e:
        print(f"[setup] camera error: {e}")
        if SYSTEM_PYTHONW.exists():
            print("[setup] enrolling via system Python instead...")
            return _enroll_via_system_python(people, merge)
        print("[setup] Fix: Settings > Privacy & security > Camera > "
              "\"Let desktop apps access your camera\" = ON, then log out/in")
        return None


def _enroll_via_system_python(people, merge):
    """Run enroll.py via system pythonw.exe (has camera consent)."""
    cmd = [str(SYSTEM_PYTHONW), str(Path(enroll.__file__).resolve()),
           f"--people={people}"]
    if merge is not None:
        cmd.append("--merge")
    print(f"[setup] launching: {' '.join(cmd)}")
    result = subprocess.run(cmd, cwd=str(APP_DIR))
    if result.returncode != 0:
        print("[setup] enrollment failed or aborted")
        return None
    saved = enroll.load_owner()
    return _summary_from(saved) if saved else None


def monitor(extra_args):
    # When frozen, delegate to system pythonw.exe for camera consent
    if FROZEN and SYSTEM_PYTHONW.exists():
        cmd = [str(SYSTEM_PYTHONW), str(Path(guard.__file__).resolve()), "--no-preview"] + extra_args
        print(f"[main] delegating to system pythonw: {' '.join(cmd)}")
        proc = subprocess.Popen(cmd, cwd=str(APP_DIR))
        ret = proc.wait()
        print(f"[main] system pythonw exited with code {ret}")
        return ret
    # Non-frozen or fallback: run in-process
    if guard.FACE_DET is None and ensure_models():
        guard._init_detectors()
    return guard.main(["--no-preview"] + extra_args)


def cli():
    argv = sys.argv[1:]
    cmd = argv[0] if argv else "setup"
    if cmd == "monitor":
        return monitor(argv[1:])
    if cmd == "setup":
        return setup()
    if cmd in ("-h", "--help", "help"):
        print(__doc__)
        return 0
    print(f"unknown command: {cmd}\n{__doc__}")
    return 2


if __name__ == "__main__":
    try:
        sys.exit(cli())
    except SystemExit:
        raise
    except Exception:
        import logging
        logging.exception("fatal error")
        raise
