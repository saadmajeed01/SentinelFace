#!/usr/bin/env python
r"""
SentinelFace Windows service — runs the duty-cycled monitor headlessly.

Install / control (from an elevated Command Prompt):

    SentinelFaceService.exe install     # register the service
    sc start SentinelFaceMonitor        # start it
    sc stop  SentinelFaceMonitor        # stop it
    sc query SentinelFaceMonitor        # check status
    SentinelFaceService.exe remove      # unregister it

The service uses the same guard.py engine as the GUI: no window, no console,
camera off between samples, recordings in %LOCALAPPDATA%\SentinelFace.
"""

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


class SentinelFaceService(win32serviceutil.ServiceFramework):
    _svc_name_ = "SentinelFaceMonitor"
    _svc_display_name_ = "SentinelFace Monitor"
    _svc_description_ = (
        "SentinelFace face-aware duty-cycled monitor "
        "(hidden, camera LED off between samples)"
    )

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

        try:
            # Same engine as `python guard.py --no-preview`, with a stop
            # callback so the Service Control Manager can shut us down.
            guard.main(["--no-preview", "--no-beep"], stop_check=is_stopped)
        except Exception:
            servicemanager.LogErrorMsg(traceback.format_exc())
        finally:
            servicemanager.LogMsg(
                servicemanager.EVENTLOG_INFORMATION_TYPE,
                servicemanager.PYS_SERVICE_STOPPED,
                (self._svc_name_, "stopped"),
            )

    def SvcStop(self):
        self.ReportServiceStatus(win32service.SERVICE_STOP_PENDING)
        win32event.SetEvent(self.stop_event)


def main():
    if len(sys.argv) == 1:
        # Started by the Service Control Manager.
        servicemanager.Initialize()
        servicemanager.PrepareToHostSingle(SentinelFaceService)
        servicemanager.StartServiceCtrlDispatcher()
    else:
        # install / start / stop / remove / debug
        win32serviceutil.HandleCommandLine(SentinelFaceService)


if __name__ == "__main__":
    main()
