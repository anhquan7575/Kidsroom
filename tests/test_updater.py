import io
import json
import tempfile
import unittest
import urllib.error
import zipfile
from pathlib import Path
from unittest.mock import MagicMock, patch

from kidsroom import updater


class _FakeResponse(io.BytesIO):
    def __init__(self, data: bytes, headers: dict | None = None):
        super().__init__(data)
        self.headers = headers or {"Content-Length": str(len(data))}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


class UpdaterTests(unittest.TestCase):
    def test_version_parsing_and_comparison(self):
        self.assertEqual(updater.parse_version("v0.2.0"), (0, 2, 0))
        self.assertEqual(updater.parse_version("1.10.3-beta"), (1, 10, 3))
        self.assertTrue(updater.is_newer_version("v0.2.0", "0.1.0"))
        self.assertTrue(updater.is_newer_version("0.1.1", "0.1.0"))
        self.assertTrue(updater.is_newer_version("1.0", "0.9.9"))
        self.assertFalse(updater.is_newer_version("0.1.0", "0.1.0"))
        self.assertFalse(updater.is_newer_version("0.0.9", "0.1.0"))

    def test_select_release_asset_by_platform(self):
        assets = [
            {"name": "kidsroom-0.2.0-arm64-v8a-debug.apk", "browser_download_url": "https://example.com/app.apk", "size": 2000},
            {"name": "Kidsroom-0.2.0-Windows-x64.zip", "browser_download_url": "https://example.com/win.zip", "size": 5000},
        ]
        win = updater.select_release_asset(assets, "windows")
        self.assertEqual(win["name"], "Kidsroom-0.2.0-Windows-x64.zip")
        android = updater.select_release_asset(assets, "android")
        self.assertEqual(android["name"], "kidsroom-0.2.0-arm64-v8a-debug.apk")

    def test_check_for_update_detects_newer_release(self):
        payload = json.dumps({
            "tag_name": "v0.2.0",
            "name": "Kidsroom 0.2.0",
            "body": "Bổ sung tính năng tự cập nhật.",
            "html_url": "https://github.com/anhquan7575/Kidsroom/releases/tag/v0.2.0",
            "assets": [
                {
                    "name": "Kidsroom-0.2.0-Windows-x64.zip",
                    "browser_download_url": "https://github.com/anhquan7575/Kidsroom/releases/download/v0.2.0/Kidsroom-0.2.0-Windows-x64.zip",
                    "size": 123456,
                }
            ],
        }).encode("utf-8")
        with patch("urllib.request.urlopen", return_value=_FakeResponse(payload)):
            info = updater.check_for_update("0.1.0", "anhquan7575/Kidsroom", platform_name="windows")
        self.assertTrue(info["has_update"])
        self.assertEqual(info["latest_version"], "0.2.0")
        self.assertEqual(info["asset_name"], "Kidsroom-0.2.0-Windows-x64.zip")
        self.assertIn("v0.2.0", info["message"])

    def test_check_for_update_handles_no_releases_404_gracefully(self):
        err = urllib.error.HTTPError("https://api.github.com/...", 404, "Not Found", {}, None)
        with patch("urllib.request.urlopen", side_effect=err):
            info = updater.check_for_update("0.1.0", "anhquan7575/Kidsroom")
        self.assertFalse(info["has_update"])
        self.assertIn("Chưa có bản phát hành", info["message"])

    def test_download_and_safe_extract_zip_and_launch_updater(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            # Build a fake portable zip containing Kidsroom/Kidsroom.exe
            source_zip = root / "remote.zip"
            with zipfile.ZipFile(source_zip, "w") as zf:
                zf.writestr("Kidsroom/Kidsroom.exe", b"new-binary")
                zf.writestr("Kidsroom/README.md", "updated readme")
            zip_bytes = source_zip.read_bytes()

            downloaded_path = root / "updates" / "Kidsroom-0.2.0-Windows-x64.zip"
            progress_events = []
            with patch("urllib.request.urlopen", return_value=_FakeResponse(zip_bytes)):
                saved = updater.download_update_asset(
                    "https://example.com/Kidsroom-0.2.0-Windows-x64.zip",
                    downloaded_path,
                    progress_callback=lambda d, t: progress_events.append((d, t)),
                )
            self.assertEqual(saved, downloaded_path)
            self.assertTrue(downloaded_path.is_file())
            self.assertTrue(progress_events)
            self.assertEqual(progress_events[-1][0], len(zip_bytes))

            install_dir = root / "installed"
            install_dir.mkdir()
            (install_dir / "Kidsroom.exe").write_bytes(b"old-binary")

            with patch("kidsroom.updater.subprocess.Popen") as popen_mock:
                script_path = updater.launch_windows_updater(
                    downloaded_path,
                    root / "updates",
                    install_dir=install_dir,
                    pid=99999,
                )
            self.assertTrue(script_path.is_file())
            script_text = script_path.read_text("utf-8")
            self.assertIn("Kidsroom.exe", script_text)
            self.assertIn("if ($_.Name -ieq 'data') { return }", script_text)
            popen_mock.assert_called_once()

    def test_safe_extract_zip_rejects_path_traversal(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            bad_zip = root / "evil.zip"
            with zipfile.ZipFile(bad_zip, "w") as zf:
                zf.writestr("../escape.txt", "bad")
            with self.assertRaises(ValueError):
                updater.safe_extract_zip(bad_zip, root / "out")


if __name__ == "__main__":
    unittest.main()
