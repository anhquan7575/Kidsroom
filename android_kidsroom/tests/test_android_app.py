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
        self.assertEqual(settings["typing_exe"], "android_builtin_typing")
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

        # Built-in typing reward
        typing_min = self.store.reward_typing(self.now + 10)
        self.assertEqual(typing_min, 15)
        self.assertEqual(self.store.reward_time(self.now + 10), 35 * 60)

    def test_platform_android_fallbacks_on_non_android(self):
        self.assertFalse(platform_android.is_android())
        self.assertFalse(platform_android.start_android_kiosk_lock())
        self.assertFalse(platform_android.stop_android_kiosk_lock())
        self.assertFalse(platform_android.open_android_home_screen())
        self.assertFalse(platform_android.bring_app_to_front())


if __name__ == "__main__":
    unittest.main()
