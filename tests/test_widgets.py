import os
os.environ["QT_QPA_PLATFORM"] = "offscreen"

import json
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication, QDialog, QDialogButtonBox, QLabel, QMessageBox, QPushButton, QScrollArea,
    QTabWidget, QWidget,
)

from kidsroom.app import LearningWindow, Shield
from kidsroom.core import Store
from kidsroom.theme import apply_theme
from kidsroom.vision import VisionWorker
from kidsroom.widgets import AIStudyDialog, ExerciseDialog, ParentDialog, QuestionEditor


class ShutdownSpy(QWidget):
    """A real window that also records shutdown(), like the learning window."""

    def __init__(self):
        super().__init__()
        self.shutdown = MagicMock()


class WidgetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        apply_theme(cls.app)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.store = Store(self.root / "test.sqlite3")
        self.questions = [{"kind": "short", "prompt": "2+2?", "accepted": ["4"]}]
        self.exercise_id = self.store.save_exercise("Math", "Math", True, 15, self.questions)
        self.widgets = []
        # Never touch the real Service Control Manager from a GUI test.
        state = patch("kidsroom.service_control.state", return_value=None)
        state.start()
        self.addCleanup(state.stop)

    def tearDown(self):
        for widget in self.widgets:
            if isinstance(widget, LearningWindow):
                widget.timer.stop()
                widget.tray.hide()
                widget.panel.hide()
                widget.shutting_down = True
                for shield in widget.shields:
                    shield.hide()
                    shield.deleteLater()
                widget.panel.deleteLater()
            widget.hide()
            widget.deleteLater()
        self.app.processEvents()
        self.store.close()
        self.temp.cleanup()

    def keep(self, widget):
        self.widgets.append(widget)
        return widget

    def test_themed_editor_fits_small_screen_and_keeps_actions_accessible(self):
        editor = self.keep(QuestionEditor(None))
        editor.resize(1024, 700)
        editor.show()
        self.app.processEvents()
        self.assertLessEqual(editor.height(), 700)
        buttons = editor.findChild(QDialogButtonBox)
        self.assertEqual(buttons.button(QDialogButtonBox.StandardButton.Save).text(), "Lưu")
        self.assertEqual(buttons.button(QDialogButtonBox.StandardButton.Cancel).text(), "Hủy")
        self.assertTrue(editor.rect().contains(buttons.geometry()))
        scroll = editor.findChild(QScrollArea)
        scroll.ensureWidgetVisible(editor.solution)
        self.app.processEvents()
        position = editor.solution.mapTo(scroll.viewport(), editor.solution.rect().center())
        self.assertTrue(scroll.viewport().rect().contains(position))

    def test_editor_preserves_questions_when_switching_and_saves(self):
        editor = self.keep(QuestionEditor(None))
        editor.title_edit.setText("My quiz")
        editor.prompt.setPlainText("First question")
        editor.accepted.setPlainText("one\nONE!")
        editor.add_question()
        editor.kind.setCurrentIndex(editor.kind.findData("choice"))
        editor.prompt.setPlainText("Second question")
        editor.choices.setPlainText("a\nb")
        editor.correct.setValue(2)
        editor.question_list.setCurrentRow(0)
        self.assertEqual(editor.prompt.toPlainText(), "First question")
        self.assertEqual(editor.accepted.toPlainText(), "one\nONE!")
        editor.save()
        self.assertEqual(editor.result(), QDialog.DialogCode.Accepted)
        saved = self.store.save_exercise(**editor.result_data)
        self.assertEqual(self.store.exercise(saved)["questions"][1]["correct"], 1)

    def test_editor_removal_does_not_overwrite_adjacent_question(self):
        exercise = {"title": "Test", "subject": "", "minutes": 15, "visible": True,
                    "questions": self.questions + [
                        {"kind": "essay", "prompt": "Keep this"},
                        {"kind": "short", "prompt": "Third", "accepted": ["3"]},
                    ]}
        editor = self.keep(QuestionEditor(None, exercise))
        editor.remove_question()
        self.assertEqual(editor.prompt.toPlainText(), "Keep this")
        editor.save()
        self.assertEqual(editor.result_data["questions"][1]["prompt"], "Third")

    def test_student_submission_grants_configured_time(self):
        dialog = self.keep(ExerciseDialog(None, self.store, self.store.exercise(self.exercise_id)))
        dialog.inputs[0].setText("4")
        with patch("kidsroom.widgets.QMessageBox.information") as message:
            dialog.submit()
        self.assertEqual(dialog.outcome, {
            "status": "rewarded", "minutes": 15, "correct_count": 1,
            "essay_answered_count": 0, "total_questions": 1,
        })
        self.assertIn("1/1", message.call_args.args[2])
        self.assertGreater(self.store.reward_time(), 895)
        self.assertEqual(self.store.remaining(), 0)

    def test_wrong_submission_reports_score_and_requires_another_exam(self):
        self.store.save_exercise("Other", "Math", True, 15, self.questions)
        dialog = self.keep(ExerciseDialog(None, self.store, self.store.exercise(self.exercise_id)))
        dialog.inputs[0].setText("3")
        with patch("kidsroom.widgets.QMessageBox.information") as message:
            dialog.submit()
        self.assertEqual(dialog.outcome["status"], "incorrect")
        self.assertEqual(dialog.outcome["attempt"], 2)
        self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)
        self.assertIn("0/1", message.call_args.args[2])
        self.assertIn("chưa được thưởng", message.call_args.args[2])
        self.assertIn("chọn đề khác", message.call_args.args[2])
        self.assertEqual(message.call_count, 1)
        with self.assertRaises(ValueError):
            self.store.submit(self.exercise_id, ["4"])
        self.assertEqual(self.store.remaining(), 0)

    def test_parent_visibility_and_essay_review(self):
        essay = self.store.save_exercise(
            "Essay", "Writing", True, 20, [{"kind": "essay", "prompt": "Write"}]
        )
        self.store.submit(essay, ["My text"])
        dialog = self.keep(ParentDialog(None, self.store, self.root))
        tabs = dialog.findChild(QTabWidget)
        self.assertEqual(tabs.tabText(3), "Duyệt bài")
        self.assertIn("1 bài đang chờ", dialog.review_status.text())
        self.assertFalse(dialog.approve_review_button.isEnabled())
        dialog.exercise_list.setCurrentRow(0)
        dialog.toggle_exercise()
        self.assertFalse(self.store.exercise(self.exercise_id)["visible"])
        dialog.pending_list.setCurrentRow(0)
        self.assertTrue(dialog.approve_review_button.isEnabled())
        self.assertIn("My text", dialog.submission_text.toPlainText())
        with patch("kidsroom.widgets.QMessageBox.information"):
            dialog.review(True)
        self.assertEqual(dialog.pending_list.count(), 0)
        self.assertIn("Chưa có bài chờ duyệt", dialog.review_status.text())
        self.assertFalse(dialog.approve_review_button.isEnabled())
        self.assertGreater(self.store.reward_time(), 1195)

    def test_service_buttons_offer_install_remove_start_and_stop(self):
        dialog = self.keep(ParentDialog(None, self.store, self.root))
        dialog.resize(1000, 700)
        dialog.show()
        self.app.processEvents()
        buttons = {item.text(): item for item in dialog.findChildren(QPushButton)}
        for label in ("Cài đặt service", "Gỡ service", "Khởi động service",
                      "Dừng service và thoát"):
            self.assertIn(label, buttons)
            self.assertTrue(dialog.rect().contains(buttons[label].geometry()))
        self.assertIn("chưa cài đặt", dialog.service_status.text())
        self.assertTrue(dialog.install_service_button.isEnabled())
        self.assertFalse(dialog.remove_service_button.isEnabled())
        self.assertFalse(dialog.start_service_button.isEnabled())
        self.assertTrue(dialog.stop_service_button.isEnabled())

    def test_service_status_disables_actions_that_do_not_apply(self):
        dialog = self.keep(ParentDialog(None, self.store, self.root))
        with patch("kidsroom.service_control.state", return_value="running"):
            dialog.refresh_service_status()
        self.assertIn("đang chạy", dialog.service_status.text())
        self.assertFalse(dialog.install_service_button.isEnabled())
        self.assertFalse(dialog.start_service_button.isEnabled())
        self.assertTrue(dialog.remove_service_button.isEnabled())
        self.assertTrue(dialog.stop_service_button.isEnabled())
        with patch("kidsroom.service_control.state", return_value="stopped"):
            dialog.refresh_service_status()
        self.assertTrue(dialog.start_service_button.isEnabled())
        self.assertIn("đã dừng", dialog.service_status.text())

    def test_parent_installs_service_with_elevation_and_child_account(self):
        dialog = self.keep(ParentDialog(None, self.store, self.root))
        with patch(
            "kidsroom.widgets.QMessageBox.question",
            return_value=QMessageBox.StandardButton.Yes,
        ), patch(
            "kidsroom.widgets.QInputDialog.getText",
            return_value=(r"TENMAY\hocsinh", True),
        ) as ask, patch(
            "kidsroom.service_control.validate_account", return_value=r"TENMAY\hocsinh"
        ) as validate, patch(
            "kidsroom.service_control.protected_location", return_value=True
        ), patch(
            "kidsroom.service_control.launch", return_value=True
        ) as launch, patch("kidsroom.widgets.QMessageBox.information") as message:
            dialog.install_service()
        ask.assert_called_once()
        validate.assert_called_once_with(r"TENMAY\hocsinh")
        launch.assert_called_once_with("install", r"TENMAY\hocsinh")
        self.assertEqual(message.call_args.args[1], "Đã cài đặt service")
        self.assertFalse(dialog.exit_requested)

    def test_parent_install_does_nothing_without_confirmation(self):
        dialog = self.keep(ParentDialog(None, self.store, self.root))
        with patch(
            "kidsroom.widgets.QMessageBox.question",
            return_value=QMessageBox.StandardButton.No,
        ), patch("kidsroom.widgets.QInputDialog.getText") as ask, \
                patch("kidsroom.service_control.launch") as launch:
            dialog.install_service()
        ask.assert_not_called()
        launch.assert_not_called()

    def test_parent_install_reports_existing_service(self):
        dialog = self.keep(ParentDialog(None, self.store, self.root))
        with patch("kidsroom.service_control.state", return_value="running"), \
                patch("kidsroom.service_control.launch") as launch, \
                patch("kidsroom.widgets.QMessageBox.information") as message:
            dialog.install_service()
        launch.assert_not_called()
        self.assertIn("đã được cài đặt", message.call_args.args[2])

    def test_parent_install_refuses_unprotected_folder(self):
        dialog = self.keep(ParentDialog(None, self.store, self.root))
        with patch(
            "kidsroom.widgets.QMessageBox.question",
            side_effect=[QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.No],
        ) as question, patch(
            "kidsroom.widgets.QInputDialog.getText",
            return_value=(r"TENMAY\hocsinh", True),
        ), patch(
            "kidsroom.service_control.validate_account", return_value=r"TENMAY\hocsinh"
        ), patch(
            "kidsroom.service_control.protected_location", return_value=False
        ), patch("kidsroom.service_control.launch") as launch:
            dialog.install_service()
        self.assertEqual(question.call_count, 2)
        self.assertEqual(question.call_args.args[1], "Thư mục chưa được bảo vệ")
        launch.assert_not_called()

    def test_parent_removes_service_with_elevation(self):
        dialog = self.keep(ParentDialog(None, self.store, self.root))
        with patch("kidsroom.service_control.state", return_value="stopped"), \
                patch(
                    "kidsroom.widgets.QMessageBox.question",
                    return_value=QMessageBox.StandardButton.Yes,
                ), patch(
                    "kidsroom.service_control.launch", return_value=True
                ) as launch, patch("kidsroom.widgets.QMessageBox.information") as message:
            dialog.remove_service()
        launch.assert_called_once_with("remove", "")
        self.assertEqual(message.call_args.args[1], "Đã gỡ service")
        self.assertFalse(dialog.exit_requested)

    def test_parent_remove_without_service_explains_and_does_not_elevate(self):
        dialog = self.keep(ParentDialog(None, self.store, self.root))
        with patch("kidsroom.service_control.launch") as launch, \
                patch("kidsroom.widgets.QMessageBox.information") as message:
            dialog.remove_service()
        launch.assert_not_called()
        self.assertEqual(message.call_args.args[1], "Service chưa cài đặt")

    def test_parent_starts_service_with_elevation(self):
        dialog = self.keep(ParentDialog(None, self.store, self.root))
        with patch("kidsroom.service_control.state", return_value="stopped"), \
                patch(
                    "kidsroom.widgets.QMessageBox.question",
                    return_value=QMessageBox.StandardButton.Yes,
                ), patch(
                    "kidsroom.service_control.launch", return_value=True
                ) as launch, patch("kidsroom.widgets.QMessageBox.information") as message:
            dialog.start_service()
        launch.assert_called_once_with("start", "")
        self.assertEqual(message.call_args.args[1], "Service đã chạy")

    def test_parent_stops_service_and_closes_program(self):
        parent_window = self.keep(ShutdownSpy())
        dialog = self.keep(ParentDialog(parent_window, self.store, self.root))
        with patch("kidsroom.service_control.state", return_value="running"), \
                patch(
                    "kidsroom.service_control.launch", return_value=True
                ) as launch:
            dialog.stop_service()
        launch.assert_called_once_with("stop", "")
        self.assertTrue(dialog.exit_requested)
        parent_window.shutdown.assert_called_once()

    def test_parent_stop_exits_immediately_even_if_service_stop_fails(self):
        parent_window = self.keep(ShutdownSpy())
        dialog = self.keep(ParentDialog(parent_window, self.store, self.root))
        with patch("kidsroom.service_control.state", return_value="running"), \
                patch("kidsroom.service_control.launch", return_value=False), \
                patch("kidsroom.widgets.QMessageBox.warning"):
            dialog.stop_service()
        self.assertTrue(dialog.exit_requested)
        parent_window.shutdown.assert_called_once()

    def test_parent_stop_without_service_exits_immediately(self):
        parent_window = self.keep(ShutdownSpy())
        dialog = self.keep(ParentDialog(parent_window, self.store, self.root))
        with patch("kidsroom.service_control.launch") as launch:
            dialog.stop_service()
        launch.assert_not_called()
        self.assertTrue(dialog.exit_requested)
        parent_window.shutdown.assert_called_once()

    def test_parent_imports_exam_from_pasted_json(self):
        dialog = self.keep(ParentDialog(None, self.store, self.root))
        exam_json = json.dumps({
            "title": "Pasted Exam 2^2",
            "subject": "Toán 6",
            "minutes": 20,
            "visible": True,
            "questions": [
                {
                    "kind": "short",
                    "prompt": "Tính 3^5?",
                    "accepted": ["243", "3^5"],
                }
            ],
        })
        dialog.json_paste_box.setPlainText(exam_json)
        with patch("kidsroom.widgets.QMessageBox.information") as message:
            dialog.import_exam_from_text()
        message.assert_called_once()
        self.assertEqual(dialog.json_paste_box.toPlainText(), "")
        all_exams = self.store.exercises()
        titles = [e["title"] for e in all_exams]
        self.assertIn("Pasted Exam 2²", titles)
        pasted = next(e for e in all_exams if e["title"] == "Pasted Exam 2²")
        self.assertEqual(pasted["questions"][0]["prompt"], "Tính 3⁵?")
        self.assertIn("3⁵", pasted["questions"][0]["accepted"])
        self.assertIn("3^5", pasted["questions"][0]["accepted"])

    def test_parent_close_application_button_and_shutdown(self):
        parent_window = self.keep(ShutdownSpy())
        dialog = self.keep(ParentDialog(parent_window, self.store, self.root))
        dialog.resize(1000, 700)
        dialog.show()
        self.app.processEvents()

        close_btn = next(
            item for item in dialog.findChildren(QPushButton)
            if item.text() == "Đóng chương trình"
        )
        self.assertIsNotNone(close_btn)
        close_btn.click()
        self.assertTrue(dialog.exit_requested)
        parent_window.shutdown.assert_called_once()

    def test_parent_import_pasted_json_rejects_empty(self):
        dialog = self.keep(ParentDialog(None, self.store, self.root))
        dialog.json_paste_box.setPlainText("   ")
        with patch("kidsroom.widgets.QMessageBox.warning") as warning:
            dialog.import_exam_from_text()
        warning.assert_called_once()

    def test_exercise_table_structure_and_columns(self):
        dialog = self.keep(ParentDialog(None, self.store, self.root))
        table = dialog.exercise_list
        self.assertEqual(table.columnCount(), 5)
        headers = [table.horizontalHeaderItem(i).text() for i in range(5)]
        self.assertEqual(headers, ["STT", "Hiển thị", "Môn học", "Tên đề bài", "Thời gian"])
        self.assertTrue(table.showGrid())
        self.assertEqual(table.item(0, 0).text(), "1")
        self.assertEqual(table.item(0, 1).text(), "Hiện")
        self.assertEqual(table.item(0, 2).text(), "Math")
        self.assertEqual(table.item(0, 3).text(), "Math")
        self.assertEqual(table.item(0, 4).text(), "15 phút")
        dialog.toggle_exercise()
        self.assertEqual(table.item(0, 1).text(), "Ẩn")

    def test_parent_exports_selected_exam_as_json(self):
        dialog = self.keep(ParentDialog(None, self.store, self.root))
        dialog.exercise_list.setCurrentRow(0)
        export_path = self.root / "exported.json"
        with patch(
            "kidsroom.widgets.QFileDialog.getSaveFileName",
            return_value=(str(export_path), "Đề thi JSON (*.json)"),
        ), patch("kidsroom.widgets.QMessageBox.information") as message:
            dialog.export_exam()
        exported = json.loads(export_path.read_text("utf-8"))
        self.assertEqual(exported, {
            "title": "Math", "subject": "Math", "minutes": 15,
            "visible": True, "questions": self.questions,
        })
        message.assert_called_once()

    def test_reward_time_starts_only_after_child_uses_it_and_expires(self):
        window = self.keep(LearningWindow(self.store, self.root))
        now = time.time()
        self.store.configure({
            "typing_minutes": 1, "typing_exe": "typing.exe", "typing_template": "sample.png",
        })
        self.store.reward_typing(now)
        with patch("kidsroom.core.time.time", return_value=now + 59):
            window.tick()
        self.assertTrue(window.isVisible())
        self.assertFalse(window.panel.isVisible())
        self.assertIn("01:00", window.current_reward_label.text())
        with patch("kidsroom.core.time.time", return_value=now + 59):
            window.use_computer_button.click()
        self.assertFalse(window.isVisible())
        self.assertTrue(window.panel.isVisible())
        with patch("kidsroom.core.time.time", return_value=now + 118):
            window.tick()
        self.assertTrue(window.panel.isVisible())
        self.assertIn("00:01", window.panel.label.text())
        with patch("kidsroom.core.time.time", return_value=now + 119):
            window.tick()
        self.assertTrue(window.isVisible())
        self.assertFalse(window.panel.isVisible())
        self.assertTrue(window.windowFlags() & Qt.WindowType.FramelessWindowHint)
        self.assertTrue(window.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)
        self.assertFalse(window.panel.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)
        self.assertTrue(window.panel.windowFlags() & Qt.WindowType.Window)
        with patch("kidsroom.core.time.time", return_value=now + 119):
            window.close()
        self.assertTrue(window.isVisible())

    def test_use_computer_without_reward_explains_how_to_earn_time(self):
        window = self.keep(LearningWindow(self.store, self.root))
        window.show()
        with patch("kidsroom.app.QMessageBox.information") as message:
            window.use_computer_button.click()
        self.assertEqual(message.call_args.args[1], "Không còn thời gian thưởng")
        self.assertIn(
            "Hãy làm bài tập để có thời gian thưởng",
            message.call_args.args[2],
        )
        self.assertTrue(window.isVisible())
        self.assertFalse(window.panel.isVisible())

    def test_return_to_learning_pauses_time_and_next_reward_adds_remainder(self):
        second = self.store.save_exercise("English", "English", True, 15, self.questions)
        now = time.time()
        self.store.submit(self.exercise_id, ["4"], now)
        window = self.keep(LearningWindow(self.store, self.root))
        with patch("kidsroom.core.time.time", return_value=now), \
                patch.object(window.tray, "showMessage"):
            window.announce_reward(15)
        self.assertFalse(window.isVisible())
        self.assertTrue(window.panel.isVisible())
        self.assertTrue(window.using_reward_time)
        self.assertEqual(self.store.remaining(now), 900)
        with patch("kidsroom.core.time.time", return_value=now + 120):
            window.return_to_learning()
        self.assertEqual(self.store.remaining(now + 120), 0)
        self.assertEqual(self.store.get("paused_reward_seconds"), 780)
        self.assertIn("đã dừng đếm giờ khám phá", window.message.text().lower())
        self.store.submit(second, ["4"], now + 600)
        self.assertEqual(self.store.reward_time(now + 600), 1680)
        self.store.start_reward_time(now + 600)
        self.assertEqual(self.store.remaining(now + 600), 1680)

    def test_use_computer_resumes_paused_reward_time(self):
        now = time.time()
        self.store.submit(self.exercise_id, ["4"], now)
        self.store.start_reward_time(now)
        self.store.pause_reward_time(now + 60)
        window = self.keep(LearningWindow(self.store, self.root))

        with patch("kidsroom.core.time.time", return_value=now + 120):
            window.use_computer_button.click()

        self.assertFalse(window.isVisible())
        self.assertTrue(window.panel.isVisible())
        self.assertTrue(window.using_reward_time)
        self.assertEqual(self.store.remaining(now + 120), 840)

    def test_parent_management_releases_desktop_and_restores_topmost(self):
        window = self.keep(LearningWindow(self.store, self.root))
        window.show()
        shield = Shield()
        window.shields.append(shield)
        shield.show()
        self.store.set_password("parent123")

        def verify_password_prompt(parent, *_):
            topmost = Qt.WindowType.WindowStaysOnTopHint
            self.assertIs(parent, window)
            self.assertTrue(window.windowFlags() & topmost)
            self.assertTrue(shield.windowFlags() & topmost)
            self.assertTrue(window.isVisible())
            self.assertTrue(shield.isVisible())
            return "parent123", True

        def verify_management_mode(dialog):
            topmost = Qt.WindowType.WindowStaysOnTopHint
            self.assertFalse(window.windowFlags() & topmost)
            self.assertFalse(window.panel.windowFlags() & topmost)
            self.assertFalse(dialog.windowFlags() & topmost)
            self.assertFalse(window.isVisible())
            self.assertFalse(window.panel.isVisible())
            self.assertFalse(shield.isVisible())
            return QDialog.DialogCode.Rejected

        with patch(
            "kidsroom.app.QInputDialog.getText", side_effect=verify_password_prompt
        ), patch.object(self.store, "authenticate", return_value=True), \
                patch("kidsroom.app.ParentDialog.exec", new=verify_management_mode):
            window.open_parent()

        topmost = Qt.WindowType.WindowStaysOnTopHint
        self.assertTrue(window.windowFlags() & topmost)
        self.assertFalse(window.panel.windowFlags() & topmost)
        self.assertTrue(shield.windowFlags() & topmost)
        self.assertTrue(window.isVisible())
        self.assertTrue(shield.isVisible())

    def test_monitor_error_locks_screen_and_stops_repeating_dialogs(self):
        window = self.keep(LearningWindow(self.store, self.root))
        window.hide_screen()
        window.timer.start()
        with patch.object(self.store, "remaining", side_effect=sqlite3.DatabaseError("test error")), \
                patch("kidsroom.app.QMessageBox.warning") as message, \
                self.assertLogs("kidsroom.app", level="ERROR"):
            window.tick()
        self.assertTrue(window.isVisible())
        self.assertFalse(window.timer.isActive())
        message.assert_called_once()

    def test_only_current_recognition_worker_can_grant_reward(self):
        self.store.configure({"typing_exe": "typing.exe", "typing_template": "sample.png"})
        window = self.keep(LearningWindow(self.store, self.root))
        old = VisionWorker("unused.exe", "unused.png", 0.9)
        current = VisionWorker("unused.exe", "unused.png", 0.9)
        old.completed.connect(window.typing_completed)
        current.completed.connect(window.typing_completed)
        window.worker = current
        old.completed.emit()
        self.assertEqual(self.store.remaining(), 0)
        self.assertIs(window.worker, current)
        with patch.object(window.tray, "showMessage"):
            current.completed.emit()
        self.assertIsNone(window.worker)
        self.assertGreater(self.store.reward_time(), 895)
        self.assertEqual(self.store.remaining(), 0)
        old.deleteLater()

    def test_parent_can_save_daily_cap_and_see_existing_usage(self):
        self.store.submit(self.exercise_id, ["4"])
        dialog = self.keep(ParentDialog(None, self.store, self.root))
        dialog.daily_reward_limit.setValue(2)
        dialog.reward_minutes.setValue(9)
        with patch("kidsroom.widgets.QMessageBox.information"):
            dialog.save_reward_settings()
        self.assertEqual(self.store.settings()["daily_reward_limit"], 2)
        self.assertEqual(self.store.settings()["reward_minutes"], 9)
        self.assertFalse(dialog.typing_minutes.isEnabled())
        self.assertIn("9 phút", dialog.exercise_list.item(0).text())
        self.assertIn("1 / 2", dialog.reward_summary.text())
        reopened = self.keep(ParentDialog(None, self.store, self.root))
        reopened.resize(1024, 700)
        reopened.show()
        self.app.processEvents()
        self.assertLessEqual(reopened.height(), 700)
        self.assertEqual(reopened.daily_reward_limit.value(), 2)
        self.assertEqual(reopened.reward_minutes.value(), 9)
        window = self.keep(LearningWindow(self.store, self.root))
        window.refresh()
        self.assertIn("+9 phút", window.exercise_list.item(0).text())
        exercise = self.keep(ExerciseDialog(None, self.store, self.store.exercise(self.exercise_id)))
        self.assertTrue(any("Thưởng 9 phút" in label.text()
                            for label in exercise.findChildren(QLabel)))
        editor = self.keep(QuestionEditor(
            None, self.store.exercise(self.exercise_id), shared_reward=True
        ))
        self.assertFalse(editor.minutes.isEnabled())
        editor.save()
        self.assertEqual(editor.result_data["minutes"], 15)

    def test_child_must_attempt_other_exam_after_failing(self):
        second = self.store.save_exercise("English", "English", True, 15, self.questions)
        self.store.submit(self.exercise_id, ["wrong"])
        with self.assertRaises(ValueError):
            self.store.submit(self.exercise_id, ["4"])
        window = self.keep(LearningWindow(self.store, self.root))
        self.assertIn("Đã làm 2 lần", window.exercise_list.item(0).text())
        self.assertTrue(window.start_button.isEnabled())
        self.store.submit(second, ["wrong"])
        window.refresh()
        self.assertIn("Vòng 2", window.reward_summary.text())
        self.assertIn("Đã làm 0/2 lần", window.exercise_list.item(0).text())
        self.assertIn("Đã làm 0/2 lần", window.exercise_list.item(1).text())

    def test_midnight_resets_daily_limit_without_restarting_gui(self):
        now = 1_800_000_000
        self.store.configure({"daily_reward_limit": 1})
        self.store.submit(self.exercise_id, ["4"], now)
        with patch("kidsroom.core.time.time", return_value=now):
            window = self.keep(LearningWindow(self.store, self.root))
        self.assertFalse(window.start_button.isEnabled())
        with patch("kidsroom.core.time.time", return_value=now + 86400):
            window.tick()
        self.assertTrue(window.start_button.isEnabled())
        self.assertIn("0 / 1", window.reward_summary.text())

    def test_ai_study_dialog_counts_only_correct_answers_and_rewards_at_target(self):
        lesson_id = self.store.save_ai_lesson(
            title="Bài 1: Tập hợp",
            subject="Toán lớp 6",
            description="Tập hợp số tự nhiên",
            visible=True,
            target_questions=2,
            minutes=15,
            random_order=False,
            question_bank=[
                {
                    "kind": "short",
                    "prompt": "Tính 5 + 5?",
                    "accepted": ["10"],
                    "explanation": "5 + 5 = 10",
                },
                {
                    "kind": "choice",
                    "prompt": "Số nào thuộc N*?",
                    "choices": ["A. 0", "B. 1"],
                    "correct": 1,
                    "explanation": "N* không chứa số 0.",
                },
                {
                    "kind": "short",
                    "prompt": "Tính 3 + 4?",
                    "accepted": ["7"],
                    "explanation": "3 + 4 = 7",
                },
            ],
        )
        dialog = self.keep(AIStudyDialog(None, self.store, initial_lesson_id=lesson_id))
        self.assertEqual(dialog.correct_count, 0)
        self.assertEqual(dialog.target_count, 2)
        self.assertEqual(dialog.current_question["prompt"], "Tính 5 + 5?")

        # 1. Answer first question WRONG -> not counted, explanation shown
        dialog.short_input.setText("99")
        dialog.check_current_answer()
        self.assertEqual(dialog.correct_count, 0)
        self.assertIn("CHƯA ĐÚNG", dialog.feedback_box.toPlainText())
        self.assertIn("5 + 5 = 10", dialog.feedback_box.toPlainText())

        # Move to next question (choice) - strictly sequential since random_order=False
        dialog.load_next_question()
        self.assertEqual(dialog.current_question["prompt"], "Số nào thuộc N*?")
        dialog.choice_box.setCurrentIndex(2)  # index 2 corresponds to data=1 ("B. 1")
        dialog.check_current_answer()
        self.assertEqual(dialog.correct_count, 1)
        self.assertIn("CHÍNH XÁC", dialog.feedback_box.toPlainText())

        # Move to third question and answer RIGHT -> reaches target=2 and grants reward!
        dialog.load_next_question()
        self.assertEqual(dialog.current_question["prompt"], "Tính 3 + 4?")
        dialog.short_input.setText("7")
        with patch("kidsroom.widgets.QMessageBox.information") as info:
            dialog.check_current_answer()
        info.assert_called_once()
        self.assertEqual(dialog.correct_count, 2)
        self.assertEqual(dialog.outcome["status"], "rewarded")
        self.assertEqual(dialog.outcome["minutes"], 15)
        self.assertGreater(self.store.reward_time(), 895)

    def test_ai_study_dialog_locks_completed_lesson_and_shuffles_when_random_order(self):
        bank = [
            {"kind": "short", "prompt": f"Câu {i}?", "accepted": [str(i)], "explanation": ""}
            for i in range(1, 6)
        ]
        l1 = self.store.save_ai_lesson("Bài 1", "Toán 6", "", True, 1, 10, bank, random_order=False)
        l2 = self.store.save_ai_lesson("Bài 2", "Toán 6", "", True, 1, 10, bank, random_order=True)

        # Complete lesson 1
        self.store.reward_ai_lesson(l1)

        # Opening AIStudyDialog should automatically select lesson 2 (since lesson 1 is locked)
        with patch("kidsroom.widgets.random.shuffle") as shuffle_mock:
            dialog = self.keep(AIStudyDialog(None, self.store))
            self.assertEqual(dialog.current_lesson["id"], l2)
            shuffle_mock.assert_called_once()
        self.assertFalse(dialog.lesson_combo.model().item(0).isEnabled())
        self.assertTrue(dialog.lesson_combo.model().item(1).isEnabled())

    def test_parent_can_configure_gemini_api_and_toggle_ai_lessons(self):
        from kidsroom.ai_tutor import BUNDLED_AI_LESSONS

        self.store.seed_ai_lessons(BUNDLED_AI_LESSONS)
        dialog = self.keep(ParentDialog(None, self.store, self.root))
        tabs = dialog.findChild(QTabWidget)
        self.assertEqual(tabs.tabText(4), "Học với AI")
        self.assertEqual(dialog.ai_lesson_list.rowCount(), 4)
        self.assertEqual(dialog.ai_lesson_list.columnCount(), 7)

        dialog.gemini_api_key.setText("AIzaSyMyKey")
        dialog.ai_target_questions.setValue(8)
        with patch("kidsroom.widgets.QMessageBox.information"):
            dialog.save_ai_settings()

        self.assertEqual(self.store.settings()["gemini_api_key"], "AIzaSyMyKey")
        self.assertEqual(self.store.settings()["ai_target_questions"], 8)
        self.assertEqual(self.store.ai_lessons()[0]["target_questions"], 8)

        dialog.ai_lesson_list.setCurrentRow(0)
        dialog.toggle_ai_lesson()
        self.assertFalse(self.store.ai_lessons()[0]["visible"])

        # Toggle random vs sequential question order
        self.assertTrue(self.store.ai_lessons()[0]["random_order"])
        dialog.toggle_ai_lesson_order()
        self.assertFalse(self.store.ai_lessons()[0]["random_order"])
        self.assertEqual(dialog.ai_lesson_list.item(0, 4).text(), "Theo thứ tự")

    def test_parent_update_tab_saves_settings_and_displays_available_update(self):
        fake_update = {
            "has_update": True,
            "current_version": "0.1.0",
            "latest_version": "0.2.0",
            "tag_name": "v0.2.0",
            "release_name": "Kidsroom 0.2.0",
            "release_notes": "Thêm cập nhật tự động.",
            "release_url": "https://github.com/anhquan7575/Kidsroom/releases/tag/v0.2.0",
            "asset_name": "Kidsroom-0.2.0-Windows-x64.zip",
            "download_url": "https://example.com/Kidsroom-0.2.0-Windows-x64.zip",
            "asset_size": 1000,
            "message": "Đã có phiên bản mới v0.2.0!",
        }
        dialog = self.keep(ParentDialog(None, self.store, self.root, available_update=fake_update))
        tabs = dialog.findChild(QTabWidget)
        self.assertIn("Cập nhật", tabs.tabText(5))
        self.assertTrue(dialog.install_update_button.isEnabled())
        self.assertIn("0.2.0", dialog.update_status_label.text())
        self.assertIn("Thêm cập nhật tự động.", dialog.update_notes.toPlainText())

        dialog.auto_check_updates.setChecked(False)
        dialog.update_repo_edit.setText("anhquan7575/Kidsroom")
        with patch("kidsroom.widgets.QMessageBox.information"):
            dialog.save_update_settings()
        self.assertFalse(self.store.settings()["auto_check_updates"])
        self.assertEqual(self.store.settings()["update_repo"], "anhquan7575/Kidsroom")

    def test_parent_google_drive_tab_saves_settings_and_applies_downloaded_sync(self):
        dialog = self.keep(ParentDialog(None, self.store, self.root))
        tabs = dialog.findChild(QTabWidget)
        self.assertEqual(tabs.tabText(6), "Google Drive")

        dialog.sync_upload_target_edit.setText("https://script.google.com/macros/s/TEST/exec")
        dialog.sync_download_url_edit.setText("https://drive.google.com/file/d/1AbCdEfGhIjKlMnOpQrSt/view")
        dialog.auto_sync_checkbox.setChecked(True)
        with patch("kidsroom.widgets.QMessageBox.information"):
            dialog.save_sync_settings()
        s = self.store.settings()
        self.assertEqual(s["sync_upload_target"], "https://script.google.com/macros/s/TEST/exec")
        self.assertEqual(s["sync_download_url"], "https://drive.google.com/file/d/1AbCdEfGhIjKlMnOpQrSt/view")
        self.assertTrue(s["auto_sync_enabled"])

        # Apply a synced bundle directly through the callback
        parent_store = Store(self.root / "remote_parent.sqlite3")
        try:
            parent_store.save_exercise(
                "Đề Đồng Bộ Drive",
                "Toán 6",
                True,
                25,
                [{"kind": "short", "prompt": "5+5?", "accepted": ["10"]}],
            )
            bundle = parent_store.export_sync_bundle()
        finally:
            parent_store.close()

        with patch("kidsroom.widgets.QMessageBox.information"):
            dialog._on_drive_download_completed(bundle)
        self.assertEqual([e["title"] for e in self.store.exercises()], ["Đề Đồng Bộ Drive"])


if __name__ == "__main__":
    unittest.main()
