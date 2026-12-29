"""Keep a crashed worker's browser processes owned by the control service."""

import ctypes
import os
import signal
import sys
import threading
import time


def isolate_desktop_input():
    """Leave the shell's command pipe with its one reader, including on older shells."""
    if sys.platform != "win32" or not os.environ.get("CLOUD_NTE_DESKTOP_RUNTIME"):
        return
    from ctypes import wintypes

    # Windows spawn can block during interpreter initialization if the inherited
    # standard input already has a pending ReadFile (CPython issue 34780).
    # The desktop reads fd 0 via the CRT. Change only the Win32 standard handle
    # used for future children, never close or replace the existing descriptor.
    set_handle = ctypes.WinDLL("kernel32", use_last_error=True).SetStdHandle
    set_handle.argtypes = [wintypes.DWORD, wintypes.HANDLE]
    set_handle.restype = wintypes.BOOL
    if not set_handle(-10, None):  # STD_INPUT_HANDLE
        raise ctypes.WinError(ctypes.get_last_error())


def isolated_worker(target, parent_pid, gate, *args):
    if os.name != "nt":
        os.setsid()
        if sys.platform == "linux":
            # The controller may be killed without reaching its lifespan cleanup.
            signal.signal(signal.SIGTERM, lambda *_: os.killpg(os.getpgrp(), signal.SIGKILL))
            libc = ctypes.CDLL(None, use_errno=True)
            if libc.prctl(1, signal.SIGTERM, 0, 0, 0) != 0:
                raise OSError(ctypes.get_errno(), "Cannot set worker parent-death signal")
            if os.getppid() != parent_pid:
                os.killpg(os.getpgrp(), signal.SIGKILL)
        elif sys.platform == "darwin":
            def watch_parent():
                while os.getppid() == parent_pid:
                    time.sleep(0.2)
                os.killpg(os.getpgrp(), signal.SIGKILL)

            threading.Thread(target=watch_parent, daemon=True).start()
    # No browser is launched before the parent attaches the Windows Job Object.
    if not gate.wait(15):
        return
    target(*args)


class ProcessGuard:
    def __init__(self, pid):
        self.pid, self.handle = pid, None
        if os.name == "nt":
            self._attach_windows()

    def _attach_windows(self):
        from ctypes import wintypes as w

        class BasicLimits(ctypes.Structure):
            _fields_ = [
                ("process_time", ctypes.c_int64),
                ("job_time", ctypes.c_int64),
                ("flags", w.DWORD),
                ("min_ws", ctypes.c_size_t),
                ("max_ws", ctypes.c_size_t),
                ("active", w.DWORD),
                ("affinity", ctypes.c_size_t),
                ("priority", w.DWORD),
                ("scheduling", w.DWORD),
            ]

        class ExtendedLimits(ctypes.Structure):
            _fields_ = [
                ("basic", BasicLimits),
                ("io", ctypes.c_uint64 * 6),
                ("process_memory", ctypes.c_size_t),
                ("job_memory", ctypes.c_size_t),
                ("peak_process", ctypes.c_size_t),
                ("peak_job", ctypes.c_size_t),
            ]

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        for name, inputs, output in (
            ("CreateJobObjectW", [ctypes.c_void_p, w.LPCWSTR], w.HANDLE),
            ("SetInformationJobObject", [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD], w.BOOL),
            ("OpenProcess", [w.DWORD, w.BOOL, w.DWORD], w.HANDLE),
            ("AssignProcessToJobObject", [w.HANDLE, w.HANDLE], w.BOOL),
            ("CloseHandle", [w.HANDLE], w.BOOL),
        ):
            function = getattr(kernel, name)
            function.argtypes, function.restype = inputs, output
        self.kernel = kernel
        self.handle = kernel.CreateJobObjectW(None, None)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())
        process = None
        try:
            limits = ExtendedLimits()
            limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            if not kernel.SetInformationJobObject(
                self.handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)
            ):
                raise ctypes.WinError(ctypes.get_last_error())
            process = kernel.OpenProcess(0x0101, False, self.pid)  # SET_QUOTA | TERMINATE
            if not process or not kernel.AssignProcessToJobObject(self.handle, process):
                raise ctypes.WinError(ctypes.get_last_error())
        except BaseException:
            self.close()
            raise
        finally:
            if process:
                kernel.CloseHandle(process)

    def close(self):
        if os.name == "nt":
            if self.handle:
                self.kernel.CloseHandle(self.handle)
                self.handle = None
        elif self.pid:
            try:
                os.killpg(self.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        self.pid = None
