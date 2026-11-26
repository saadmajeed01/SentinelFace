#!/usr/bin/env python
r"""
SentinelFace Windows service — runs the continuous unknown-face monitor headlessly.

Install / control (from an elevated Command Prompt):

    SentinelFaceService.exe install     # register the service (locks the DACL)
    sc start SentinelFaceMonitor        # start it
    sc stop  SentinelFaceMonitor        # stop it (Administrators only)
    sc query SentinelFaceMonitor        # check status
    SentinelFaceService.exe remove      # unregister it

Security hardening:
  * The service DACL is restricted to SYSTEM + Administrators at install
    time (SERVICE_SDDL), so a standard user cannot stop, reconfigure or
    disable monitoring - stopping requires elevation.
  * Start/stop/stop-failure events go to the audit log (tamper evidence):
    monitoring cannot be switched off silently.

The service uses the same guard.py engine as the GUI: no window, no console,
camera on while monitoring, recordings in %LOCALAPPDATA%\SentinelFace.
"""

import os
import subprocess
import sys
import traceback

try:
    import servicemanager
    import win32event
    import win32service
    import win32serviceutil
except ImportError as exc:  # helpful message on non-Windows / missing pywin32
    raise SystemExit(
        "SentinelFace service requires Windows and pywin32 "
        "(pip install pywin32): " + str(exc))

if not getattr(sys, "frozen", False):
    # Some pywin32 builds make GetServiceClassString import win32timezone,
    # which is absent in other builds. Supply a simple equivalent so
    # `python service.py install|remove` works on both. Frozen builds use
    # pywin32's own path resolution and are left untouched.
    def _source_service_class_string(cls, argv=None):
        return "service." + cls.__name__
    win32serviceutil.GetServiceClassString = _source_service_class_string

import config  # noqa: F401  (creates the app data directories)
import guard
import security

# Service DACL: SYSTEM + Builtin Administrators only (full control).
# Deliberately grants NOTHING to Interactive Users (IU), Authenticated
# Users (AU), Builtin Users (BU) or World (WD): a standard user cannot
# even query, start or stop the monitor, so monitoring cannot be disabled
# without elevation (stopping requires Administrators rights).
SERVICE_SDDL = (
    "D:(A;;CCDCLCSWRPDTLOCRSDRCWDWO;;;SY)"
    "(A;;CCDCLCSWRPDTLOCRSDRCWDWO;;;BA)"
)

# Registration metadata (must match SentinelFaceService below).
SERVICE_NAME = "SentinelFaceMonitor"
SERVICE_DISPLAY_NAME = "SentinelFace Monitor"
SERVICE_DESCRIPTION = (
    "SentinelFace continuous unknown-face monitor "
    "(camera remains on while monitoring)"
)
SERVICE_START_TYPES = ("manual", "auto", "delayed")
DEFAULT_START_TYPE = "auto"
_SC_START = {"manual": "demand", "auto": "auto", "delayed": "delayed-auto"}


def sc_start_value(startup):
    """Map a friendly startup type to the value expected by `sc create`."""
    key = str(startup).lower()
    if key not in _SC_START:
        raise ValueError(f"unsupported service startup type: {startup}")
    return _SC_START[key]


def service_cli_args(startup=DEFAULT_START_TYPE):
    """Arguments for pywin32's `HandleCommandLine` installer."""
    return ["--startup", sc_start_value(startup)]


def install_service(startup=DEFAULT_START_TYPE, bin_path=None):
    """Register the service with sc.exe and lock its DACL.

    Works with the frozen `SentinelFaceService.exe` as well as
    `python service.py`. Requires elevation.
    """
    name = SERVICE_NAME
    exe = bin_path or sys.executable
    args = [exe] if getattr(sys, "frozen", False) else [exe, __file__]
    cmd = ["sc", "create", name, "start=", sc_start_value(startup),
           "binPath=", subprocess.list2cmdline(args)]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        if r.returncode != 0:
            security.audit("service_install_failed",
                           detail=(r.stderr or r.stdout or "")[:160])
            return False
        desc = subprocess.run(
            ["sc", "description", name, SERVICE_DESCRIPTION],
            capture_output=True, text=True, timeout=30)
        if desc.returncode != 0:
            security.audit("service_description_failed",
                           detail=(desc.stderr or desc.stdout or "")[:160])
        return lock_service_dacl(name)
    except Exception as exc:
        security.audit("service_install_failed", detail=str(exc)[:160])
        return False


def lock_service_dacl(name=None, sddl=SERVICE_SDDL):
    """Restrict the service DACL to SYSTEM + Administrators.

    Returns True on success. Requires elevation (the installer runs
    elevated). Failures are audited rather than silently ignored.
    """
    name = name or SentinelFaceService._svc_name_
    try:
        r = subprocess.run(["sc", "sdset", name, sddl],
                           capture_output=True, text=True, timeout=30)
        ok = r.returncode == 0
        if not ok:
            logging_error = (r.stderr or r.stdout or "").strip()[:160]
            security.audit("service_dacl_failed", detail=logging_error)
        return ok
    except Exception as exc:
        security.audit("service_dacl_failed", detail=str(exc)[:160])
        return False


def is_elevated():
    """True when the current process holds administrator rights."""
    if os.name != "nt":
        return False
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


class SentinelFaceService(win32serviceutil.ServiceFramework):
    _svc_name_ = SERVICE_NAME
    _svc_display_name_ = SERVICE_DISPLAY_NAME
    _svc_description_ = SERVICE_DESCRIPTION

    def __init__(self, args):
        win32serviceutil.ServiceFramework.__init__(self, args)
        self.stop_event = win32event.CreateEvent(None, 0, 0, None)

    def SvcDoRun(self):
        self.ReportServiceStatus(win32service.SERVICE_START_PENDING)
        servicemanager.LogMsg(
            servicemanager.EVENTLOG_INFORMATION_TYPE,
            servicemanager.PYS_SERVICE_STARTED,
            (self._svc_name_, "starting"),
        )
        self.ReportServiceStatus(win32service.SERVICE_RUNNING)

        def is_stopped():
            return win32event.WaitForSingleObject(
                self.stop_event, 0) == win32event.WAIT_OBJECT_0

        security.audit("service_start")
        try:
            # Same engine as `python guard.py --no-preview`, with a stop
            # callback so the Service Control Manager can shut us down.
            guard.main(["--no-preview", "--no-beep"], stop_check=is_stopped)
        except Exception:
            security.audit("service_error")
            servicemanager.LogErrorMsg(traceback.format_exc())
        finally:
            security.audit("service_stop")
            servicemanager.LogMsg(
                servicemanager.EVENTLOG_INFORMATION_TYPE,
                servicemanager.PYS_SERVICE_STOPPED,
                (self._svc_name_, "stopped"),
            )

    def SvcStop(self):
        # The SCM only delivers SvcStop to callers allowed by the service
        # DACL (SYSTEM/Administrators) - audit it so a stop is never silent.
        security.audit("service_stop_requested")
        self.ReportServiceStatus(win32service.SERVICE_STOP_PENDING)
        win32event.SetEvent(self.stop_event)


def main():
    if len(sys.argv) == 1:
        # Started by the Service Control Manager.
        servicemanager.Initialize()
        servicemanager.PrepareToHostSingle(SentinelFaceService)
        servicemanager.StartServiceCtrlDispatcher()
    else:
        cmd = (sys.argv[1] or "").lower()
        if cmd in ("install", "start") and not is_elevated():
            # fail closed: refuse to (re)configure without elevation
            print("administrator rights are required to install/start "
                  "the SentinelFace service")
            security.audit("service_admin_required", command=cmd)
            raise SystemExit(5)
        if cmd == "install":
            # Register via sc.exe with an explicit, configurable startup type
            # (Manual / Automatic / Automatic delayed), then lock the DACL.
            startup = DEFAULT_START_TYPE
            for i, arg in enumerate(sys.argv[2:], start=2):
                if arg.lower() == "--startup" and i + 1 < len(sys.argv):
                    startup = sys.argv[i + 1]
            if not install_service(startup=startup):
                print("service registration failed - see audit log")
                raise SystemExit(6)
            security.audit("service_dacl_locked")
            print(f"service registered: {SERVICE_DISPLAY_NAME} "
                  f"(startup={sc_start_value(startup)})")
            return 0
        win32serviceutil.HandleCommandLine(SentinelFaceService)


if __name__ == "__main__":
    main()
