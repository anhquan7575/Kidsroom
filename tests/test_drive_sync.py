import io
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from kidsroom import drive_sync
from kidsroom.core import Store


class _FakeResp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


class DriveSyncTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.parent_store = Store(self.root / "parent.sqlite3")
        self.child_store = Store(self.root / "child.sqlite3")
        self.now = datetime(2026, 12, 6, 12, 0).timestamp()

    def tearDown(self):
        self.parent_store.close()
        self.child_store.close()
        self.temp.cleanup()

    def test_extract_google_drive_file_id_and_normalize(self):
        fid = "1AbCdEfGhIjKlMnOpQrStUvWxYz123456"
        for url in (
            f"https://drive.google.com/file/d/{fid}/view?usp=sharing",
            f"https://drive.google.com/open?id={fid}",
            f"https://drive.google.com/uc?export=download&id={fid}",
            f"https://drive.usercontent.google.com/download?id={fid}&export=download",
        ):
            self.assertEqual(drive_sync.extract_google_drive_file_id(url), fid)
            self.assertEqual(
                drive_sync.normalize_download_url(url),
                f"https://drive.google.com/uc?export=download&id={fid}",
            )
        # Apps Script URL stays intact
        script_url = "https://script.google.com/macros/s/AKfycb12345/exec"
        self.assertEqual(drive_sync.normalize_download_url(script_url), script_url)

    def test_upload_to_local_drive_folder_and_sync_to_child_preserves_child_rewards(self):
        # Parent configures settings, exam, and AI lesson
        self.parent_store.configure({
            "daily_reward_limit": 6,
            "reward_minutes": 20,
            "gemini_api_key": "AIzaParentKey999",
            "ai_target_questions": 8,
        })
        self.parent_store.save_exercise(
            "Đề Cha Mẹ Tạo",
            "Toán 6",
            True,
            20,
            [{"kind": "short", "prompt": "Tính 3+5?", "accepted": ["8"]}],
        )
        self.parent_store.save_ai_lesson(
            "Bài AI Cha Mẹ",
            "Toán lớp 6",
            "Kiến thức trọng tâm",
            True,
            8,
            20,
            [{"kind": "short", "prompt": "Tính 2^3?", "accepted": ["8"], "explanation": "2^3=8"}],
            random_order=False,
        )

        # Child already has an old exam and earned 15 minutes of reward time
        old_ex = self.child_store.save_exercise(
            "Đề Cũ Trên Máy Con",
            "Toán 6",
            True,
            15,
            [{"kind": "short", "prompt": "1+1?", "accepted": ["2"]}],
        )
        self.child_store.submit(old_ex, ["2"], self.now)
        self.assertEqual(self.child_store.reward_time(self.now), 15 * 60)

        # Parent uploads to local Google Drive Desktop folder
        drive_folder = self.root / "GoogleDrive"
        bundle = self.parent_store.export_sync_bundle(include_api_key=True)
        upload_res = drive_sync.upload_sync_bundle_to_drive(bundle, str(drive_folder))
        self.assertEqual(upload_res["mode"], "local_drive")
        sync_file = Path(upload_res["path"])
        self.assertTrue(sync_file.is_file())

        # Child downloads and applies sync bundle
        downloaded = drive_sync.download_sync_bundle(str(sync_file))
        apply_res = self.child_store.apply_sync_bundle(downloaded)
        self.assertTrue(apply_res["updated"])
        self.assertEqual(apply_res["exercises_count"], 1)
        self.assertEqual(apply_res["ai_lessons_count"], 1)

        # Verify child's exams, AI lessons, and settings now match parent's
        child_exams = self.child_store.exercises()
        self.assertEqual([e["title"] for e in child_exams], ["Đề Cha Mẹ Tạo"])
        child_ai = self.child_store.ai_lessons()
        self.assertEqual([l["title"] for l in child_ai], ["Bài AI Cha Mẹ"])
        self.assertFalse(child_ai[0]["random_order"])
        self.assertEqual(child_ai[0]["target_questions"], 8)
        child_settings = self.child_store.settings()
        self.assertEqual(child_settings["daily_reward_limit"], 6)
        self.assertEqual(child_settings["reward_minutes"], 20)
        self.assertEqual(child_settings["gemini_api_key"], "AIzaParentKey999")

        # Child's existing reward balance is preserved!
        self.assertEqual(self.child_store.reward_time(self.now), 15 * 60)

        # Second sync with same bundle is a no-op (updated=False)
        second_res = self.child_store.apply_sync_bundle(downloaded, force=False)
        self.assertFalse(second_res["updated"])

    def test_upload_via_google_apps_script_and_download_from_drive_share_link(self):
        bundle = self.parent_store.export_sync_bundle(include_api_key=False)
        self.assertNotIn("gemini_api_key", bundle["settings"])

        api_reply = json.dumps({
            "ok": True,
            "file_id": "1AbCdEfGhIjKlMnOpQrStUvWxYz",
            "view_url": "https://drive.google.com/file/d/1AbCdEfGhIjKlMnOpQrStUvWxYz/view?usp=sharing",
            "download_url": "https://drive.google.com/uc?export=download&id=1AbCdEfGhIjKlMnOpQrStUvWxYz",
        }).encode("utf-8")

        with patch("urllib.request.urlopen", return_value=_FakeResp(api_reply)) as mock_open:
            res = drive_sync.upload_sync_bundle_to_drive(
                bundle,
                "https://script.google.com/macros/s/AKfycbTEST/exec",
                secret="mysecret",
            )
        self.assertEqual(res["mode"], "apps_script")
        self.assertIn("1AbCdEfGhIjKlMnOpQrStUvWxYz", res["share_url"])
        sent_req = mock_open.call_args.args[0]
        sent_body = json.loads(sent_req.data.decode("utf-8"))
        self.assertEqual(sent_body["token"], "mysecret")

        # Child downloads via Google Drive share link
        raw_bundle = json.dumps(bundle).encode("utf-8")
        with patch("urllib.request.urlopen", return_value=_FakeResp(raw_bundle)):
            fetched = drive_sync.download_sync_bundle(res["share_url"])
        self.assertEqual(fetched["content_hash"], bundle["content_hash"])

    def test_download_rejects_private_google_drive_html_login_page(self):
        html = b"<!DOCTYPE html><html><body>Google Sign In</body></html>"
        with patch("urllib.request.urlopen", return_value=_FakeResp(html)):
            with self.assertRaises(ValueError) as ctx:
                drive_sync.download_sync_bundle(
                    "https://drive.google.com/file/d/1AbCdEfGhIjKlMnOpQrStUvWxYz/view"
                )
        self.assertIn("Bất kỳ ai có đường liên kết", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
