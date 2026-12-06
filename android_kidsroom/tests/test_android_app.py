import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from kidsroom_android import platform_android
from kidsroom_android.ai_tutor import BUNDLED_AI_LESSONS
from kidsroom_android.core import Store
from kidsroom_android.exams import BUNDLED_EXAMS
from kidsroom_android.mobile_app import MobileSessionController


class AndroidKidsroomTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.temp.name) / "android_test.sqlite3"
        self.store = Store(self.db_path)
        self.controller = MobileSessionController(self.store)
        self.now = datetime(2026, 11, 27, 10, 0).timestamp()

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def test_seed_defaults_populates_exams_ai_lessons_and_builtin_typing(self):
        self.controller.seed_defaults()
        exams = self.store.exercises()
        ai_lessons = self.store.ai_lessons()
        settings = self.store.settings()

        self.assertEqual(len(exams), len(BUNDLED_EXAMS))
        self.assertEqual(len(ai_lessons), len(BUNDLED_AI_LESSONS))
        self.assertEqual(settings["typing_exe"], "")
        self.assertEqual(settings["typing_template"], "")
        self.assertEqual(settings["gemini_model"], "gemini-3.5-flash-lite")

    def test_mobile_ai_session_counts_only_correct_answers_and_rotates_lessons(self):
        bank = [
            {"kind": "short", "prompt": "Tính 2 + 2?", "accepted": ["4"], "explanation": "2+2=4"},
            {"kind": "short", "prompt": "Tính 3 + 5?", "accepted": ["8"], "explanation": "3+5=8"},
            {"kind": "short", "prompt": "Tính 10 - 3?", "accepted": ["7"], "explanation": "10-3=7"},
        ]
        l1 = self.store.save_ai_lesson("Bài 1", "Toán 6", "", True, 2, 15, bank, random_order=False)
        l2 = self.store.save_ai_lesson("Bài 2", "Toán 6", "", True, 1, 15, bank, random_order=True)

        # Start session -> defaults to first available lesson (l1) in sequential mode
        first_q = self.controller.start_ai_session()
        self.assertEqual(self.controller.active_ai_lesson["id"], l1)
        self.assertEqual(first_q["prompt"], "Tính 2 + 2?")

        # Wrong answer -> not counted, explanation returned
        res_wrong = self.controller.submit_ai_answer("99")
        self.assertFalse(res_wrong["correct"])
        self.assertEqual(res_wrong["correct_count"], 0)
        self.assertIn("2+2=4", res_wrong["feedback"])

        # Next question -> sequential order gives "Tính 3 + 5?"
        second_q = self.controller.next_ai_question()
        self.assertEqual(second_q["prompt"], "Tính 3 + 5?")
        res_ok1 = self.controller.submit_ai_answer("8")
        self.assertTrue(res_ok1["correct"])
        self.assertFalse(res_ok1["completed_lesson"])
        self.assertEqual(res_ok1["correct_count"], 1)

        # Third question -> answer right -> reaches target=2, grants 15 min reward and locks l1
        third_q = self.controller.next_ai_question()
        self.assertEqual(third_q["prompt"], "Tính 10 - 3?")
        res_ok2 = self.controller.submit_ai_answer("7")
        self.assertTrue(res_ok2["correct"])
        self.assertTrue(res_ok2["completed_lesson"])
        self.assertEqual(res_ok2["minutes"], 15)
        self.assertGreater(self.store.reward_time(), 890)

        # Starting a new AI session now automatically skips locked l1 and opens l2 (with shuffle!)
        with patch("kidsroom_android.mobile_app.random.shuffle") as shuffle_mock:
            self.controller.start_ai_session()
            self.assertEqual(self.controller.active_ai_lesson["id"], l2)
            shuffle_mock.assert_called_once()

        # Completing l2 finishes the round and unlocks l1 for round 2
        q_l2 = self.controller.active_ai_question
        res_l2 = self.controller.submit_ai_answer(q_l2["accepted"][0])
        self.assertTrue(res_l2["completed_lesson"])
        progress = self.store.reward_progress()
        self.assertEqual(progress["ai_round"], 2)
        self.assertFalse(progress["tasks"][f"ai_lesson:{l1}"]["attempt_limit_reached"])

    def test_exam_submission_typing_reward_and_parent_json_import(self):
        self.controller.seed_defaults()
        exam_ids = self.store.import_exam_json(
            json.dumps({
                "title": "Đề Android 2^3",
                "subject": "Toán 6",
                "minutes": 20,
                "visible": True,
                "questions": [
                    {"kind": "short", "prompt": "Tính 2^3?", "accepted": ["8", "2^3"]}
                ],
            })
        )
        saved = self.store.exercise(exam_ids[0])
        self.assertEqual(saved["title"], "Đề Android 2³")
        outcome = self.store.submit(exam_ids[0], ["8"], self.now)
        self.assertEqual(outcome["status"], "rewarded")
        self.assertEqual(outcome["minutes"], 20)

        # Typing practice is locked on Android
        with self.assertRaises(ValueError):
            self.store.reward_typing(self.now + 10)
        self.assertEqual(self.store.reward_time(self.now + 10), 20 * 60)

    def test_platform_android_fallbacks_on_non_android(self):
        import ssl
        self.assertFalse(platform_android.is_android())
        self.assertFalse(platform_android.start_android_kiosk_lock())
        self.assertFalse(platform_android.stop_android_kiosk_lock())
        self.assertFalse(platform_android.open_android_home_screen())
        self.assertFalse(platform_android.bring_app_to_front())
        ctx = platform_android.create_ssl_context()
        self.assertIsInstance(ctx, ssl.SSLContext)

    def test_android_updater_check_and_controller_integration(self):
        import io
        from kidsroom_android import updater as android_updater

        class FakeResp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *args):
                self.close()

        payload = json.dumps({
            "tag_name": "v0.3.0",
            "name": "Kidsroom v0.3.0",
            "body": "Bản Android mới",
            "html_url": "https://github.com/anhquan7575/Kidsroom/releases/tag/v0.3.0",
            "assets": [
                {
                    "name": "kidsroom-0.3.0-arm64-v8a-debug.apk",
                    "browser_download_url": "https://example.com/kidsroom.apk",
                    "size": 21000000,
                }
            ],
        }).encode("utf-8")

        with patch("urllib.request.urlopen", return_value=FakeResp(payload)):
            info = self.controller.check_for_update()
        self.assertTrue(info["has_update"])
        self.assertEqual(info["latest_version"], "0.3.0")
        self.assertEqual(info["asset_name"], "kidsroom-0.3.0-arm64-v8a-debug.apk")
        self.assertTrue(android_updater.is_newer_version("0.3.0", "0.2.0"))

    def test_android_google_drive_upload_and_auto_sync_between_parent_and_child(self):
        child_db = Path(self.temp.name) / "child_android.sqlite3"
        child_store = Store(child_db)
        child_ctrl = MobileSessionController(child_store)
        try:
            self.store.configure({"daily_reward_limit": 5, "reward_minutes": 25})
            self.store.save_exercise(
                "Đề Android Cha Mẹ",
                "Toán 6",
                True,
                25,
                [{"kind": "short", "prompt": "4+4?", "accepted": ["8"]}],
            )
            self.store.save_ai_lesson(
                "Bài AI Đồng Bộ",
                "Toán lớp 6",
                "Tài liệu",
                True,
                6,
                25,
                [{"kind": "short", "prompt": "3*3?", "accepted": ["9"], "explanation": "9"}],
                random_order=False,
            )
            drive_dir = Path(self.temp.name) / "drive_share"
            up = self.controller.upload_to_drive(str(drive_dir))
            self.assertEqual(up["mode"], "local_drive")

            # Child configures path and syncs
            child_store.configure({"sync_download_url": up["path"]})
            res = child_ctrl.sync_from_drive()
            self.assertTrue(res["updated"])
            self.assertEqual([e["title"] for e in child_store.exercises()], ["Đề Android Cha Mẹ"])
            self.assertEqual([l["title"] for l in child_store.ai_lessons()], ["Bài AI Đồng Bộ"])
            self.assertEqual(child_store.settings()["daily_reward_limit"], 5)
            self.assertEqual(child_store.settings()["reward_minutes"], 25)
        finally:
            child_store.close()

    def test_vietnamese_telex_ime_handles_sentences_and_undo(self):
        from kidsroom_android.vietnamese_ime import apply_telex_to_text

        def type_telex(seq: str) -> str:
            out = ""
            for ch in seq:
                out = apply_telex_to_text(out, ch)
            return out

        self.assertEqual(type_telex("Hocj taapj mooix ngayf giups em khams phas thees giowis roongj lowns."), "Học tập mỗi ngày giúp em khám phá thế giới rộng lớn.")
        self.assertEqual(type_telex("Tieengs Vieetj"), "Tiếng Việt")
        self.assertEqual(type_telex("Soos nguyeen toos laf soos tuwj nhieen lowns hown 1 chir cos hai uowcs"), "Số nguyên tố là số tự nhiên lớn hơn 1 chỉ có hai ước")
        self.assertEqual(type_telex("Dieenj tichs hinhf chuwx nhaatj bawngf chieeuf daif nhaan vowis chieeuf roongj cungf ddown vij ddo."), "Diện tích hình chữ nhật bằng chiều dài nhân với chiều rộng cùng đơn vị đo.")
        self.assertEqual(type_telex("Muoons nhaan hai luyx thuwaf cungf cow soos ta giuwx nguyeen"), "Muốn nhân hai lũy thừa cùng cơ số ta giữ nguyên")
        self.assertEqual(type_telex("x = 5"), "x = 5")
        # Double tone key undoes tone and inserts literal letter
        self.assertEqual(type_telex("bass"), "bas")
        self.assertEqual(type_telex("ddoongf booj"), "đồng bộ")


if __name__ == "__main__":
    unittest.main()
