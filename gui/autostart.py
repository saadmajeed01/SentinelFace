"""Create/remove the per-user Startup shortcut for the hidden monitor."""

import sys
from pathlib import Path

NAME = "SentinelFace.lnk"
PYTHONW = "pythonw.exe"


def shortcut_path():
    try:
        base = Path.home() / "AppData" / "Roaming" / "Microsoft" / "Windows" \
            / "Start Menu" / "Programs" / "Startup"
    except Exception:
        return None
    return base / NAME


def _target():
    """Return (executable, arguments, working_directory)."""
    if getattr(sys, "frozen", False):
        exe = Path(sys.executable).resolve()
        return str(exe), "--monitor", str(exe.parent)
    pythonw = Path(sys.executable).with_name(PYTHONW)
    if not pythonw.exists():
        pythonw = Path(sys.executable)
    script = Path(__file__).resolve().parent.parent / "main.py"
    return str(pythonw), f'"{script}" --monitor', str(script.parent)


def apply(enabled):
    """Enable or disable auto-start. Returns (ok, message)."""
    if enabled and sys.platform != "win32":
        return False, "Automatic login startup is supported on Windows only."
    path = shortcut_path()
    if path is None:
        return False, "Could not locate the Startup folder."
    try:
        if not enabled:
            path.unlink(missing_ok=True)
            path.with_suffix(".cmd").unlink(missing_ok=True)
            return True, "Auto-start disabled."
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            from win32com.client import Dispatch
            shell = Dispatch("WScript.Shell")
            link = shell.CreateShortCut(str(path))
            exe, args, workdir = _target()
            link.Targetpath = exe
            link.Arguments = args
            link.WorkingDirectory = workdir
            icon = Path(__file__).resolve().parent / "icon.ico"
            if icon.exists():
                link.IconLocation = str(icon)
            link.Description = "SentinelFace hidden monitor"
            link.save()
            path.with_suffix(".cmd").unlink(missing_ok=True)
        except Exception:
            # Fallback: a .cmd file in Startup (works without pywin32)
            cmd = path.with_suffix(".cmd")
            exe, args, workdir = _target()
            cmd.write_text(f'@echo off\ncd /d "{workdir}"\n'
                           f'start "" "{exe}" {args}\n', encoding="utf-8")
        return True, "Auto-start enabled."
    except Exception as e:
        return False, f"Could not update auto-start: {e}"
