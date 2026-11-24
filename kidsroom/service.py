"""Windows SCM entry point. This module must remain importable without Qt."""

from __future__ import annotations

import logging
from pathlib import Path
import subprocess
import sys
import time

import pywintypes
import servicemanager
import win32con
import win32event
import win32process
import win32profile
import win32security
import win32service
import win32serviceutil
import win32ts
import winreg

from kidsroom import service_control
from kidsroom.service_control import SERVICE_NAME


REGISTRY_PATH = rf"SYSTEM\CurrentControlSet\Services\{SERVICE_NAME}\Parameters"
CLASS_STRING = "kidsroom.service.KidsroomService"
ERROR_SERVICE_NOT_ACTIVE = 1062
#: How long one helper action waits for the SCM before reporting a failure.
ACTION_TIMEOUT = 15.0


def agent_executable() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).with_name("Kidsroom.exe")
    return Path(sys.executable).with_name("pythonw.exe")


def read_configuration() -> tuple[str, str]:
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, REGISTRY_PATH) as key:
        sid = winreg.QueryValueEx(key, "ChildSid")[0]
        python = winreg.QueryValueEx(key, "AgentPython")[0]
    if not Path(python).is_file():
        raise FileNotFoundError(f"Agent interpreter not found: {python}")
    return sid, python


def configure_account(username: str):
    if not username.strip():
        raise ValueError("Specify a child Windows account, e.g. COMPUTER\\child.")
    sid, _, account_type = win32security.LookupAccountName(None, username)
    if account_type != win32security.SidTypeUser:
        raise ValueError("The configured principal must be a Windows user account.")
    pythonw = agent_executable()
    if not pythonw.is_file():
        raise FileNotFoundError(pythonw)
    # This HKLM configuration is writable only by administrators, never by the GUI.
    with winreg.CreateKeyEx(winreg.HKEY_LOCAL_MACHINE, REGISTRY_PATH, 0,
                           winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, "ChildSid", 0, winreg.REG_SZ,
                         win32security.ConvertSidToStringSid(sid))
        winreg.SetValueEx(key, "AgentPython", 0, winreg.REG_SZ, str(pythonw))
    print(f"Configured child account: {username}")


def launch_agent(session_id: int, expected_sid: str, python: str):
    token = win32ts.WTSQueryUserToken(session_id)
    try:
        sid, _ = win32security.GetTokenInformation(token, win32security.TokenUser)
        if win32security.ConvertSidToStringSid(sid) != expected_sid:
            return None
        startup = win32process.STARTUPINFO()
        startup.lpDesktop = "winsta0\\default"
        environment = win32profile.CreateEnvironmentBlock(token, False)
        arguments = [python]
        if Path(python).name.casefold() != "kidsroom.exe":
            arguments.extend(["-I", "-m", "kidsroom"])
        command = subprocess.list2cmdline(arguments)
        process, thread, pid, _ = win32process.CreateProcessAsUser(
            token, python, command, None, None, False,
            win32con.CREATE_UNICODE_ENVIRONMENT,
            environment, str(Path(python).parent), startup,
        )
        thread.Close()
        servicemanager.LogInfoMsg(f"Kidsroom: started GUI pid={pid}, session={session_id}")
        return process
    finally:
        token.Close()


class KidsroomService(win32serviceutil.ServiceFramework):
    _svc_name_ = SERVICE_NAME
    _svc_display_name_ = "Kidsroom Learning Companion"
    _svc_description_ = "Starts the learning screen in the configured child account; no UI in session 0."
    _exe_name_ = sys.executable
    _exe_args_ = "host" if getattr(sys, "frozen", False) else "-I -m kidsroom.service host"

    def __init__(self, args):
        super().__init__(args)
        self.stop_event = win32event.CreateEvent(None, 0, 0, None)

    def SvcStop(self):
        self.ReportServiceStatus(win32service.SERVICE_STOP_PENDING)
        win32event.SetEvent(self.stop_event)

    def SvcDoRun(self):
        processes = {}
        previous_error = None
        try:
            child_sid, python = read_configuration()
            servicemanager.LogInfoMsg("Kidsroom service started.")
            while win32event.WaitForSingleObject(self.stop_event, 2000) == win32event.WAIT_TIMEOUT:
                for session_id, process in list(processes.items()):
                    if win32event.WaitForSingleObject(process, 0) != win32event.WAIT_TIMEOUT:
                        process.Close()
                        del processes[session_id]
                try:
                    session = win32ts.WTSGetActiveConsoleSessionId()
                    if session != 0xFFFFFFFF and session not in processes:
                        process = launch_agent(session, child_sid, python)
                        if process is not None:
                            processes[session] = process
                    previous_error = None
                except pywintypes.error as error:
                    message = str(error)
                    if message != previous_error:
                        servicemanager.LogErrorMsg(f"Kidsroom session launch: {message}")
                    previous_error = message
        except Exception:
            servicemanager.LogErrorMsg("Kidsroom service failed:\n" + logging.Formatter().formatException(
                sys.exc_info()
            ))
            raise
        finally:
            for process in processes.values():
                process.Close()
            servicemanager.LogInfoMsg("Kidsroom service stopped; GUI processes were not terminated.")


def wait_for(state, timeout: float = ACTION_TIMEOUT) -> bool:
    """Poll the SCM until ``state`` is visible; False when it never arrived."""
    deadline = time.monotonic() + timeout
    while True:
        current = service_control.state()
        if current == state:
            return True
        if current in {"stopped", None} and state not in {"stopped", None}:
            return False
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.25)


def install_service(child_account: str) -> None:
    """Register the service for automatic start and bind the child account.

    Only the elevated helper runs this. A failure must leave the machine the way
    it was, so an installation that cannot be configured is removed again.
    """
    agent = agent_executable()
    if not agent.is_file():
        raise FileNotFoundError(f"Không tìm thấy giao diện Kidsroom: {agent}")
    current = service_control.state()
    if current is not None:
        raise RuntimeError(
            f"Service {SERVICE_NAME} đã tồn tại ({service_control.describe(current)}). "
            "Hãy gỡ service trước khi cài lại."
        )
    win32serviceutil.InstallService(
        pythonClassString=CLASS_STRING,
        serviceName=SERVICE_NAME,
        displayName=KidsroomService._svc_display_name_,
        startType=win32service.SERVICE_AUTO_START,
        exeName=sys.executable,
        exeArgs=KidsroomService._exe_args_,
        description=KidsroomService._svc_description_,
    )
    try:
        configure_account(child_account)
    except Exception:
        # Never leave a service behind that can never start, but keep the
        # original error: it is what the parent needs to read.
        try:
            win32serviceutil.RemoveService(SERVICE_NAME)
        except pywintypes.error as cleanup_error:
            print(f"Không gỡ lại được service: {cleanup_error}", file=sys.stderr)
        raise


def remove_service() -> None:
    """Stop and unregister the service; the program files and data stay."""
    if service_control.state() is None:
        raise RuntimeError(f"Service {SERVICE_NAME} chưa được cài đặt.")
    try:
        win32serviceutil.StopService(SERVICE_NAME)
    except pywintypes.error as error:
        if error.winerror != ERROR_SERVICE_NOT_ACTIVE:
            raise
    if not wait_for("stopped"):
        raise RuntimeError(
            f"Service {SERVICE_NAME} chưa dừng được nên chưa gỡ. Hãy thử lại sau."
        )
    win32serviceutil.RemoveService(SERVICE_NAME)
    if not wait_for(None):
        raise RuntimeError(f"Windows chưa gỡ xong service {SERVICE_NAME}. Hãy thử lại sau.")


def start_service() -> None:
    """Start the service; it opens the GUI in the child's console session."""
    current = service_control.state()
    if current is None:
        raise RuntimeError(f"Service {SERVICE_NAME} chưa được cài đặt.")
    if current == "running":
        return
    win32serviceutil.StartService(SERVICE_NAME)
    if not wait_for("running"):
        raise RuntimeError(
            "Service không khởi động được. Kiểm tra Event Viewer → Windows Logs → "
            "Application, và cài lại service nếu chưa cấu hình tài khoản trẻ."
        )


def stop_service() -> None:
    """Stop the service; the GUI processes it started keep running."""
    current = service_control.state()
    if current is None:
        raise RuntimeError(f"Service {SERVICE_NAME} chưa được cài đặt.")
    if current == "stopped":
        return
    win32serviceutil.StopService(SERVICE_NAME)
    if not wait_for("stopped"):
        raise RuntimeError(f"Service {SERVICE_NAME} chưa dừng được. Hãy thử lại sau.")


def run_control_command(arguments: list[str]) -> int:
    """Run one service action requested by the parent GUI.

    The GUI cannot read this console window, so every outcome is one short line
    plus a non-zero exit code.
    """
    action = arguments[0]
    expected = 2 if action == "setup" else 1
    if len(arguments) != expected:
        print(f"Lệnh {action} cần {expected - 1} tham số. Xem README.md.", file=sys.stderr)
        return 2
    try:
        if action == "setup":
            install_service(arguments[1])
        elif action == "remove":
            remove_service()
        elif action == "start":
            start_service()
        else:
            stop_service()
    except Exception as error:
        print(f"{type(error).__name__}: {error}", file=sys.stderr)
        return 1
    print("OK")
    return 0


def main():
    if len(sys.argv) == 2 and sys.argv[1] == "host":
        servicemanager.Initialize()
        servicemanager.PrepareToHostSingle(KidsroomService)
        servicemanager.StartServiceCtrlDispatcher()
    elif len(sys.argv) >= 2 and sys.argv[1] == "configure":
        if len(sys.argv) != 3:
            raise SystemExit('Usage: python -m kidsroom.service configure "COMPUTER\\child"')
        configure_account(sys.argv[2])
    elif len(sys.argv) >= 2 and sys.argv[1] in {"setup", "remove", "start", "stop"}:
        raise SystemExit(run_control_command(sys.argv[1:]))
    else:
        raise SystemExit(win32serviceutil.HandleCommandLine(
            KidsroomService, serviceClassString=CLASS_STRING
        ))


if __name__ == "__main__":
    main()
