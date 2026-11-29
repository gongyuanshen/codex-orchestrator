"""Launch the shared daemon through local WMI, outside a client's short-lived Job."""
from __future__ import annotations

import os
import subprocess

import pythoncom
import win32api
import win32con
import win32event
import win32process
from win32com.client import GetObject


class WindowsDaemonProcess:
    """Owned process handle; PID reuse cannot change poll/wait/termination targets."""

    def __init__(self, pid: int, args: list[str]):
        self.pid = pid
        self.args = args
        # PyHANDLE closes on release; retaining it also preserves the process identity after exit.
        self._handle = win32api.OpenProcess(
            win32con.SYNCHRONIZE | win32con.PROCESS_QUERY_LIMITED_INFORMATION | win32con.PROCESS_TERMINATE,
            False, pid,
        )

    def poll(self) -> int | None:
        if win32event.WaitForSingleObject(self._handle, 0) == win32con.WAIT_TIMEOUT:
            return None
        return win32process.GetExitCodeProcess(self._handle)

    def wait(self, timeout: float | None = None) -> int:
        milliseconds = win32event.INFINITE if timeout is None else max(0, int(timeout * 1000))
        if win32event.WaitForSingleObject(self._handle, milliseconds) == win32con.WAIT_TIMEOUT:
            raise subprocess.TimeoutExpired(self.args, timeout)
        return win32process.GetExitCodeProcess(self._handle)

    def terminate(self) -> None:
        win32api.TerminateProcess(self._handle, 1)

    kill = terminate


_BOOTSTRAP_CODE = (
    "import os,sys,runpy,traceback\n"
    "_d=os.environ['TRI_ORCH_DATA_DIR']\n"
    "_bp=os.path.join(_d,'daemon-bootstrap.log')\n"
    "_dl=os.path.join(_d,'daemon.log')\n"
    "sys.stdin=open(os.devnull)\n"
    "_bf=open(_bp,'a+',encoding='utf-8')\n"
    "_bf.seek(0,os.SEEK_END)\n"
    "_pos=_bf.tell()\n"
    "sys.stdout=sys.stderr=_bf\n"
    "try:\n"
    "    runpy.run_module('orchestrator.daemon',run_name='__main__')\n"
    "except SystemExit as _e:\n"
    "    _bf.flush()\n"
    "    if _e.code not in (None,0):\n"
    "        try:\n"
    "            _bf.seek(_pos)\n"
    "            _txt=_bf.read(65536)\n"
    "            if _txt:\n"
    "                with open(_dl,'a',encoding='utf-8') as _f: _f.write(_txt)\n"
    "        except OSError:\n"
    "            pass\n"
    "    raise\n"
    "except BaseException:\n"
    "    _tb=traceback.format_exc()\n"
    "    _bf.write(_tb)\n"
    "    _bf.flush()\n"
    "    try:\n"
    "        _bf.seek(_pos)\n"
    "        _txt=_bf.read(65536)\n"
    "        with open(_dl,'a',encoding='utf-8') as _f: _f.write(_txt or _tb)\n"
    "    except OSError:\n"
    "        pass\n"
    "    sys.exit(1)\n"
)


def spawn_daemon(command: list[str], environment: dict[str, str]) -> WindowsDaemonProcess:
    # Redirect bootstrap stdout/stderr to daemon-bootstrap.log so daemon.log is never held open
    # across RotatingFileHandler rollovers (WinError 32); startup failures mirror briefly to daemon.log.
    bootstrap = f"exec({_BOOTSTRAP_CODE!r})"
    args = [command[0], "-c", bootstrap, *command[3:]]
    # Strip caller's Git/venv env vars from the shared daemon environment (case-insensitive on Windows).
    _strip_keys_upper = {'GIT_DIR', 'GIT_WORK_TREE', 'GIT_INDEX_FILE', 'VIRTUAL_ENV'}
    cleaned_env = {k: v for k, v in environment.items() if k.upper() not in _strip_keys_upper}
    # Use data_dir as CWD instead of caller's cwd to prevent directory handle locks.
    daemon_cwd = cleaned_env.get('TRI_ORCH_DATA_DIR') or os.getcwd()
    os.makedirs(daemon_cwd, exist_ok=True)
    pythoncom.CoInitializeEx(pythoncom.COINIT_APARTMENTTHREADED)
    service = startup = process = inputs = output = None
    try:
        service = GetObject(r"winmgmts:{impersonationLevel=impersonate}!\\.\root\cimv2")
        startup = service.Get("Win32_ProcessStartup").SpawnInstance_()
        startup.ShowWindow = 0
        # BREAKAWAY releases the WMI provider's quota job, not the calling SDK's job.
        startup.CreateFlags = (subprocess.CREATE_NO_WINDOW | subprocess.CREATE_BREAKAWAY_FROM_JOB
                               | 0x00000400)  # CREATE_UNICODE_ENVIRONMENT
        startup.EnvironmentVariables = [f"{key}={value}" for key, value in cleaned_env.items()]
        process = service.Get("Win32_Process")
        inputs = process.Methods_("Create").InParameters.SpawnInstance_()
        inputs.CommandLine = subprocess.list2cmdline(args)
        inputs.CurrentDirectory = daemon_cwd
        inputs.ProcessStartupInformation = startup
        output = process.ExecMethod_("Create", inputs)
        if output.ReturnValue != 0:
            raise OSError(f"Local WMI daemon creation failed: Win32_Process.Create return={output.ReturnValue}")
        return WindowsDaemonProcess(int(output.ProcessId), args)
    finally:
        # Release all apartment-bound proxies before tearing down that apartment.
        output = inputs = process = startup = service = None
        pythoncom.CoUninitialize()
