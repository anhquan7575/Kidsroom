import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, call, patch

import pywintypes
import win32security
import win32service

from kidsroom import service_control


def windows_error(code, message="test error"):
    return pywintypes.error(code, "Service", message)


class ServiceControlTests(unittest.TestCase):
    def helper_executable(self) -> Path:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        executable = Path(directory.name) / "KidsroomService.exe"
        executable.touch()
        return executable

    def test_reports_missing_service_as_not_installed(self):
        for code in (service_control.ERROR_SERVICE_DOES_NOT_EXIST,
                     service_control.ERROR_SERVICE_MARKED_FOR_DELETE):
            with self.subTest(code=code), \
                    patch.object(service_control.win32service, "OpenSCManager",
                                 return_value=MagicMock()), \
                    patch.object(service_control.win32service, "OpenService",
                                 side_effect=windows_error(code)), \
                    patch.object(service_control.win32service, "CloseServiceHandle"):
                self.assertIsNone(service_control.state())

    def test_propagates_unexpected_scm_errors(self):
        with patch.object(service_control.win32service, "OpenSCManager",
                          return_value=MagicMock()), \
                patch.object(service_control.win32service, "OpenService",
                             side_effect=windows_error(5, "Access is denied")), \
                patch.object(service_control.win32service, "CloseServiceHandle"):
            with self.assertRaises(pywintypes.error):
                service_control.state()

    def test_maps_scm_status_names_and_closes_handles(self):
        manager, service = MagicMock(), MagicMock()
        with patch.object(service_control.win32service, "OpenSCManager",
                          return_value=manager), \
                patch.object(service_control.win32service, "OpenService",
                             return_value=service), \
                patch.object(service_control.win32service, "CloseServiceHandle") as close, \
                patch.object(service_control.win32service, "QueryServiceStatus",
                             return_value=(0, win32service.SERVICE_RUNNING, 0, 0, 0, 0, 0)):
            self.assertEqual(service_control.state(), "running")
        self.assertEqual(close.call_args_list, [call(service), call(manager)])

    def test_describes_every_state_in_vietnamese(self):
        self.assertEqual(service_control.describe(None), "chưa cài đặt")
        self.assertEqual(service_control.describe("running"), "đang chạy")
        self.assertEqual(service_control.describe("stopped"), "đã dừng")
        self.assertEqual(service_control.describe("unknown"), "không xác định")
        for state in service_control.DESCRIPTIONS:
            self.assertEqual(service_control.describe(state),
                             service_control.DESCRIPTIONS[state])

    def test_each_action_is_done_in_its_own_states(self):
        self.assertTrue(service_control.done("install", "stopped"))
        self.assertFalse(service_control.done("install", None))
        self.assertTrue(service_control.done("remove", None))
        self.assertTrue(service_control.done("start", "running"))
        self.assertFalse(service_control.done("start", "starting"))
        self.assertTrue(service_control.done("stop", "stopped"))

    def test_helper_arguments_use_the_bundled_service_executable(self):
        with patch.object(sys, "frozen", True, create=True), \
                patch.object(sys, "executable",
                             r"C:\Program Files\Kidsroom\Kidsroom.exe"):
            self.assertEqual(
                service_control.host_executable(),
                Path(r"C:\Program Files\Kidsroom\KidsroomService.exe"),
            )
            self.assertEqual(
                service_control.arguments("install", r"TENMAY\hocsinh"),
                'setup "TENMAY\\hocsinh"',
            )
            self.assertEqual(service_control.arguments("start"), "start")

    def test_helper_arguments_run_the_module_when_not_frozen(self):
        with tempfile.TemporaryDirectory() as directory:
            pythonw = Path(directory) / "pythonw.exe"
            pythonw.touch()
            with patch.object(sys, "executable", str(pythonw)):
                self.assertEqual(service_control.host_executable(),
                                 Path(directory) / "python.exe")
                self.assertEqual(service_control.arguments("remove"),
                                 "-I -m kidsroom.service remove")

    def test_install_requires_a_child_account(self):
        with self.assertRaises(ValueError):
            service_control.arguments("install", "  ")

    def test_rejects_unknown_action(self):
        with self.assertRaises(ValueError):
            service_control.arguments("explode")

    def test_launch_reports_missing_helper(self):
        with patch.object(service_control, "host_executable",
                          return_value=Path(r"C:\nowhere\KidsroomService.exe")):
            with self.assertRaises(FileNotFoundError):
                service_control.launch("start")

    def test_launch_reports_refused_elevation(self):
        with patch.object(service_control, "host_executable",
                          return_value=self.helper_executable()), \
                patch.object(service_control.win32api, "ShellExecute", return_value=5):
            with self.assertRaises(OSError) as raised:
                service_control.launch("stop")
        self.assertIn("5", str(raised.exception))

    def test_launch_asks_windows_for_administrator_rights(self):
        executable = self.helper_executable()
        with patch.object(service_control, "host_executable", return_value=executable), \
                patch.object(service_control.win32api, "ShellExecute",
                             return_value=42) as run, \
                patch.object(service_control, "state", return_value="stopped"):
            self.assertTrue(service_control.launch("stop"))
        arguments = run.call_args.args
        self.assertEqual(arguments[1], "runas")
        self.assertEqual(arguments[2], str(executable))
        self.assertEqual(arguments[3], "-I -m kidsroom.service stop")

    def test_launch_waits_for_the_service_to_reach_the_requested_state(self):
        states = iter(["stopped", "starting", "running"])
        with patch.object(service_control, "host_executable",
                          return_value=self.helper_executable()), \
                patch.object(service_control.win32api, "ShellExecute", return_value=42), \
                patch.object(service_control, "state", side_effect=lambda: next(states)), \
                patch.object(service_control.time, "sleep") as sleep:
            self.assertTrue(service_control.launch("start", sleep=sleep))
        self.assertEqual(sleep.call_count, 2)

    def test_launch_gives_up_when_the_service_never_changes(self):
        clock = {"now": 0.0}

        def sleep(seconds):
            clock["now"] += seconds

        with patch.object(service_control, "host_executable",
                          return_value=self.helper_executable()), \
                patch.object(service_control.win32api, "ShellExecute", return_value=42), \
                patch.object(service_control, "state", return_value="stopped"), \
                patch.object(service_control.time, "monotonic",
                             side_effect=lambda: clock["now"]):
            self.assertFalse(service_control.launch("start", sleep=sleep))

    def test_validate_account_normalizes_and_rejects_unknown_names(self):
        sid = win32security.ConvertStringSidToSid("S-1-5-21-1-2-3-1001")
        with patch.object(service_control.win32security, "LookupAccountName",
                          return_value=(sid, "TENMAY", win32security.SidTypeUser)):
            self.assertEqual(service_control.validate_account("  TENMAY\\hocsinh "),
                             "TENMAY\\hocsinh")
        with patch.object(service_control.win32security, "LookupAccountName",
                          side_effect=windows_error(1332, "No mapping")):
            with self.assertRaises(ValueError):
                service_control.validate_account("TENMAY\\missing")
        with patch.object(service_control.win32security, "LookupAccountName",
                          return_value=(sid, "TENMAY", win32security.SidTypeGroup)):
            with self.assertRaises(ValueError):
                service_control.validate_account("TENMAY\\group")
        with self.assertRaises(ValueError):
            service_control.validate_account("   ")

    def test_default_account_uses_the_running_profile(self):
        with patch.dict(service_control.os.environ,
                        {"USERDOMAIN": "TENMAY", "USERNAME": "hocsinh"}, clear=False):
            self.assertEqual(service_control.default_account(), "TENMAY\\hocsinh")
        with patch.dict(service_control.os.environ,
                        {"USERDOMAIN": "", "USERNAME": ""}, clear=False):
            self.assertEqual(service_control.default_account(), "")

    def test_protected_location_compares_with_program_files(self):
        with patch.object(sys, "executable",
                          r"C:\Program Files\Kidsroom\Kidsroom.exe"), \
                patch.dict(service_control.os.environ,
                           {"ProgramFiles": r"C:\Program Files"}, clear=False):
            self.assertTrue(service_control.protected_location())
        with patch.object(sys, "executable", r"D:\Downloads\Kidsroom\Kidsroom.exe"), \
                patch.dict(service_control.os.environ,
                           {"ProgramFiles": r"C:\Program Files"}, clear=False):
            self.assertFalse(service_control.protected_location())


if __name__ == "__main__":
    unittest.main()
