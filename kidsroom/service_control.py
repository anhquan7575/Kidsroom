"""Administrator-assisted control of the Kidsroom Windows service.

The GUI runs with the child's rights and must never hold Administrator rights
itself, so every state change is handed to one short-lived elevated helper
process; Windows asks the parent for consent through UAC. This module builds
that helper command line, starts it, and then watches the Service Control
Manager until the requested state is visible. Watching the service (instead of
trusting the helper) is what makes a cancelled UAC prompt or a service that
fails to start visible to the parent.

This module must stay importable without Qt: the SCM host imports it too.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
import sys
import time

import pywintypes
import win32api
import win32con
import win32security
import win32service


LOG = logging.getLogger(__name__)

SERVICE_NAME = "Kidsroom"
ERROR_SERVICE_DOES_NOT_EXIST = 1060
ERROR_SERVICE_MARKED_FOR_DELETE = 1072
POLL_SECONDS = 0.25

#: SCM numeric state -> short name used by this module and the GUI.
STATES = {
    win32service.SERVICE_STOPPED: "stopped",
    win32service.SERVICE_START_PENDING: "starting",
    win32service.SERVICE_STOP_PENDING: "stopping",
    win32service.SERVICE_RUNNING: "running",
    win32service.SERVICE_CONTINUE_PENDING: "resuming",
    win32service.SERVICE_PAUSE_PENDING: "pausing",
    win32service.SERVICE_PAUSED: "paused",
}

DESCRIPTIONS = {
    None: "chưa cài đặt",
    "stopped": "đã dừng",
    "starting": "đang khởi động",
    "stopping": "đang dừng",
    "running": "đang chạy",
    "resuming": "đang tiếp tục",
    "pausing": "đang tạm dừng",
    "paused": "tạm dừng",
    "unknown": "không xác định",
}

#: Action name -> Vietnamese label used in messages.
LABELS = {
    "install": "cài đặt service",
    "remove": "gỡ service",
    "start": "khởi động service",
    "stop": "dừng service",
}

#: Action name -> seconds to wait for UAC and for the SCM to settle.
TIMEOUTS = {"install": 180.0, "remove": 180.0, "start": 120.0, "stop": 120.0}

#: The SCM states an action is done in.
DONE_IN = {
    "install": ("stopped", "running"),
    "remove": (None,),
    "start": ("running",),
    "stop": ("stopped", None),
}


def state() -> str | None:
    """Return the current SCM state name, or None when it is not installed."""
    manager = win32service.OpenSCManager(None, None, win32service.SC_MANAGER_CONNECT)
    try:
        try:
            service = win32service.OpenService(
                manager, SERVICE_NAME, win32service.SERVICE_QUERY_STATUS
            )
        except pywintypes.error as error:
            if error.winerror in (ERROR_SERVICE_DOES_NOT_EXIST, ERROR_SERVICE_MARKED_FOR_DELETE):
                return None
            raise
        try:
            current = win32service.QueryServiceStatus(service)[1]
        finally:
            win32service.CloseServiceHandle(service)
    finally:
        win32service.CloseServiceHandle(manager)
    return STATES.get(current, "unknown")


def describe(current: str | None) -> str:
    """Return a Vietnamese description of a state name."""
    return DESCRIPTIONS.get(current, str(current))


def done(action: str, current: str | None) -> bool:
    """True when ``current`` is a state the requested action finishes in."""
    return current in DONE_IN[action]


def host_executable() -> Path:
    """Return the executable that can run the service helper commands."""
    executable = Path(sys.executable)
    if getattr(sys, "frozen", False):
        return executable.with_name("KidsroomService.exe")
    if executable.name.casefold() == "pythonw.exe":
        return executable.with_name("python.exe")
    return executable


def arguments(action: str, account: str = "") -> str:
    """Return the helper command line for one GUI action."""
    if action == "install":
        account = account.strip()
        if not account:
            raise ValueError("Cần tài khoản Windows của trẻ để cài đặt service.")
        command = f'setup "{account}"'
    elif action in {"remove", "start", "stop"}:
        command = action
    else:
        raise ValueError(f"Thao tác service không hợp lệ: {action}")
    if getattr(sys, "frozen", False):
        return command
    return f"-I -m kidsroom.service {command}"


def launch(action: str, account: str = "", *, sleep=time.sleep) -> bool:
    """Ask Windows for Administrator rights and wait for the action to land.

    Returns True when the service reached the state the action asks for.
    Raises FileNotFoundError when the helper executable is missing and
    OSError when Windows cannot start it, for example because the parent
    cancelled the UAC prompt.
    """
    executable = host_executable()
    if not executable.is_file():
        raise FileNotFoundError(
            f"Không tìm thấy chương trình điều khiển service: {executable}"
        )
    result = win32api.ShellExecute(
        0, "runas", str(executable), arguments(action, account),
        str(executable.parent), win32con.SW_SHOWNORMAL,
    )
    if result <= 32:
        raise OSError(
            f"Windows không mở được yêu cầu quyền quản trị (mã lỗi {result})."
        )
    deadline = time.monotonic() + TIMEOUTS[action]
    failure = None
    while True:
        try:
            if done(action, state()):
                return True
        except pywintypes.error as error:
            failure = error
        if time.monotonic() >= deadline:
            if failure is not None:
                LOG.warning("Reading the service state failed: %s", failure)
            return False
        sleep(POLL_SECONDS)


def validate_account(account: str) -> str:
    """Return the given name of an existing Windows user account."""
    account = account.strip()
    if not account:
        raise ValueError('Hãy nhập tài khoản Windows của trẻ, ví dụ TENMAY\\hocsinh.')
    try:
        _, _, account_type = win32security.LookupAccountName(None, account)
    except pywintypes.error as error:
        raise ValueError(f"Không tìm thấy tài khoản Windows '{account}'.") from error
    if account_type != win32security.SidTypeUser:
        raise ValueError(f"'{account}' không phải tài khoản người dùng Windows.")
    return account


def default_account() -> str:
    """Return DOMAIN\\user of the account running the GUI, as a prefill."""
    domain = os.environ.get("USERDOMAIN", "").strip()
    user = os.environ.get("USERNAME", "").strip()
    return f"{domain}\\{user}" if domain and user else user


def protected_location() -> bool:
    """True when the running bundle sits where a child cannot modify it."""
    folder = Path(sys.executable).resolve().parent
    for variable in ("ProgramFiles", "ProgramFiles(x86)", "ProgramData", "SystemRoot"):
        root = os.environ.get(variable, "").strip()
        if not root:
            continue
        try:
            folder.relative_to(Path(root).resolve())
        except (ValueError, OSError):
            continue
        return True
    return False
