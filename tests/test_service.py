from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import pywintypes
import win32event
import win32security

from kidsroom import service


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.patches = [
            patch.object(service.win32ts, "WTSQueryUserToken"),
            patch.object(service.win32security, "GetTokenInformation"),
            patch.object(service.win32profile, "CreateEnvironmentBlock"),
            patch.object(service.win32process, "CreateProcessAsUser"),
            patch.object(service.servicemanager, "LogInfoMsg"),
        ]
        self.token, self.info, self.env, self.create, self.log = [p.start() for p in self.patches]
        self.sid = win32security.ConvertStringSidToSid("S-1-5-21-1-2-3-1001")
        self.info.return_value = (self.sid, 0)

    def tearDown(self):
        for patcher in reversed(self.patches):
            patcher.stop()

    def test_never_launches_for_different_windows_account(self):
        self.assertIsNone(service.launch_agent(1, "S-1-5-21-1-2-3-1002", "pythonw.exe"))
        self.create.assert_not_called()
        self.token.return_value.Close.assert_called_once()

    def test_launches_in_interactive_desktop_using_child_token(self):
        process, thread = MagicMock(), MagicMock()
        self.create.return_value = process, thread, 123, 456
        python = r"C:\Program Files\Kidsroom\runtime\Scripts\pythonw.exe"
        result = service.launch_agent(1, "S-1-5-21-1-2-3-1001", python)
        self.assertIs(result, process)
        args = self.create.call_args.args
        self.assertEqual(args[0], self.token.return_value)
        self.assertEqual(args[1], python)
        self.assertIn("-I -m kidsroom", args[2])
        self.assertEqual(args[-1].lpDesktop, "winsta0\\default")
        thread.Close.assert_called_once()
        self.token.return_value.Close.assert_called_once()

    def test_token_closed_when_process_creation_fails(self):
        self.create.side_effect = OSError("test launch error")
        with self.assertRaises(OSError):
            service.launch_agent(1, "S-1-5-21-1-2-3-1001", "pythonw.exe")
        self.token.return_value.Close.assert_called_once()

    def test_bundled_agent_launches_exe_without_python_module_arguments(self):
        executable = r"C:\Program Files\Kidsroom\Kidsroom.exe"
        self.create.return_value = MagicMock(), MagicMock(), 123, 456
        service.launch_agent(1, "S-1-5-21-1-2-3-1001", executable)
        args = self.create.call_args.args
        self.assertEqual(args[2], f'"{executable}"')
        self.assertEqual(args[-2], str(Path(executable).parent))

    def test_frozen_configuration_records_gui_not_service_executable(self):
        self.info.return_value = (self.sid, 0)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            gui = root / "Kidsroom.exe"
            gui.touch()
            with patch.object(service.sys, "frozen", True, create=True), \
                    patch.object(service.sys, "executable", str(root / "KidsroomService.exe")), \
                    patch.object(service.win32security, "LookupAccountName",
                                 return_value=(self.sid, "COMPUTER", win32security.SidTypeUser)), \
                    patch.object(service.winreg, "CreateKeyEx"), \
                    patch.object(service.winreg, "SetValueEx") as write, \
                    patch("builtins.print"):
                service.configure_account("COMPUTER\\child")
            self.assertEqual(write.call_args_list[-1].args[-1], str(gui))

    def test_service_relaunches_exited_gui_on_next_poll(self):
        instance = object.__new__(service.KidsroomService)
        instance.stop_event = object()
        first, second = MagicMock(), MagicMock()
        polls = 0

        def wait(handle, timeout):
            nonlocal polls
            if handle is instance.stop_event:
                polls += 1
                return win32event.WAIT_TIMEOUT if polls <= 2 else win32event.WAIT_OBJECT_0
            self.assertIs(handle, first)
            return win32event.WAIT_OBJECT_0

        with patch.object(service, "read_configuration", return_value=("child-sid", "pythonw.exe")), \
                patch.object(service.win32ts, "WTSGetActiveConsoleSessionId", return_value=1), \
                patch.object(service, "launch_agent", side_effect=[first, second]) as launch, \
                patch.object(service.win32event, "WaitForSingleObject", side_effect=wait):
            instance.SvcDoRun()
        self.assertEqual(launch.call_count, 2)
        first.Close.assert_called_once()
        second.Close.assert_called_once()


class ServiceControlCommandTests(unittest.TestCase):
    """The elevated helper verbs the parent GUI runs."""

    def setUp(self):
        self.state = patch.object(service.service_control, "state", return_value=None)
        self.state.start()
        self.addCleanup(self.state.stop)

    def test_install_registers_auto_start_and_configures_the_child_account(self):
        with tempfile.TemporaryDirectory() as directory:
            gui = Path(directory) / "Kidsroom.exe"
            service_executable = Path(directory) / "KidsroomService.exe"
            gui.touch()
            with patch.object(service.sys, "frozen", True, create=True), \
                    patch.object(service.sys, "executable", str(service_executable)), \
                    patch.object(service, "agent_executable", return_value=gui), \
                    patch.object(service, "configure_account") as configure, \
                    patch.object(service.win32serviceutil, "InstallService") as install:
                service.install_service("TENMAY\\hocsinh")
        configure.assert_called_once_with("TENMAY\\hocsinh")
        options = install.call_args.kwargs
        self.assertEqual(options["startType"], service.win32service.SERVICE_AUTO_START)
        self.assertEqual(options["displayName"], "Kidsroom Learning Companion")
        self.assertEqual(options["exeName"], str(service_executable))
        self.assertIn("host", options["exeArgs"])

    def test_install_refuses_to_replace_an_existing_service(self):
        with patch.object(service.service_control, "state", return_value="stopped"), \
                patch.object(service.win32serviceutil, "InstallService") as install:
            with self.assertRaises(RuntimeError):
                service.install_service("TENMAY\\hocsinh")
        install.assert_not_called()

    def test_install_removes_the_service_when_configuration_fails(self):
        gui = MagicMock()
        gui.is_file.return_value = True
        with patch.object(service, "agent_executable", return_value=gui), \
                patch.object(service.win32serviceutil, "InstallService"), \
                patch.object(service, "configure_account",
                             side_effect=OSError("cannot configure")), \
                patch.object(service.win32serviceutil, "RemoveService") as remove:
            with self.assertRaises(OSError):
                service.install_service("TENMAY\\hocsinh")
        remove.assert_called_once_with(service.SERVICE_NAME)

    def test_install_requires_the_configured_gui_executable(self):
        with patch.object(service, "agent_executable",
                          return_value=Path(r"C:\Missing\Kidsroom.exe")), \
                patch.object(service.win32serviceutil, "InstallService") as install:
            with self.assertRaises(FileNotFoundError):
                service.install_service("TENMAY\\hocsinh")
        install.assert_not_called()

    def test_remove_stops_then_unregisters_the_service(self):
        states = iter(["running", "running", "stopped", None])
        with patch.object(service.service_control, "state",
                          side_effect=lambda: next(states)), \
                patch.object(service.win32serviceutil, "StopService") as stop, \
                patch.object(service.win32serviceutil, "RemoveService") as remove:
            service.remove_service()
        stop.assert_called_once_with(service.SERVICE_NAME)
        remove.assert_called_once_with(service.SERVICE_NAME)

    def test_remove_tolerates_an_already_stopped_service(self):
        states = iter(["stopped", "stopped", "stopped", None])
        with patch.object(service.service_control, "state",
                          side_effect=lambda: next(states)), \
                patch.object(service.win32serviceutil, "StopService",
                             side_effect=pywintypes.error(1062, "StopService", "inactive")), \
                patch.object(service.win32serviceutil, "RemoveService") as remove:
            service.remove_service()
        remove.assert_called_once_with(service.SERVICE_NAME)

    def test_start_fails_when_the_service_never_runs(self):
        states = iter(["stopped", "stopped"])
        with patch.object(service.service_control, "state",
                          side_effect=lambda: next(states)), \
                patch.object(service.win32serviceutil, "StartService") as start:
            with self.assertRaises(RuntimeError):
                service.start_service()
        start.assert_called_once_with(service.SERVICE_NAME)

    def test_start_and_stop_do_nothing_when_already_in_that_state(self):
        with patch.object(service.service_control, "state", return_value="running"), \
                patch.object(service.win32serviceutil, "StartService") as start, \
                patch.object(service.win32serviceutil, "StopService") as stop:
            service.start_service()
        start.assert_not_called()
        stop.assert_not_called()
        with patch.object(service.service_control, "state", return_value="stopped"), \
                patch.object(service.win32serviceutil, "StopService") as stop:
            service.stop_service()
        stop.assert_not_called()

    def test_control_command_reports_success_and_failure_through_the_exit_code(self):
        with patch.object(service, "install_service") as install, \
                patch("builtins.print") as message:
            self.assertEqual(service.run_control_command(["setup", "TENMAY\\hocsinh"]), 0)
        install.assert_called_once_with("TENMAY\\hocsinh")
        self.assertEqual(message.call_args.args[0], "OK")

        with patch.object(service, "start_service",
                          side_effect=RuntimeError("not configured")), \
                patch("builtins.print") as message:
            self.assertEqual(service.run_control_command(["start"]), 1)
        self.assertIn("not configured", message.call_args.args[0])

        with patch("builtins.print"):
            self.assertEqual(service.run_control_command(["setup"]), 2)

    def test_control_command_routes_remove_and_stop(self):
        for action in ("remove", "stop"):
            with self.subTest(action=action), \
                    patch.object(service, f"{action}_service") as run, \
                    patch("builtins.print"):
                self.assertEqual(service.run_control_command([action]), 0)
            run.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
