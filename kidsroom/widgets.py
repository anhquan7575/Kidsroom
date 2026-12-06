from __future__ import annotations

from functools import wraps
import hashlib
import logging
from pathlib import Path
import random
import shutil
import sqlite3
import sys
import webbrowser

import cv2
import pywintypes
from PySide6.QtCore import Qt, QThread, QTimer, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
    QDoubleSpinBox, QFileDialog, QFormLayout, QFrame, QHBoxLayout, QHeaderView,
    QInputDialog, QLabel, QLineEdit, QListWidget, QMessageBox, QProgressBar,
    QPushButton, QScrollArea, QSpinBox, QTabWidget, QTableWidget, QTableWidgetItem,
    QTextEdit, QVBoxLayout, QWidget,
)

from kidsroom import __version__ as APP_VERSION, ai_tutor, drive_sync, service_control, updater
from kidsroom.core import MAX_EXERCISE_ATTEMPTS, Store, validate_questions
from kidsroom.vision import load_template


class SyncUploadWorker(QThread):
    completed = Signal(dict)
    failed = Signal(str)

    def __init__(self, bundle: dict, target: str, secret: str = "", parent=None):
        super().__init__(parent)
        self.bundle = bundle
        self.target = target
        self.secret = secret

    def run(self):
        try:
            result = drive_sync.upload_sync_bundle_to_drive(
                self.bundle, self.target, secret=self.secret
            )
            self.completed.emit(result)
        except Exception as error:
            self.failed.emit(str(error))


class SyncDownloadWorker(QThread):
    completed = Signal(dict)
    failed = Signal(str)

    def __init__(self, source: str, parent=None):
        super().__init__(parent)
        self.source = source

    def run(self):
        try:
            bundle = drive_sync.download_sync_bundle(self.source)
            self.completed.emit(bundle)
        except Exception as error:
            self.failed.emit(str(error))


class UpdateCheckWorker(QThread):
    finished_check = Signal(dict)
    failed = Signal(str)

    def __init__(self, repo: str, parent=None):
        super().__init__(parent)
        self.repo = repo

    def run(self):
        try:
            info = updater.check_for_update(APP_VERSION, self.repo, platform_name="windows")
            self.finished_check.emit(info)
        except Exception as error:
            self.failed.emit(str(error))


class UpdateDownloadWorker(QThread):
    progress = Signal(int, int)
    completed = Signal(str)
    failed = Signal(str)

    def __init__(self, download_url: str, dest_path: Path, parent=None):
        super().__init__(parent)
        self.download_url = download_url
        self.dest_path = Path(dest_path)

    def run(self):
        try:
            saved = updater.download_update_asset(
                self.download_url,
                self.dest_path,
                progress_callback=lambda done, total: self.progress.emit(done, total),
            )
            self.completed.emit(str(saved))
        except Exception as error:
            self.failed.emit(str(error))


LOG = logging.getLogger(__name__)


def guarded(function):
    @wraps(function)
    def wrapped(self, *args, **kwargs):
        try:
            return function(self, *args, **kwargs)
        except (ValueError, OSError, sqlite3.Error, cv2.error, pywintypes.error, RuntimeError) as error:
            LOG.exception("User action failed: %s", function.__name__)
            QMessageBox.warning(self, "Không thể thực hiện", str(error))
    return wrapped


def button(text, callback, layout):
    result = QPushButton(text)
    result.clicked.connect(callback)
    layout.addWidget(result)
    return result


def minute_spin(value=15):
    result = QSpinBox()
    result.setRange(1, 240)
    result.setSuffix(" phút")
    result.setValue(value)
    return result


class QuestionEditor(QDialog):
    def __init__(self, parent, exercise=None, *, shared_reward=False):
        super().__init__(parent)
        self.setWindowTitle("Biên soạn đề bài")
        self.resize(1000, 700)
        self.result_data = None
        self.questions = [dict(q) for q in exercise["questions"]] if exercise else []
        self.selected = -1
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(16)
        heading = QLabel("Thiết kế nhiệm vụ học tập")
        heading.setObjectName("sectionTitle")
        layout.addWidget(heading)
        form = QFormLayout()
        self.title_edit = QLineEdit(exercise["title"] if exercise else "")
        self.subject_edit = QLineEdit(exercise["subject"] if exercise else "")
        self.minutes = minute_spin(exercise["minutes"] if exercise else 15)
        self.minutes.setEnabled(not shared_reward)
        if shared_reward:
            self.minutes.setToolTip("Đang sử dụng thời gian thưởng chung.")
        self.visible = QCheckBox("Hiển thị cho con")
        self.visible.setChecked(exercise["visible"] if exercise else True)
        self.title_edit.setPlaceholderText("Ví dụ: Khám phá phân số")
        self.subject_edit.setPlaceholderText("Ví dụ: Toán 6")
        form.addRow("Tên đề", self.title_edit)
        form.addRow("Môn học", self.subject_edit)
        form.addRow("Thưởng riêng của đề" if not shared_reward else
                    "Thưởng riêng (đang dùng mức chung)", self.minutes)
        form.addRow(self.visible)
        layout.addLayout(form)
        body = QHBoxLayout()
        left = QVBoxLayout()
        self.question_list = QListWidget()
        left.addWidget(self.question_list)
        button("Thêm câu", self.add_question, left)
        button("Xóa câu đang chọn", self.remove_question, left).setObjectName("danger")
        body.addLayout(left, 1)
        fields = QWidget()
        right = QFormLayout(fields)
        self.kind = QComboBox()
        self.kind.addItem("Trắc nghiệm", "choice")
        self.kind.addItem("Trả lời ngắn", "short")
        self.kind.addItem("Tự luận · cha mẹ duyệt", "essay")
        self.prompt = QTextEdit()
        self.choices = QTextEdit()
        self.choices.setPlaceholderText("Mỗi lựa chọn một dòng (2–10 dòng)")
        self.correct = QSpinBox()
        self.correct.setRange(1, 10)
        self.accepted = QTextEdit()
        self.accepted.setPlaceholderText("Mỗi đáp án chấp nhận một dòng; không phân biệt hoa thường.")
        self.solution = QTextEdit()
        self.solution.setPlaceholderText(
            "Lời giải / đáp án mẫu (tùy chọn). Chỉ cha mẹ thấy khi duyệt bài, con không thấy."
        )
        right.addRow("Loại câu hỏi", self.kind)
        right.addRow("Nội dung", self.prompt)
        right.addRow("Lựa chọn (trắc nghiệm)", self.choices)
        right.addRow("Số thứ tự đáp án đúng", self.correct)
        right.addRow("Đáp án (trả lời ngắn)", self.accepted)
        right.addRow("Lời giải (tùy chọn)", self.solution)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(fields)
        body.addWidget(scroll, 3)
        layout.addLayout(body)
        self.kind.currentIndexChanged.connect(self.update_fields)
        self.question_list.currentRowChanged.connect(self.select_question)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save |
                                   QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        if not self.questions:
            self.questions.append({"kind": "short", "prompt": "", "accepted": []})
        self.rebuild_list(0)

    def update_fields(self):
        kind = self.kind.currentData()
        self.choices.setEnabled(kind == "choice")
        self.correct.setEnabled(kind == "choice")
        self.accepted.setEnabled(kind == "short")

    def collect_current(self):
        if self.selected < 0:
            return
        question = {"kind": self.kind.currentData(), "prompt": self.prompt.toPlainText().strip()}
        if question["kind"] == "choice":
            question["choices"] = self.choices.toPlainText().splitlines()
            question["correct"] = self.correct.value() - 1
        elif question["kind"] == "short":
            question["accepted"] = self.accepted.toPlainText().splitlines()
        solution = self.solution.toPlainText().strip()
        if solution:
            question["solution"] = solution
        self.questions[self.selected] = question

    def select_question(self, index):
        self.collect_current()
        self.selected = index
        if index < 0:
            return
        question = self.questions[index]
        self.kind.setCurrentIndex(self.kind.findData(question["kind"]))
        self.prompt.setPlainText(question["prompt"])
        self.choices.setPlainText("\n".join(question.get("choices", [])))
        self.correct.setValue(question.get("correct", 0) + 1)
        self.accepted.setPlainText("\n".join(question.get("accepted", [])))
        self.solution.setPlainText(question.get("solution", ""))
        self.update_fields()

    def rebuild_list(self, index):
        self.selected = -1
        self.question_list.blockSignals(True)
        self.question_list.clear()
        self.question_list.addItems([f"Câu {i + 1}" for i in range(len(self.questions))])
        self.question_list.blockSignals(False)
        self.question_list.setCurrentRow(index)

    def add_question(self):
        self.collect_current()
        self.questions.append({"kind": "short", "prompt": "", "accepted": []})
        self.rebuild_list(len(self.questions) - 1)

    @guarded
    def remove_question(self):
        if len(self.questions) <= 1:
            raise ValueError("Đề bài phải có ít nhất một câu.")
        index = self.question_list.currentRow()
        if index < 0:
            raise ValueError("Hãy chọn câu hỏi.")
        self.questions.pop(index)
        self.rebuild_list(min(index, len(self.questions) - 1))

    @guarded
    def save(self):
        self.collect_current()
        if not self.title_edit.text().strip():
            raise ValueError("Cần nhập tên đề bài.")
        validate_questions(self.questions)
        self.result_data = {
            "title": self.title_edit.text(), "subject": self.subject_edit.text(),
            "visible": self.visible.isChecked(), "minutes": self.minutes.value(),
            "questions": self.questions,
        }
        self.accept()


class ExerciseDialog(QDialog):
    def __init__(self, parent, store: Store, exercise: dict):
        super().__init__(parent)
        self.setWindowTitle(exercise["title"])
        self.resize(850, 700)
        self.store = store
        self.exercise = exercise
        self.outcome = None
        self.inputs = []
        attempts = store.reward_progress()["tasks"][f"exercise:{exercise['id']}"]["attempts"]
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(16)
        intro = QLabel(
            f"{exercise['title']} · Thưởng {store.reward_minutes(exercise['minutes'])} phút\n"
            f"Em còn {MAX_EXERCISE_ATTEMPTS - attempts} lần nộp đề này. "
            "Cần đúng ít nhất một nửa số câu để hoàn thành. Tự luận sẽ chờ cha mẹ duyệt."
        )
        intro.setObjectName("sectionTitle")
        intro.setWordWrap(True)
        intro.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(intro)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        content = QWidget()
        questions_layout = QVBoxLayout(content)
        questions_layout.setSpacing(16)
        for index, question in enumerate(exercise["questions"]):
            card = QFrame()
            card.setObjectName("questionCard")
            card_layout = QVBoxLayout(card)
            card_layout.setContentsMargins(18, 18, 18, 18)
            card_layout.setSpacing(12)
            label = QLabel(f"Câu {index + 1}. {question['prompt']}")
            label.setStyleSheet("font-weight: 700;color: orange")
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setWordWrap(True)
            card_layout.addWidget(label)
            if question["kind"] == "choice":
                widget = QComboBox()
                widget.addItem("— Chọn đáp án —", -1)
                for number, choice in enumerate(question["choices"]):
                    widget.addItem(choice, number)
            elif question["kind"] == "short":
                widget = QLineEdit()
                widget.setPlaceholderText("Nhập câu trả lời của em...")
            else:
                widget = QTextEdit()
                widget.setPlaceholderText("Trình bày bài làm của em tại đây...")
                widget.setMaximumHeight(180)
            card_layout.addWidget(widget)
            questions_layout.addWidget(card)
            self.inputs.append(widget)
        questions_layout.addStretch()
        scroll.setWidget(content)
        layout.addWidget(scroll)
        actions = QHBoxLayout()
        button("Nộp bài", self.submit, actions).setObjectName("primary")
        button("Quay lại", self.reject, actions)
        layout.addLayout(actions)

    @guarded
    def submit(self):
        answers = []
        for widget in self.inputs:
            if isinstance(widget, QComboBox):
                answers.append(widget.currentData())
            elif isinstance(widget, QLineEdit):
                answers.append(widget.text())
            else:
                answers.append(widget.toPlainText())
        outcome = self.store.submit(self.exercise["id"], answers)
        score = (
            f"Số câu được chấm tự động đúng: "
            f"{outcome['correct_count']}/{outcome['total_questions']} câu trong đề."
        )
        essay_note = (
            f" Em đã trả lời {outcome['essay_answered_count']} câu tự luận."
            if outcome["essay_answered_count"] else ""
        )
        if outcome["status"] == "incorrect":
            QMessageBox.information(
                self, "Chưa đạt 50%",
                f"{score}{essay_note}\nEm chưa được thưởng vì chưa đạt 50% tổng số câu. "
                "Hãy chọn đề khác để làm.",
            )
        elif outcome["status"] == "pending":
            QMessageBox.information(
                self, "Đã nộp bài",
                f"{score}{essay_note}\nBài có câu tự luận đang chờ cha mẹ duyệt; "
                "thời gian thưởng sẽ được cộng sau khi duyệt.",
            )
        else:
            QMessageBox.information(
                self, "Hoàn thành đề",
                f"{score}\nĐã đạt ngưỡng 50% bằng câu được chấm tự động, "
                "không cần cha mẹ duyệt. Em được thưởng thêm "
                f"{outcome['minutes']} phút.",
            )
        self.outcome = outcome
        self.accept()


class AILessonEditorDialog(QDialog):
    def __init__(self, parent, store: Store, lesson: dict | None = None, *, shared_reward: bool = False):
        super().__init__(parent)
        self.setWindowTitle("Thiết lập bài học với AI")
        self.resize(900, 680)
        self.store = store
        self.lesson = lesson
        self.result_data = None
        self.question_bank = list(lesson["question_bank"]) if lesson else []

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(14)

        heading = QLabel("Thiết kế bài học tương tác với Gia sư AI")
        heading.setObjectName("sectionTitle")
        layout.addWidget(heading)

        form = QFormLayout()
        self.title_edit = QLineEdit(lesson["title"] if lesson else "")
        self.title_edit.setPlaceholderText("Ví dụ: Bài 1: Tập hợp - Toán lớp 6")
        self.subject_edit = QLineEdit(lesson["subject"] if lesson else "Toán lớp 6")
        self.subject_edit.setPlaceholderText("Ví dụ: Toán lớp 6")

        default_target = store.settings().get("ai_target_questions", 10)
        self.target_questions = QSpinBox()
        self.target_questions.setRange(1, 100)
        self.target_questions.setSuffix(" câu đúng")
        self.target_questions.setValue(lesson["target_questions"] if lesson else default_target)

        self.minutes = minute_spin(lesson["minutes"] if lesson else 15)
        self.minutes.setEnabled(not shared_reward)
        if shared_reward:
            self.minutes.setToolTip("Đang sử dụng thời gian thưởng chung.")

        self.visible = QCheckBox("Hiển thị bài học này cho con chọn")
        self.visible.setChecked(lesson["visible"] if lesson else True)

        self.order_combo = QComboBox()
        self.order_combo.addItem("Ngẫu nhiên (Mỗi lần làm bài nhảy câu hỏi như đề mới)", True)
        self.order_combo.addItem("Theo thứ tự (Hết câu 1 đến câu 2, câu 3...)", False)
        is_random = lesson.get("random_order", True) if lesson else True
        self.order_combo.setCurrentIndex(0 if is_random else 1)

        self.description_edit = QTextEdit()
        self.description_edit.setPlaceholderText(
            "Nhập nội dung tóm tắt kiến thức, công thức hoặc tải nội dung từ tệp tài liệu / sách giáo khoa (.txt, .md)...\n"
            "AI sẽ dựa sát vào kiến thức này để đặt câu hỏi, kiểm tra đáp án và giảng bài cho con."
        )
        if lesson:
            self.description_edit.setPlainText(lesson.get("description", ""))
        self.description_edit.setMinimumHeight(140)

        doc_row = QHBoxLayout()
        button("Tải tài liệu từ tệp (.txt, .md)...", self.load_document, doc_row)
        button("Dùng Gemini tạo sẵn lô 15 câu hỏi (Tiết kiệm chi phí)", self.pregenerate_questions, doc_row).setObjectName("primary")
        doc_row.addStretch()

        self.bank_status = QLabel()
        self.bank_status.setObjectName("rewardSummary")
        self.update_bank_status()

        bank_actions = QHBoxLayout()
        button("Xóa ngân hàng câu hỏi đã lưu", self.clear_bank, bank_actions).setObjectName("danger")
        bank_actions.addStretch()

        form.addRow("Tên bài học", self.title_edit)
        form.addRow("Môn / Lớp", self.subject_edit)
        form.addRow("Số câu trả lời đúng để thưởng", self.target_questions)
        form.addRow(
            "Thưởng riêng của bài" if not shared_reward else "Thưởng riêng (đang dùng mức chung)",
            self.minutes,
        )
        form.addRow("Thứ tự ra câu hỏi", self.order_combo)
        form.addRow(self.visible)
        form.addRow("Tài liệu / Kiến thức bài học", self.description_edit)
        form.addRow("Công cụ tối ưu AI", doc_row)
        form.addRow("Ngân hàng câu hỏi lưu sẵn", self.bank_status)
        form.addRow("", bank_actions)
        layout.addLayout(form)

        note = QLabel(
            "Mẹo tiết kiệm chi phí Gemini API:\n"
            "• Khi bấm 'Dùng Gemini tạo sẵn lô 15 câu hỏi', chương trình chỉ gọi API đúng 1 lần để biên soạn "
            "cả bộ câu hỏi kèm đáp án và lời giải chi tiết từ tài liệu bạn nhập, sau đó lưu vào máy.\n"
            "• Khi học sinh học bài, phần mềm ưu tiên lấy câu hỏi từ kho lưu sẵn (tốc độ tức thì, 0 tốn phí). "
            "Nếu học sinh trả lời sai, AI sẽ giải thích chi tiết, không tính điểm câu đó và đưa ra câu hỏi tương tự."
        )
        note.setWordWrap(True)
        note.setObjectName("hint")
        layout.addWidget(note)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def update_bank_status(self):
        self.bank_status.setText(
            f"Hiện có {len(self.question_bank)} câu hỏi đã được biên soạn và lưu sẵn trong bài học này."
        )

    @guarded
    def load_document(self):
        path, _ = QFileDialog.getOpenFileName(
            self,
            "Chọn tệp tài liệu bài học / sách giáo khoa",
            "",
            "Tài liệu văn bản (*.txt *.md *.json);;Tất cả tệp (*.*)",
        )
        if not path:
            return
        content = ai_tutor.extract_document_text(Path(path))
        current = self.description_edit.toPlainText().strip()
        if current:
            self.description_edit.setPlainText(current + "\n\n" + content)
        else:
            self.description_edit.setPlainText(content)
        QMessageBox.information(
            self,
            "Đã tải tài liệu",
            f"Đã nạp {len(content)} ký tự nội dung tài liệu vào bài học.\n"
            "Bạn có thể bấm 'Dùng Gemini tạo sẵn lô 15 câu hỏi' để AI xử lý tài liệu này ngay.",
        )

    @guarded
    def pregenerate_questions(self):
        title = self.title_edit.text().strip()
        if not title:
            raise ValueError("Hãy nhập Tên bài học trước khi tạo câu hỏi với Gemini.")
        settings = self.store.settings()
        api_key = settings.get("gemini_api_key", "").strip()
        model = settings.get("gemini_model", ai_tutor.DEFAULT_GEMINI_MODEL)
        temp_lesson = {
            "title": title,
            "subject": self.subject_edit.text().strip() or "Toán lớp 6",
            "description": self.description_edit.toPlainText().strip(),
        }
        avoid = [q["prompt"] for q in self.question_bank]
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            generated = ai_tutor.generate_question_batch(
                api_key, temp_lesson, count=15, model=model, avoid_prompts=avoid
            )
        finally:
            QApplication.restoreOverrideCursor()
        existing_prompts = {q["prompt"].strip().casefold() for q in self.question_bank}
        added = 0
        for q in generated:
            key = q["prompt"].strip().casefold()
            if key not in existing_prompts:
                self.question_bank.append(q)
                existing_prompts.add(key)
                added += 1
        self.update_bank_status()
        QMessageBox.information(
            self,
            "Đã tạo câu hỏi thành công",
            f"Gemini đã biên soạn và bổ sung {added} câu hỏi mới (tổng cộng {len(self.question_bank)} câu).\n"
            "Hãy bấm Lưu để hoàn tất.",
        )

    def clear_bank(self):
        self.question_bank = []
        self.update_bank_status()

    @guarded
    def save(self):
        title = self.title_edit.text().strip()
        if not title:
            raise ValueError("Cần nhập tên bài học AI.")
        self.result_data = {
            "title": title,
            "subject": self.subject_edit.text().strip() or "Toán lớp 6",
            "description": self.description_edit.toPlainText().strip(),
            "visible": self.visible.isChecked(),
            "target_questions": self.target_questions.value(),
            "minutes": self.minutes.value(),
            "question_bank": self.question_bank,
            "random_order": bool(self.order_combo.currentData()),
        }
        self.accept()


class AILessonTableWidget(QTableWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setColumnCount(7)
        self.setHorizontalHeaderLabels(
            ["STT", "Hiển thị", "Môn / Lớp", "Tên bài học", "Thứ tự câu hỏi", "Mục tiêu", "Kho câu hỏi"]
        )
        self.setShowGrid(True)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.verticalHeader().setVisible(False)
        self.horizontalHeader().setHighlightSections(False)
        self.setColumnWidth(0, 48)
        self.setColumnWidth(1, 78)
        self.setColumnWidth(2, 105)
        self.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.setColumnWidth(4, 120)
        self.setColumnWidth(5, 95)
        self.setColumnWidth(6, 105)

    def setCurrentRow(self, row: int):
        if 0 <= row < self.rowCount():
            self.setCurrentCell(row, 0)
            self.selectRow(row)
        else:
            self.clearSelection()

    def clear(self):
        self.setRowCount(0)


class AIStudyDialog(QDialog):
    """
    Giao diện Học bài với AI dành cho học sinh:
    - Chọn bài học từ danh sách các bài cha mẹ đã bật hiển thị.
    - AI đưa ra từng câu hỏi:
      + Trả lời đúng: +1 câu vào tiến độ. Khi đạt đủ số câu mục tiêu (ví dụ 10 câu) -> thưởng ngay thời gian máy tính!
      + Trả lời sai: AI giải thích chi tiết từng bước, câu đó KHÔNG được tính điểm, và AI đưa ra câu hỏi tương tự khác.
    """

    def __init__(self, parent, store: Store, initial_lesson_id: int | None = None):
        super().__init__(parent)
        self.setWindowTitle("Học bài với Gia sư AI")
        self.resize(920, 720)
        self.store = store
        self.outcome = None
        self.lessons = store.ai_lessons(visible_only=True)
        self.current_lesson: dict | None = None
        self.current_question: dict | None = None
        self.question_queue: list[dict] = []
        self.asked_prompts: set[str] = set()
        self.correct_count = 0
        self.target_count = 10
        self.awaiting_next = False

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(14)

        top_bar = QHBoxLayout()
        lesson_label = QLabel("Chọn bài học:")
        lesson_label.setObjectName("sectionTitle")
        top_bar.addWidget(lesson_label)

        self.lesson_combo = QComboBox()
        progress = store.reward_progress()
        first_available_index = -1
        for idx, lesson in enumerate(self.lessons):
            reward_min = store.reward_minutes(lesson["minutes"])
            task_state = progress["tasks"].get(f"ai_lesson:{lesson['id']}", {})
            order_text = "Ngẫu nhiên" if lesson.get("random_order", True) else "Theo thứ tự"
            if task_state.get("attempt_limit_reached"):
                label = (
                    f"🔒 [Đã hoàn thành trong vòng này - Hãy chọn bài khác] "
                    f"{lesson['subject']} · {lesson['title']}"
                )
            else:
                if first_available_index == -1:
                    first_available_index = idx
                label = (
                    f"{lesson['subject']} · {lesson['title']} "
                    f"({order_text} · Đúng {lesson['target_questions']} câu -> +{reward_min} phút)"
                )
            self.lesson_combo.addItem(label, lesson["id"])
            if task_state.get("attempt_limit_reached"):
                model_item = self.lesson_combo.model().item(idx)
                if model_item is not None:
                    model_item.setEnabled(False)
        if first_available_index >= 0:
            self.lesson_combo.setCurrentIndex(first_available_index)
        top_bar.addWidget(self.lesson_combo, 1)
        self.start_lesson_btn = button("Bắt đầu bài học này", self.start_selected_lesson, top_bar)
        self.start_lesson_btn.setObjectName("primary")
        layout.addLayout(top_bar)

        self.progress_banner = QLabel()
        self.progress_banner.setObjectName("rewardSummary")
        self.progress_banner.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.progress_banner)

        question_card = QFrame()
        question_card.setObjectName("questionCard")
        card_layout = QVBoxLayout(question_card)
        card_layout.setContentsMargins(20, 18, 20, 18)
        card_layout.setSpacing(12)

        self.question_title = QLabel("Câu hỏi của Gia sư AI:")
        self.question_title.setStyleSheet("font-weight: 700; color: #ffb454; font-size: 16px;")
        card_layout.addWidget(self.question_title)

        self.question_prompt = QLabel()
        self.question_prompt.setWordWrap(True)
        self.question_prompt.setTextFormat(Qt.TextFormat.PlainText)
        self.question_prompt.setStyleSheet("font-size: 16px; line-height: 1.4;")
        card_layout.addWidget(self.question_prompt)

        self.choice_box = QComboBox()
        self.choice_box.setVisible(False)
        card_layout.addWidget(self.choice_box)

        self.short_input = QLineEdit()
        self.short_input.setPlaceholderText("Nhập đáp án hoặc kết quả bài làm của em tại đây...")
        self.short_input.returnPressed.connect(self.on_primary_action)
        card_layout.addWidget(self.short_input)

        layout.addWidget(question_card)

        feedback_label = QLabel("Lời giảng & Nhận xét của Gia sư AI:")
        feedback_label.setObjectName("sectionTitle")
        layout.addWidget(feedback_label)

        self.feedback_box = QTextEdit()
        self.feedback_box.setReadOnly(True)
        self.feedback_box.setPlaceholderText(
            "Sau khi em gửi câu trả lời, Gia sư AI sẽ kiểm tra và giải thích chi tiết tại đây..."
        )
        layout.addWidget(self.feedback_box, 1)

        actions = QHBoxLayout()
        self.action_button = button("Kiểm tra đáp án", self.on_primary_action, actions)
        self.action_button.setObjectName("primary")
        self.next_button = button("Câu hỏi tiếp theo →", self.load_next_question, actions)
        self.next_button.setEnabled(False)
        button("Quay lại màn hình chính", self.reject, actions)
        layout.addLayout(actions)

        if initial_lesson_id is not None:
            idx = self.lesson_combo.findData(initial_lesson_id)
            if idx >= 0:
                self.lesson_combo.setCurrentIndex(idx)

        if self.lessons:
            self.start_selected_lesson()
        else:
            self.progress_banner.setText("Chưa có bài học AI nào được bật hiển thị.")
            self.action_button.setEnabled(False)

    def update_progress_banner(self):
        if not self.current_lesson:
            return
        reward_min = self.store.reward_minutes(self.current_lesson["minutes"])
        order_text = "Ngẫu nhiên" if self.current_lesson.get("random_order", True) else "Theo thứ tự"
        ai_round = self.store.reward_progress().get("ai_round", 1)
        self.progress_banner.setText(
            f"Vòng AI {ai_round}  ·  Bài: {self.current_lesson['title']} ({order_text})  ·  "
            f"Tiến độ: {self.correct_count} / {self.target_count} câu đúng  ·  "
            f"Thưởng: +{reward_min} phút"
        )

    @guarded
    def start_selected_lesson(self):
        if not self.lessons:
            return
        lesson_id = self.lesson_combo.currentData()
        lesson = self.store.ai_lesson(lesson_id)
        self.store.require_reward(f"ai_lesson:{lesson['id']}")
        self.current_lesson = lesson
        self.correct_count = 0
        self.target_count = lesson["target_questions"]
        self.question_queue = list(lesson["question_bank"])
        if lesson.get("random_order", True):
            random.shuffle(self.question_queue)
        self.asked_prompts = set()
        self.feedback_box.clear()
        self.update_progress_banner()
        self.load_next_question()

    def _ensure_questions_available(self):
        if self.question_queue:
            return
        settings = self.store.settings()
        api_key = settings.get("gemini_api_key", "").strip()
        model = settings.get("gemini_model", ai_tutor.DEFAULT_GEMINI_MODEL)
        if api_key:
            batch_size = max(10, self.target_count - self.correct_count + 4)
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
            try:
                new_questions = ai_tutor.generate_question_batch(
                    api_key,
                    self.current_lesson,
                    count=batch_size,
                    model=model,
                    avoid_prompts=list(self.asked_prompts),
                )
            finally:
                QApplication.restoreOverrideCursor()
            self.store.append_ai_lesson_questions(self.current_lesson["id"], new_questions)
            self.current_lesson = self.store.ai_lesson(self.current_lesson["id"])
            for q in new_questions:
                if q["prompt"] not in self.asked_prompts:
                    self.question_queue.append(q)
            if not self.question_queue:
                self.question_queue.extend(new_questions)
        else:
            bank = self.current_lesson.get("question_bank", [])
            if not bank:
                raise ValueError(
                    "Bài học này chưa có câu hỏi lưu sẵn và cha mẹ chưa nhập Gemini API Key.\n"
                    "Hãy nhờ cha mẹ nhập Gemini API Key trong mục Quản lý -> Học với AI."
                )
            self.asked_prompts.clear()
            self.question_queue = list(bank)
            if self.current_lesson.get("random_order", True):
                random.shuffle(self.question_queue)

    @guarded
    def load_next_question(self):
        if not self.current_lesson:
            return
        self._ensure_questions_available()
        question = self.question_queue.pop(0)
        self.current_question = question
        self.asked_prompts.add(question["prompt"])
        self.awaiting_next = False

        self.question_title.setText(
            f"Câu hỏi (Mục tiêu câu đúng thứ {self.correct_count + 1}/{self.target_count}):"
        )
        self.question_prompt.setText(question["prompt"])

        if question["kind"] == "choice":
            self.choice_box.clear()
            self.choice_box.addItem("— Chọn đáp án của em —", -1)
            for idx, choice in enumerate(question["choices"]):
                self.choice_box.addItem(choice, idx)
            self.choice_box.setVisible(True)
            self.choice_box.setEnabled(True)
            self.short_input.setVisible(False)
        else:
            self.choice_box.setVisible(False)
            self.short_input.clear()
            self.short_input.setVisible(True)
            self.short_input.setEnabled(True)
            self.short_input.setFocus()

        self.action_button.setText("Kiểm tra đáp án")
        self.action_button.setEnabled(True)
        self.next_button.setEnabled(False)

    def on_primary_action(self):
        if self.awaiting_next:
            self.load_next_question()
        else:
            self.check_current_answer()

    @guarded
    def check_current_answer(self):
        if not self.current_lesson or not self.current_question:
            return
        q = self.current_question
        if q["kind"] == "choice":
            student_answer = self.choice_box.currentData()
        else:
            student_answer = self.short_input.text()

        is_correct, local_feedback = ai_tutor.check_answer_locally(q, student_answer)
        similar_question = None

        if not is_correct and q["kind"] == "short":
            settings = self.store.settings()
            api_key = settings.get("gemini_api_key", "").strip()
            model = settings.get("gemini_model", ai_tutor.DEFAULT_GEMINI_MODEL)
            if api_key:
                QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
                try:
                    ai_eval = ai_tutor.evaluate_and_explain_with_ai(
                        api_key,
                        self.current_lesson,
                        q,
                        str(student_answer),
                        model=model,
                    )
                    is_correct = ai_eval["correct"]
                    local_feedback = ai_eval["feedback"]
                    similar_question = ai_eval.get("similar_question")
                except ValueError:
                    # Fallback to local explanation if offline or quota exceeded
                    pass
                finally:
                    QApplication.restoreOverrideCursor()

            if not is_correct and not local_feedback:
                accepted_display = ", ".join(q.get("accepted", []))
                explanation = q.get("explanation", "")
                local_feedback = (
                    f"Câu trả lời '{student_answer}' chưa chính xác.\n"
                    f"Đáp án đúng là: {accepted_display}."
                )
                if explanation:
                    local_feedback += f"\n\nHướng dẫn cách giải:\n{explanation}"

        self.choice_box.setEnabled(False)
        self.short_input.setEnabled(False)

        if is_correct:
            self.correct_count += 1
            self.update_progress_banner()
            self.feedback_box.setPlainText(
                f"✅ CHÍNH XÁC! (+1 câu đúng · Đã đạt {self.correct_count}/{self.target_count} câu)\n\n"
                f"{local_feedback}"
            )
            if self.correct_count >= self.target_count:
                minutes = self.store.reward_ai_lesson(self.current_lesson["id"])
                self.outcome = {
                    "status": "rewarded",
                    "minutes": minutes,
                    "correct_count": self.correct_count,
                    "lesson_id": self.current_lesson["id"],
                }
                QMessageBox.information(
                    self,
                    "Hoàn thành xuất sắc bài học AI!",
                    f"Chúc mừng em đã trả lời đúng đủ {self.target_count} câu hỏi của bài:\n"
                    f"'{self.current_lesson['title']}'!\n\n"
                    f"Em được thưởng thêm {minutes} phút sử dụng máy tính.",
                )
                self.accept()
                return
        else:
            if similar_question:
                # Insert AI's custom similar question right at the front of the queue
                self.question_queue.insert(0, similar_question)
                self.store.append_ai_lesson_questions(
                    self.current_lesson["id"], [similar_question]
                )
            elif len(self.question_queue) == 0:
                # Re-queue current question at the end if no other questions left
                self.question_queue.append(q)
            self.feedback_box.setPlainText(
                f"❌ CHƯA ĐÚNG (Câu này không được tính điểm. Em hãy đọc kỹ lời giải bên dưới, "
                f"Gia sư AI sẽ đưa ra một câu hỏi tương tự để em thử lại nhé!)\n\n"
                f"{local_feedback}"
            )

        self.awaiting_next = True
        self.action_button.setText("Làm câu tiếp theo →")
        self.next_button.setEnabled(True)
        self.action_button.setFocus()


class ExerciseTableWidget(QTableWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setColumnCount(5)
        self.setHorizontalHeaderLabels(["STT", "Hiển thị", "Môn học", "Tên đề bài", "Thời gian"])
        self.setShowGrid(True)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.verticalHeader().setVisible(False)
        self.horizontalHeader().setHighlightSections(False)
        self.setColumnWidth(0, 55)
        self.setColumnWidth(1, 90)
        self.setColumnWidth(2, 120)
        self.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.setColumnWidth(4, 110)

    def item(self, row: int, column: int | None = None):
        if column is None:
            texts = []
            for col in range(self.columnCount()):
                cell = super().item(row, col)
                if cell:
                    texts.append(cell.text())
            return QTableWidgetItem(" | ".join(texts))
        return super().item(row, column)

    def setCurrentRow(self, row: int):
        if 0 <= row < self.rowCount():
            self.setCurrentCell(row, 0)
            self.selectRow(row)
        else:
            self.clearSelection()

    def clear(self):
        self.setRowCount(0)


class ParentDialog(QDialog):
    def __init__(self, parent, store: Store, data_dir: Path, available_update: dict | None = None):
        super().__init__(parent)
        self.setWindowTitle(f"Quản lý của cha mẹ · Kidsroom v{APP_VERSION}")
        self.resize(1000, 700)
        self.store = store
        self.data_dir = data_dir
        self.exit_requested = False
        self.submissions = []
        self.latest_update_info: dict | None = available_update
        self.update_check_worker: UpdateCheckWorker | None = None
        self.update_download_worker: UpdateDownloadWorker | None = None
        self.sync_upload_worker: SyncUploadWorker | None = None
        self.sync_download_worker: SyncDownloadWorker | None = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(18)
        heading = QLabel("Đồng hành cùng con")
        heading.setObjectName("heading")
        layout.addWidget(heading)
        subtitle = QLabel("Quản lý nhiệm vụ, duyệt bài và xây dựng thói quen học tập mỗi ngày.")
        subtitle.setObjectName("subtitle")
        subtitle.setWordWrap(True)
        layout.addWidget(subtitle)
        tabs = QTabWidget()
        layout.addWidget(tabs)
        self.build_reward_settings(tabs)
        self.build_settings(tabs)
        self.build_exercises(tabs)
        self.build_review(tabs)
        self.build_ai_tutor(tabs)
        self.build_updates(tabs)
        self.build_drive_sync(tabs)
        self.build_service_actions(layout)
        bottom = QHBoxLayout()
        button("Thu hồi thời gian thưởng", self.revoke, bottom).setObjectName("danger")
        button("Đổi mật khẩu", self.change_password, bottom)
        button("Đóng chương trình", self.close_application, bottom).setObjectName("danger")
        button("Đóng quản lý", self.accept, bottom).setObjectName("primary")
        layout.addLayout(bottom)
        self.refresh_exercises()
        self.refresh_pending()
        self.refresh_ai_lessons()

    def build_reward_settings(self, tabs):
        page = QWidget()
        form = QFormLayout(page)
        self.daily_reward_limit = QSpinBox()
        self.daily_reward_limit.setRange(0, 100)
        settings = self.store.settings()
        self.daily_reward_limit.setValue(settings["daily_reward_limit"])
        self.daily_reward_limit.setSuffix(" lần / ngày")
        form.addRow("Tổng số lần thưởng tối đa", self.daily_reward_limit)
        self.reward_minutes = minute_spin(settings["reward_minutes"] or 15)
        form.addRow("Thời gian mỗi lần thưởng", self.reward_minutes)
        self.reward_summary = QLabel()
        self.reward_summary.setObjectName("rewardSummary")
        form.addRow("Hôm nay", self.reward_summary)
        notes = QLabel(
            "Giới hạn này tính chung cho tất cả môn học và bài đánh máy.\n"
            "Mỗi đề có tối đa 2 lượt nộp; bài dưới 50% phải chuyển sang đề khác.\n"
            "Hoàn thành 2 lượt ở mọi đề đang hiển thị sẽ bắt đầu vòng mới.\n"
            "Đề ẩn không tính vào vòng làm đề; bài đánh máy vẫn tính trong giới hạn thưởng chung.\n"
            "Nhấn Lưu để dùng cùng một thời gian thưởng cho mọi đề và bài đánh máy.\n"
            "Trước khi lưu lần đầu, mỗi đề và bài đánh máy vẫn dùng số phút riêng.\n"
            "Bài tự luận đã nộp giữ số phút tại thời điểm nộp.\n"
            "Đặt 0 lượt để không cấp thêm thưởng. Thay đổi không xóa lượt hay giờ đã cấp."
        )
        notes.setWordWrap(True)
        notes.setObjectName("hint")
        form.addRow(notes)
        save = QPushButton("Lưu thiết lập thưởng")
        save.setObjectName("primary")
        save.clicked.connect(self.save_reward_settings)
        form.addRow(save)
        tabs.addTab(page, "Thời gian và lượt thưởng")
        self.refresh_reward_summary()

    def refresh_reward_summary(self):
        progress = self.store.reward_progress()
        self.reward_summary.setText(
            f"Đã nhận {progress['used']} / {progress['limit']} lần · Vòng {progress['round']}."
        )

    @guarded
    def save_reward_settings(self):
        self.store.configure({
            "daily_reward_limit": self.daily_reward_limit.value(),
            "reward_minutes": self.reward_minutes.value(),
        })
        self.typing_minutes.setEnabled(False)
        self.refresh_exercises()
        if hasattr(self, "ai_lesson_list"):
            self.refresh_ai_lessons()
        self.refresh_reward_summary()
        QMessageBox.information(self, "Đã lưu", "Thiết lập thưởng đã được lưu.")

    def build_settings(self, tabs):
        page = QWidget()
        form = QFormLayout(page)
        settings = self.store.settings()
        self.exe = QLineEdit(settings["typing_exe"])
        exe_row = QHBoxLayout()
        exe_row.addWidget(self.exe)
        button("Chọn .exe", self.choose_exe, exe_row)
        form.addRow("Phần mềm đánh máy", exe_row)
        self.template = QLineEdit(settings["typing_template"])
        template_row = QHBoxLayout()
        template_row.addWidget(self.template)
        button("Chọn ảnh mẫu", self.choose_template, template_row)
        form.addRow("Ảnh nhận diện hoàn thành", template_row)
        self.typing_minutes = minute_spin(settings["typing_minutes"])
        self.typing_minutes.setEnabled(settings["reward_minutes"] is None)
        self.typing_minutes.setToolTip("Khi đã lưu mức thưởng chung, ô này không được áp dụng.")
        form.addRow("Thưởng riêng (nếu chưa đặt mức chung)", self.typing_minutes)
        self.threshold = QDoubleSpinBox()
        self.threshold.setRange(0.7, 0.99)
        self.threshold.setSingleStep(0.01)
        self.threshold.setValue(settings["match_threshold"])
        form.addRow("Ngưỡng khớp ảnh", self.threshold)
        notes = QLabel(
            "Cắt ảnh chỉ giữ thông báo hoàn thành đặc trưng, không gồm điểm số thay đổi.\n"
            "Giữ nguyên DPI/zoom. Chỉ nhận diện cửa sổ .exe được chọn đang ở phía trước.\n"
            "Ảnh kết quả phải biến mất rồi xuất hiện lại trong 3 lần quét liên tiếp.\n"
            "Đánh máy cũng tính vào giới hạn lượt thưởng và mỗi vòng bài tập.\n"
            "Dữ liệu lưu cục bộ; không chụp ảnh lưu trữ hay gửi dữ liệu lên mạng."
        )
        notes.setWordWrap(True)
        notes.setObjectName("hint")
        form.addRow(notes)
        save = QPushButton("Lưu cấu hình")
        save.setObjectName("primary")
        save.clicked.connect(self.save_settings)
        form.addRow(save)
        tabs.addTab(page, "Đánh máy")

    def choose_exe(self):
        path, _ = QFileDialog.getOpenFileName(self, "Chọn phần mềm đánh máy", "", "Windows (*.exe)")
        if path:
            self.exe.setText(path)

    def choose_template(self):
        path, _ = QFileDialog.getOpenFileName(self, "Chọn ảnh hoàn thành", "",
                                             "Ảnh (*.png *.jpg *.jpeg *.bmp)")
        if path:
            self.template.setText(path)

    @guarded
    def save_settings(self):
        executable = self.exe.text().strip()
        template = self.template.text().strip()
        if bool(executable) != bool(template):
            raise ValueError("Cần chọn cả phần mềm và ảnh mẫu, hoặc để trống cả hai.")
        if executable:
            exe_path = Path(executable).resolve()
            if not exe_path.is_file() or exe_path.suffix.lower() != ".exe":
                raise ValueError("Hãy chọn tệp thực thi .exe hợp lệ.")
            executable = str(exe_path)
            load_template(template)
            source = Path(template).resolve()
            digest = hashlib.sha256(source.read_bytes()).hexdigest()[:16]
            destination = self.data_dir / "templates" / f"{digest}{source.suffix.lower()}"
            destination.parent.mkdir(exist_ok=True)
            if source != destination:
                shutil.copyfile(source, destination)
            template = str(destination)
        self.store.configure({
            "typing_exe": executable, "typing_template": template,
            "typing_minutes": self.typing_minutes.value(), "match_threshold": self.threshold.value(),
        })
        self.exe.setText(executable)
        self.template.setText(template)
        self.refresh_reward_summary()
        QMessageBox.information(self, "Đã lưu", "Cấu hình đã được lưu.")

    def build_exercises(self, tabs):
        page = QWidget()
        layout = QVBoxLayout(page)
        self.exercise_list = ExerciseTableWidget()
        self.exercise_list.cellDoubleClicked.connect(lambda row, col: self.edit_exercise())
        layout.addWidget(self.exercise_list, 1)
        actions = QHBoxLayout()
        button("Tạo đề", self.create_exercise, actions).setObjectName("primary")
        button("Sửa đề", self.edit_exercise, actions)
        button("Hiện / Ẩn đề", self.toggle_exercise, actions)
        button("Nhập đề từ JSON", self.import_exam, actions)
        button("Xuất đề ra JSON", self.export_exam, actions)
        layout.addLayout(actions)
        note = QLabel(
            "Đề thi là JSON gồm title, subject, minutes, visible và questions; "
            "mỗi câu có thể kèm lời giải (solution) để đối chiếu khi duyệt."
        )
        note.setWordWrap(True)
        note.setObjectName("hint")
        layout.addWidget(note)

        paste_label = QLabel("Dán nội dung JSON đề thi:")
        layout.addWidget(paste_label)
        self.json_paste_box = QTextEdit()
        self.json_paste_box.setPlaceholderText(
            'Dán nội dung JSON đề thi tại đây (hỗ trợ cả đối tượng {...} hoặc danh sách [{...}, ...])...\n'
            'Ví dụ: {"title": "Đề 15 phút", "subject": "Toán 6", "minutes": 15, "visible": true, "questions": [...]}'
        )
        self.json_paste_box.setMaximumHeight(110)
        layout.addWidget(self.json_paste_box)

        paste_actions = QHBoxLayout()
        button("Thêm đề từ nội dung JSON", self.import_exam_from_text, paste_actions).setObjectName("primary")
        button("Xóa ô nhập JSON", self.json_paste_box.clear, paste_actions)
        paste_actions.addStretch()
        layout.addLayout(paste_actions)

        tabs.addTab(page, "Kho đề bài")

    def refresh_exercises(self):
        selected = self.exercise_list.currentRow()
        self.all_exercises = self.store.exercises()
        self.exercise_list.clear()
        self.exercise_list.setRowCount(len(self.all_exercises))
        for row, exercise in enumerate(self.all_exercises):
            stt_item = QTableWidgetItem(str(row + 1))
            stt_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.exercise_list.setItem(row, 0, stt_item)

            is_visible = exercise["visible"]
            vis_item = QTableWidgetItem("Hiện" if is_visible else "Ẩn")
            vis_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            vis_item.setForeground(QColor("#4eedc4") if is_visible else QColor("#8390a6"))
            self.exercise_list.setItem(row, 1, vis_item)

            subj_item = QTableWidgetItem(exercise["subject"])
            subj_item.setTextAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
            self.exercise_list.setItem(row, 2, subj_item)

            title_item = QTableWidgetItem(exercise["title"])
            title_item.setTextAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
            self.exercise_list.setItem(row, 3, title_item)

            time_item = QTableWidgetItem(f"{self.store.reward_minutes(exercise['minutes'])} phút")
            time_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.exercise_list.setItem(row, 4, time_item)

        if self.all_exercises:
            target_row = max(0, min(selected, len(self.all_exercises) - 1)) if selected >= 0 else 0
            self.exercise_list.setCurrentRow(target_row)
        self.refresh_reward_summary()

    def selected_exercise(self):
        index = self.exercise_list.currentRow()
        if index < 0 or index >= len(self.all_exercises):
            raise ValueError("Hãy chọn một đề bài.")
        return self.all_exercises[index]

    @guarded
    def create_exercise(self):
        dialog = QuestionEditor(self, shared_reward=self.store.settings()["reward_minutes"] is not None)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.store.save_exercise(**dialog.result_data)
            self.refresh_exercises()

    @guarded
    def edit_exercise(self):
        exercise = self.selected_exercise()
        dialog = QuestionEditor(
            self, exercise, shared_reward=self.store.settings()["reward_minutes"] is not None
        )
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.store.save_exercise(**dialog.result_data, exercise_id=exercise["id"])
            self.refresh_exercises()

    @guarded
    def toggle_exercise(self):
        exercise = self.selected_exercise()
        self.store.set_visible(exercise["id"], not exercise["visible"])
        self.refresh_exercises()

    @guarded
    def import_exam(self):
        path, _ = QFileDialog.getOpenFileName(self, "Chọn tệp đề thi", "", "Đề thi JSON (*.json)")
        if not path:
            return
        self.store.import_exam_file(Path(path))
        self.refresh_exercises()
        QMessageBox.information(self, "Đã nhập đề", "Đề thi đã được thêm vào kho đề bài.")

    @guarded
    def import_exam_from_text(self):
        text = self.json_paste_box.toPlainText().strip()
        if not text:
            raise ValueError("Hãy dán nội dung JSON của đề thi vào ô văn bản.")
        saved_ids = self.store.import_exam_json(text)
        self.refresh_exercises()
        self.json_paste_box.clear()
        QMessageBox.information(
            self, "Đã thêm đề",
            f"Đã thêm thành công {len(saved_ids)} đề thi từ nội dung JSON."
        )

    @guarded
    def export_exam(self):
        exercise = self.selected_exercise()
        filename = "".join(
            "_" if char in '<>:"/\\|?*' else char for char in exercise["title"]
        ).strip(" .") or "de-thi"
        path, _ = QFileDialog.getSaveFileName(
            self, "Xuất đề thi", f"{filename}.json", "Đề thi JSON (*.json)"
        )
        if not path:
            return
        if Path(path).suffix.lower() != ".json":
            path = f"{path}.json"
        self.store.export_exam_file(exercise["id"], Path(path))
        QMessageBox.information(self, "Đã xuất đề", "Đề thi đã được xuất ra tệp JSON.")

    def build_review(self, tabs):
        page = QWidget()
        layout = QVBoxLayout(page)
        self.review_status = QLabel()
        self.review_status.setWordWrap(True)
        self.review_status.setObjectName("hint")
        layout.addWidget(self.review_status)
        self.pending_list = QListWidget()
        self.pending_list.currentRowChanged.connect(self.show_submission)
        self.pending_list.currentRowChanged.connect(self.update_review_actions)
        layout.addWidget(self.pending_list, 1)
        self.submission_text = QTextEdit()
        self.submission_text.setReadOnly(True)
        layout.addWidget(self.submission_text, 3)
        actions = QHBoxLayout()
        self.approve_review_button = button(
            "Duyệt bài và thưởng", lambda: self.review(True), actions
        )
        self.approve_review_button.setObjectName("primary")
        self.reject_review_button = button("Yêu cầu làm lại", lambda: self.review(False), actions)
        layout.addLayout(actions)
        tabs.addTab(page, "Duyệt bài")
        self.update_review_actions()

    def build_ai_tutor(self, tabs):
        page = QWidget()
        layout = QVBoxLayout(page)
        settings = self.store.settings()

        config_form = QFormLayout()
        api_row = QHBoxLayout()
        self.gemini_api_key = QLineEdit(settings.get("gemini_api_key", ""))
        self.gemini_api_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.gemini_api_key.setPlaceholderText("Nhập Gemini API Key (ví dụ AIzaSy...)")
        api_row.addWidget(self.gemini_api_key, 1)
        self.toggle_api_btn = button("Hiện / Ẩn", self.toggle_gemini_api_visibility, api_row)
        config_form.addRow("Gemini API Key", api_row)

        model_row = QHBoxLayout()
        self.gemini_model = QComboBox()
        current_model = settings.get("gemini_model", ai_tutor.DEFAULT_GEMINI_MODEL)
        for model_id, label in ai_tutor.GEMINI_MODELS:
            self.gemini_model.addItem(f"{label} ({model_id})", model_id)
        idx = self.gemini_model.findData(current_model)
        if idx >= 0:
            self.gemini_model.setCurrentIndex(idx)
        model_row.addWidget(self.gemini_model, 1)

        self.ai_target_questions = QSpinBox()
        self.ai_target_questions.setRange(1, 100)
        self.ai_target_questions.setSuffix(" câu đúng")
        self.ai_target_questions.setValue(settings.get("ai_target_questions", 10))
        model_row.addWidget(QLabel("Số câu đúng cần đạt:"))
        model_row.addWidget(self.ai_target_questions)
        button("Lưu cấu hình AI & Áp dụng số câu", self.save_ai_settings, model_row).setObjectName("primary")
        config_form.addRow("Model & Mục tiêu", model_row)
        layout.addLayout(config_form)

        self.ai_lesson_list = AILessonTableWidget()
        self.ai_lesson_list.cellDoubleClicked.connect(lambda row, col: self.edit_ai_lesson())
        layout.addWidget(self.ai_lesson_list, 1)

        actions = QHBoxLayout()
        button("Thêm bài học AI", self.create_ai_lesson, actions).setObjectName("primary")
        button("Sửa bài / Nạp tài liệu", self.edit_ai_lesson, actions)
        button("Hiện / Ẩn bài học", self.toggle_ai_lesson, actions)
        button("Đổi Ngẫu nhiên / Thứ tự", self.toggle_ai_lesson_order, actions)
        button("Tạo trước lô 15 câu hỏi bằng AI", self.pregenerate_for_selected_lesson, actions)
        button("Xóa bài học", self.delete_ai_lesson, actions).setObjectName("danger")
        layout.addLayout(actions)

        note = QLabel(
            "Cơ chế Học với AI & Tiết kiệm chi phí tối đa:\n"
            "• Khi con hoàn thành 1 bài học AI, bài đó sẽ tạm khóa trong vòng hiện tại để buộc con học sang bài khác; "
            "khi hoàn thành hết các bài đang hiển thị thì vòng mới tự động mở lại từ đầu.\n"
            "• Cha mẹ có thể chọn chế độ ra câu hỏi 'Ngẫu nhiên' (nhảy câu hỏi không theo thứ tự như một đề mới) "
            "hoặc 'Theo thứ tự' (lần lượt câu 1, câu 2...).\n"
            "• Có thể tải tài liệu/sách giáo khoa (.txt, .md) vào bài học và bấm 'Tạo trước lô 15 câu hỏi bằng AI': phần mềm chỉ gọi Gemini API 1 lần "
            "để biên soạn sẵn cả bộ câu hỏi + lời giải và lưu vào máy."
        )
        note.setWordWrap(True)
        note.setObjectName("hint")
        layout.addWidget(note)
        tabs.addTab(page, "Học với AI")

    def toggle_gemini_api_visibility(self):
        if self.gemini_api_key.echoMode() == QLineEdit.EchoMode.Password:
            self.gemini_api_key.setEchoMode(QLineEdit.EchoMode.Normal)
        else:
            self.gemini_api_key.setEchoMode(QLineEdit.EchoMode.Password)

    @guarded
    def save_ai_settings(self):
        target = self.ai_target_questions.value()
        self.store.configure({
            "gemini_api_key": self.gemini_api_key.text().strip(),
            "gemini_model": self.gemini_model.currentData(),
            "ai_target_questions": target,
        })
        # Also update existing lessons' target_questions so parent's setting applies right away
        for lesson in self.store.ai_lessons():
            self.store.save_ai_lesson(
                title=lesson["title"],
                subject=lesson["subject"],
                description=lesson["description"],
                visible=lesson["visible"],
                target_questions=target,
                minutes=lesson["minutes"],
                question_bank=lesson["question_bank"],
                lesson_id=lesson["id"],
                random_order=lesson.get("random_order", True),
            )
        self.refresh_ai_lessons()
        QMessageBox.information(
            self,
            "Đã lưu cấu hình AI",
            f"Đã lưu Gemini API Key, Model và áp dụng mục tiêu {target} câu đúng cho các bài học AI.",
        )

    def refresh_ai_lessons(self):
        selected = self.ai_lesson_list.currentRow()
        self.all_ai_lessons = self.store.ai_lessons()
        self.ai_lesson_list.clear()
        self.ai_lesson_list.setRowCount(len(self.all_ai_lessons))
        for row, lesson in enumerate(self.all_ai_lessons):
            stt_item = QTableWidgetItem(str(row + 1))
            stt_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.ai_lesson_list.setItem(row, 0, stt_item)

            is_visible = lesson["visible"]
            vis_item = QTableWidgetItem("Hiện" if is_visible else "Ẩn")
            vis_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            vis_item.setForeground(QColor("#4eedc4") if is_visible else QColor("#8390a6"))
            self.ai_lesson_list.setItem(row, 1, vis_item)

            subj_item = QTableWidgetItem(lesson["subject"])
            subj_item.setTextAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
            self.ai_lesson_list.setItem(row, 2, subj_item)

            title_item = QTableWidgetItem(lesson["title"])
            title_item.setTextAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
            self.ai_lesson_list.setItem(row, 3, title_item)

            is_random = lesson.get("random_order", True)
            order_item = QTableWidgetItem("Ngẫu nhiên" if is_random else "Theo thứ tự")
            order_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            order_item.setForeground(QColor("#ffb454") if is_random else QColor("#a7bdff"))
            self.ai_lesson_list.setItem(row, 4, order_item)

            target_item = QTableWidgetItem(f"{lesson['target_questions']} câu đúng")
            target_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.ai_lesson_list.setItem(row, 5, target_item)

            bank_item = QTableWidgetItem(f"{len(lesson['question_bank'])} câu sẵn")
            bank_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.ai_lesson_list.setItem(row, 6, bank_item)

        if self.all_ai_lessons:
            target_row = max(0, min(selected, len(self.all_ai_lessons) - 1)) if selected >= 0 else 0
            self.ai_lesson_list.setCurrentRow(target_row)

    def selected_ai_lesson(self) -> dict:
        index = self.ai_lesson_list.currentRow()
        if index < 0 or index >= len(self.all_ai_lessons):
            raise ValueError("Hãy chọn một bài học AI trong danh sách.")
        return self.all_ai_lessons[index]

    @guarded
    def create_ai_lesson(self):
        dialog = AILessonEditorDialog(
            self, self.store, shared_reward=self.store.settings()["reward_minutes"] is not None
        )
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.store.save_ai_lesson(**dialog.result_data)
            self.refresh_ai_lessons()

    @guarded
    def edit_ai_lesson(self):
        lesson = self.selected_ai_lesson()
        dialog = AILessonEditorDialog(
            self,
            self.store,
            lesson,
            shared_reward=self.store.settings()["reward_minutes"] is not None,
        )
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.store.save_ai_lesson(**dialog.result_data, lesson_id=lesson["id"])
            self.refresh_ai_lessons()

    @guarded
    def toggle_ai_lesson(self):
        lesson = self.selected_ai_lesson()
        self.store.set_ai_lesson_visible(lesson["id"], not lesson["visible"])
        self.refresh_ai_lessons()

    @guarded
    def toggle_ai_lesson_order(self):
        lesson = self.selected_ai_lesson()
        self.store.set_ai_lesson_random_order(lesson["id"], not lesson.get("random_order", True))
        self.refresh_ai_lessons()

    @guarded
    def delete_ai_lesson(self):
        lesson = self.selected_ai_lesson()
        if self.confirm("Xóa bài học AI", f"Bạn có chắc muốn xóa bài học '{lesson['title']}' không?"):
            self.store.delete_ai_lesson(lesson["id"])
            self.refresh_ai_lessons()

    @guarded
    def pregenerate_for_selected_lesson(self):
        lesson = self.selected_ai_lesson()
        api_key = self.gemini_api_key.text().strip() or self.store.settings().get("gemini_api_key", "")
        model = self.gemini_model.currentData() or self.store.settings().get(
            "gemini_model", ai_tutor.DEFAULT_GEMINI_MODEL
        )
        avoid = [q["prompt"] for q in lesson["question_bank"]]
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            generated = ai_tutor.generate_question_batch(
                api_key, lesson, count=15, model=model, avoid_prompts=avoid
            )
        finally:
            QApplication.restoreOverrideCursor()
        total = self.store.append_ai_lesson_questions(lesson["id"], generated)
        self.refresh_ai_lessons()
        QMessageBox.information(
            self,
            "Đã tạo lô câu hỏi AI",
            f"Gemini đã biên soạn xong lô câu hỏi mới cho bài '{lesson['title']}'.\n"
            f"Tổng số câu hỏi lưu sẵn trong bài này: {total} câu.",
        )

    def build_updates(self, tabs):
        page = QWidget()
        layout = QVBoxLayout(page)
        settings = self.store.settings()

        form = QFormLayout()
        version_lbl = QLabel(f"v{APP_VERSION}")
        version_lbl.setStyleSheet("font-weight: 700; color: #4eedc4;")
        form.addRow("Phiên bản đang cài đặt", version_lbl)

        self.auto_check_updates = QCheckBox("Tự động kiểm tra phiên bản mới khi khởi động chương trình")
        self.auto_check_updates.setChecked(bool(settings.get("auto_check_updates", True)))
        form.addRow(self.auto_check_updates)

        repo_row = QHBoxLayout()
        self.update_repo_edit = QLineEdit(settings.get("update_repo", updater.DEFAULT_UPDATE_REPO))
        self.update_repo_edit.setPlaceholderText("Ví dụ: anhquan7575/Kidsroom")
        repo_row.addWidget(self.update_repo_edit, 1)
        button("Lưu thiết lập cập nhật", self.save_update_settings, repo_row)
        form.addRow("Kho GitHub phát hành", repo_row)
        layout.addLayout(form)

        self.update_status_label = QLabel(
            "Bấm 'Kiểm tra cập nhật ngay' để kiểm tra phiên bản mới trên GitHub Releases."
        )
        self.update_status_label.setObjectName("rewardSummary")
        self.update_status_label.setWordWrap(True)
        layout.addWidget(self.update_status_label)

        self.update_progress = QProgressBar()
        self.update_progress.setRange(0, 100)
        self.update_progress.setValue(0)
        self.update_progress.setVisible(False)
        layout.addWidget(self.update_progress)

        self.update_notes = QTextEdit()
        self.update_notes.setReadOnly(True)
        self.update_notes.setPlaceholderText("Ghi chú phát hành (Release Notes) của phiên bản mới sẽ hiển thị tại đây...")
        layout.addWidget(self.update_notes, 1)

        actions = QHBoxLayout()
        self.check_update_button = button("Kiểm tra cập nhật ngay", self.check_updates_now, actions)
        self.check_update_button.setObjectName("primary")
        self.install_update_button = button("Tải và cập nhật tự động", self.download_and_install_update, actions)
        self.install_update_button.setObjectName("primary")
        self.install_update_button.setEnabled(False)
        self.open_release_button = button("Mở trang phát hành", self.open_release_page, actions)
        actions.addStretch()
        layout.addLayout(actions)

        note = QLabel(
            "Cơ chế cập nhật tự động:\n"
            "• Khi có phiên bản mới phát hành trên GitHub Releases, phần mềm sẽ thông báo cho cha mẹ ở góc trên.\n"
            "• Khi bấm 'Tải và cập nhật tự động', Kidsroom sẽ tải gói mới, tự động giữ nguyên toàn bộ dữ liệu học tập "
            "(thư mục data/), thay thế tệp chương trình và khởi động lại phiên bản mới."
        )
        note.setWordWrap(True)
        note.setObjectName("hint")
        layout.addWidget(note)

        tab_title = "Cập nhật (Mới!)" if (self.latest_update_info and self.latest_update_info.get("has_update")) else "Cập nhật"
        tabs.addTab(page, tab_title)
        if self.latest_update_info:
            self._apply_update_check_result(self.latest_update_info)

    @guarded
    def save_update_settings(self):
        repo = self.update_repo_edit.text().strip() or updater.DEFAULT_UPDATE_REPO
        updater._validate_repo(repo)
        self.store.configure({
            "auto_check_updates": self.auto_check_updates.isChecked(),
            "update_repo": repo,
        })
        self.update_repo_edit.setText(repo)
        QMessageBox.information(self, "Đã lưu", "Thiết lập cập nhật tự động đã được lưu.")

    @guarded
    def check_updates_now(self):
        if self.update_check_worker and self.update_check_worker.isRunning():
            return
        repo = self.update_repo_edit.text().strip() or updater.DEFAULT_UPDATE_REPO
        updater._validate_repo(repo)
        self.check_update_button.setEnabled(False)
        self.install_update_button.setEnabled(False)
        self.update_status_label.setText("Đang kiểm tra phiên bản mới từ GitHub...")
        worker = UpdateCheckWorker(repo, self)
        worker.finished_check.connect(self._on_update_check_finished)
        worker.failed.connect(self._on_update_check_failed)
        self.update_check_worker = worker
        worker.start()

    def _apply_update_check_result(self, info: dict):
        self.latest_update_info = info
        self.update_status_label.setText(info.get("message", ""))
        notes = info.get("release_notes") or ""
        if info.get("has_update"):
            asset_info = info.get("asset_name") or "Chưa có tệp Windows .zip đính kèm"
            header = f"Phiên bản mới: v{info['latest_version']} ({info.get('release_name', '')})\nTệp cập nhật: {asset_info}\n\n"
            self.update_notes.setPlainText(header + (notes or "Không có ghi chú phát hành."))
            self.install_update_button.setEnabled(bool(info.get("download_url")))
        else:
            self.update_notes.setPlainText(notes)
            self.install_update_button.setEnabled(False)

    def _on_update_check_finished(self, info: dict):
        self.check_update_button.setEnabled(True)
        self._apply_update_check_result(info)

    def _on_update_check_failed(self, error_text: str):
        self.check_update_button.setEnabled(True)
        self.update_status_label.setText(f"Lỗi kiểm tra cập nhật: {error_text}")

    @guarded
    def download_and_install_update(self):
        info = self.latest_update_info
        if not info or not info.get("has_update") or not info.get("download_url"):
            raise ValueError("Chưa có gói cập nhật hợp lệ để tải.")
        if self.update_download_worker and self.update_download_worker.isRunning():
            return
        dest_dir = self.data_dir / "updates"
        dest_file = dest_dir / (info.get("asset_name") or f"Kidsroom-{info['latest_version']}-Windows-x64.zip")
        self.check_update_button.setEnabled(False)
        self.install_update_button.setEnabled(False)
        self.update_progress.setValue(0)
        self.update_progress.setVisible(True)
        self.update_status_label.setText(f"Đang tải phiên bản v{info['latest_version']}...")
        worker = UpdateDownloadWorker(info["download_url"], dest_file, self)
        worker.progress.connect(self._on_update_download_progress)
        worker.completed.connect(self._on_update_download_completed)
        worker.failed.connect(self._on_update_download_failed)
        self.update_download_worker = worker
        worker.start()

    def _on_update_download_progress(self, downloaded: int, total: int):
        if total > 0:
            percent = min(100, int(downloaded * 100 / total))
            self.update_progress.setRange(0, 100)
            self.update_progress.setValue(percent)
            self.update_status_label.setText(
                f"Đang tải bản cập nhật: {downloaded / (1024 * 1024):.1f} / {total / (1024 * 1024):.1f} MB ({percent}%)"
            )
        else:
            self.update_progress.setRange(0, 0)
            self.update_status_label.setText(
                f"Đang tải bản cập nhật: {downloaded / (1024 * 1024):.1f} MB..."
            )

    @guarded
    def _on_update_download_completed(self, saved_path_str: str):
        self.update_progress.setRange(0, 100)
        self.update_progress.setValue(100)
        saved_path = Path(saved_path_str)
        if updater.current_install_dir() is None:
            self.check_update_button.setEnabled(True)
            self.install_update_button.setEnabled(True)
            self.update_status_label.setText(f"Đã tải xong tệp cập nhật tại: {saved_path}")
            QMessageBox.information(
                self,
                "Đã tải xong bản cập nhật",
                f"Đã tải bản cập nhật về:\n{saved_path}\n\n"
                "Vì bạn đang chạy Kidsroom trực tiếp từ mã nguồn Python (chưa đóng gói .exe), "
                "bạn có thể giải nén tệp này hoặc chạy git pull để cập nhật.",
            )
            return

        self.update_status_label.setText("Đang chuẩn bị cài đặt bản cập nhật và khởi động lại...")
        updater.launch_windows_updater(saved_path, self.data_dir / "updates")
        QMessageBox.information(
            self,
            "Sẵn sàng cập nhật",
            "Bản cập nhật đã được tải xong. Kidsroom sẽ đóng lại trong giây lát để cập nhật "
            "và tự động khởi động lại phiên bản mới!",
        )
        self.exit_requested = True
        self.service_timer.stop()
        if self.parent() and hasattr(self.parent(), "shutdown"):
            self.parent().shutdown()
        self.accept()

    def _on_update_download_failed(self, error_text: str):
        self.update_progress.setVisible(False)
        self.check_update_button.setEnabled(True)
        self.install_update_button.setEnabled(bool(self.latest_update_info and self.latest_update_info.get("download_url")))
        self.update_status_label.setText(f"Tải bản cập nhật thất bại: {error_text}")

    @guarded
    def open_release_page(self):
        repo = self.update_repo_edit.text().strip() or updater.DEFAULT_UPDATE_REPO
        url = (
            self.latest_update_info.get("release_url")
            if self.latest_update_info and self.latest_update_info.get("release_url")
            else f"https://github.com/{repo}/releases"
        )
        webbrowser.open(url)

    def build_drive_sync(self, tabs):
        page = QWidget()
        layout = QVBoxLayout(page)
        settings = self.store.settings()

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        container = QWidget()
        inner = QVBoxLayout(container)
        inner.setSpacing(14)

        # Section 1: Parent uploads to Google Drive
        parent_card = QFrame()
        parent_card.setObjectName("questionCard")
        parent_layout = QVBoxLayout(parent_card)
        parent_layout.setContentsMargins(16, 14, 16, 14)
        p_title = QLabel("1. Trên máy Cha mẹ — Tải dữ liệu lên Google Drive")
        p_title.setObjectName("sectionTitle")
        parent_layout.addWidget(p_title)

        p_form = QFormLayout()
        upload_row = QHBoxLayout()
        self.sync_upload_target_edit = QLineEdit(settings.get("sync_upload_target", ""))
        self.sync_upload_target_edit.setPlaceholderText(
            "URL Google Apps Script (https://script.google.com/macros/s/.../exec) hoặc thư mục Google Drive (ví dụ G:\\My Drive\\Kidsroom)"
        )
        upload_row.addWidget(self.sync_upload_target_edit, 1)
        button("Chọn thư mục Drive...", self.choose_drive_folder, upload_row)
        p_form.addRow("Đích tải lên Google Drive", upload_row)

        self.sync_upload_secret_edit = QLineEdit(settings.get("sync_upload_secret", ""))
        self.sync_upload_secret_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.sync_upload_secret_edit.setPlaceholderText("Mã bảo mật ngắn trùng với SECRET_TOKEN trong script (có thể để trống)")
        p_form.addRow("Mã bảo mật (tùy chọn)", self.sync_upload_secret_edit)

        self.sync_include_api_key = QCheckBox("Đồng bộ kèm Gemini API Key sang máy của con")
        self.sync_include_api_key.setChecked(True)
        p_form.addRow(self.sync_include_api_key)
        parent_layout.addLayout(p_form)

        p_actions = QHBoxLayout()
        self.upload_drive_button = button("Tải dữ liệu lên Google Drive", self.upload_to_drive_now, p_actions)
        self.upload_drive_button.setObjectName("primary")
        button("Xuất tệp JSON thủ công", self.export_sync_file_manual, p_actions)
        button("Lấy mã Google Apps Script (1 phút)", self.show_apps_script_guide, p_actions)
        p_actions.addStretch()
        parent_layout.addLayout(p_actions)
        inner.addWidget(parent_card)

        # Section 2: Child auto-syncs from Google Drive
        child_card = QFrame()
        child_card.setObjectName("questionCard")
        child_layout = QVBoxLayout(child_card)
        child_layout.setContentsMargins(16, 14, 16, 14)
        c_title = QLabel("2. Trên máy của Con — Tự động đồng bộ dữ liệu từ Google Drive")
        c_title.setObjectName("sectionTitle")
        child_layout.addWidget(c_title)

        c_form = QFormLayout()
        self.sync_download_url_edit = QLineEdit(settings.get("sync_download_url", ""))
        self.sync_download_url_edit.setPlaceholderText(
            "Dán link chia sẻ Google Drive (https://drive.google.com/file/d/.../view), URL Apps Script, hoặc đường dẫn tệp Drive..."
        )
        c_form.addRow("Đường dẫn Google Drive", self.sync_download_url_edit)

        self.auto_sync_checkbox = QCheckBox(
            "Tự động kiểm tra và cập nhật dữ liệu mới từ Google Drive khi mở máy và định kỳ mỗi 15 phút"
        )
        self.auto_sync_checkbox.setChecked(bool(settings.get("auto_sync_enabled", True)))
        c_form.addRow(self.auto_sync_checkbox)
        child_layout.addLayout(c_form)

        c_actions = QHBoxLayout()
        button("Lưu thiết lập đồng bộ", self.save_sync_settings, c_actions)
        self.sync_now_button = button("Đồng bộ ngay từ Google Drive", self.sync_from_drive_now, c_actions)
        self.sync_now_button.setObjectName("primary")
        c_actions.addStretch()
        child_layout.addLayout(c_actions)
        inner.addWidget(child_card)

        self.sync_status_label = QLabel()
        self.sync_status_label.setObjectName("rewardSummary")
        self.sync_status_label.setWordWrap(True)
        self._refresh_sync_status_label()
        inner.addWidget(self.sync_status_label)

        note = QLabel(
            "Ghi chú đồng bộ:\n"
            "• Dữ liệu đồng bộ gồm: toàn bộ kho đề bài, toàn bộ bài học AI (và kho câu hỏi + thứ tự Ngẫu nhiên/Thứ tự), "
            "giới hạn thưởng/ngày, số phút thưởng, số câu đúng AI và Gemini API Key.\n"
            "• Quá trình đồng bộ KHÔNG xóa thời gian thưởng hiện có hay lịch sử làm bài của con trên máy con."
        )
        note.setWordWrap(True)
        note.setObjectName("hint")
        inner.addWidget(note)
        inner.addStretch()

        scroll.setWidget(container)
        layout.addWidget(scroll)
        tabs.addTab(page, "Google Drive")

    def _refresh_sync_status_label(self, custom_message: str = ""):
        if custom_message:
            self.sync_status_label.setText(custom_message)
            return
        last_ts = self.store.get("last_sync_time")
        if last_ts:
            from datetime import datetime
            formatted = datetime.fromtimestamp(last_ts).strftime("%H:%M:%S %d/%m/%Y")
            self.sync_status_label.setText(f"Lần đồng bộ dữ liệu gần nhất từ Google Drive: {formatted}")
        else:
            self.sync_status_label.setText(
                "Chưa thực hiện đồng bộ từ Google Drive. Cha mẹ có thể tải dữ liệu lên ở mục 1 hoặc dán đường dẫn ở mục 2."
            )

    def choose_drive_folder(self):
        folder = QFileDialog.getExistingDirectory(
            self, "Chọn thư mục Google Drive trên máy tính (ví dụ G:\\My Drive\\Kidsroom)"
        )
        if folder:
            self.sync_upload_target_edit.setText(folder)

    def show_apps_script_guide(self):
        dlg = QDialog(self)
        dlg.setWindowTitle("Hướng dẫn tạo link tải lên Google Drive (1 phút)")
        dlg.resize(760, 560)
        v = QVBoxLayout(dlg)
        v.addWidget(QLabel(
            "Bước 1: Mở https://script.google.com bằng tài khoản Google của cha mẹ → bấm 'Dự án mới'.\n"
            "Bước 2: Xóa mã cũ, dán toàn bộ đoạn mã bên dưới vào và bấm Lưu.\n"
            "Bước 3: Bấm 'Triển khai' (Deploy) → 'Tùy chọn triển khai mới' → chọn loại 'Ứng dụng web' (Web app):\n"
            "   • Thực thi dưới tư cách: Tôi (Me)\n"
            "   • Ai có quyền truy cập: Bất kỳ ai (Anyone)\n"
            "Bước 4: Cấp quyền Google Drive 1 lần → Sao chép URL ứng dụng web dán vào cả máy Cha mẹ và máy Con!"
        ))
        code_box = QTextEdit()
        code_box.setReadOnly(True)
        code_box.setPlainText(drive_sync.GOOGLE_APPS_SCRIPT_TEMPLATE)
        v.addWidget(code_box, 1)
        row = QHBoxLayout()
        button("Sao chép đoạn mã", lambda: (QApplication.clipboard().setText(drive_sync.GOOGLE_APPS_SCRIPT_TEMPLATE), QMessageBox.information(dlg, "Đã sao chép", "Đã sao chép mã Google Apps Script vào bộ nhớ tạm.")), row).setObjectName("primary")
        button("Mở script.google.com", lambda: webbrowser.open("https://script.google.com"), row)
        button("Đóng", dlg.accept, row)
        v.addLayout(row)
        dlg.exec()

    @guarded
    def save_sync_settings(self):
        self.store.configure({
            "sync_upload_target": self.sync_upload_target_edit.text().strip(),
            "sync_upload_secret": self.sync_upload_secret_edit.text().strip(),
            "sync_download_url": self.sync_download_url_edit.text().strip(),
            "auto_sync_enabled": self.auto_sync_checkbox.isChecked(),
        })
        QMessageBox.information(self, "Đã lưu", "Đã lưu cấu hình đồng bộ Google Drive.")

    @guarded
    def export_sync_file_manual(self):
        import json
        path, _ = QFileDialog.getSaveFileName(
            self, "Xuất tệp dữ liệu đồng bộ Kidsroom", drive_sync.DEFAULT_SYNC_FILENAME, "JSON (*.json)"
        )
        if not path:
            return
        bundle = self.store.export_sync_bundle(include_api_key=self.sync_include_api_key.isChecked())
        Path(path).write_text(json.dumps(bundle, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        self._refresh_sync_status_label(f"Đã xuất tệp dữ liệu đồng bộ tại: {path}")
        QMessageBox.information(
            self,
            "Đã xuất tệp đồng bộ",
            f"Đã lưu dữ liệu tại:\n{path}\n\n"
            "Cha mẹ hãy tải tệp này lên Google Drive, bật chia sẻ 'Bất kỳ ai có đường liên kết' (Người xem), "
            "rồi dán đường dẫn chia sẻ vào mục 2 trên máy của con.",
        )

    @guarded
    def upload_to_drive_now(self):
        if self.sync_upload_worker and self.sync_upload_worker.isRunning():
            return
        target = self.sync_upload_target_edit.text().strip()
        secret = self.sync_upload_secret_edit.text().strip()
        if not target:
            raise ValueError(
                "Hãy nhập URL Google Apps Script (bấm nút 'Lấy mã Google Apps Script') "
                "hoặc chọn thư mục Google Drive trên máy."
            )
        self.store.configure({
            "sync_upload_target": target,
            "sync_upload_secret": secret,
        })
        bundle = self.store.export_sync_bundle(include_api_key=self.sync_include_api_key.isChecked())
        self.upload_drive_button.setEnabled(False)
        self._refresh_sync_status_label("Đang tải toàn bộ dữ liệu học tập lên Google Drive...")
        worker = SyncUploadWorker(bundle, target, secret, self)
        worker.completed.connect(self._on_drive_upload_completed)
        worker.failed.connect(self._on_drive_upload_failed)
        self.sync_upload_worker = worker
        worker.start()

    def _on_drive_upload_completed(self, result: dict):
        self.upload_drive_button.setEnabled(True)
        share_url = result.get("share_url", "")
        self._refresh_sync_status_label(result.get("message", "Đã tải dữ liệu lên Google Drive thành công!"))
        if share_url:
            QApplication.clipboard().setText(share_url)
        QMessageBox.information(
            self,
            "Đã tải lên Google Drive",
            result.get("message", "Thành công!")
            + ("\n\n(Đã tự động sao chép đường dẫn vào bộ nhớ tạm để cha mẹ dán sang máy của con)." if share_url else ""),
        )

    def _on_drive_upload_failed(self, error_text: str):
        self.upload_drive_button.setEnabled(True)
        self._refresh_sync_status_label(f"Tải lên Google Drive thất bại: {error_text}")
        QMessageBox.warning(self, "Lỗi tải lên Google Drive", error_text)

    @guarded
    def sync_from_drive_now(self):
        if self.sync_download_worker and self.sync_download_worker.isRunning():
            return
        source = self.sync_download_url_edit.text().strip()
        if not source:
            raise ValueError("Hãy dán đường dẫn Google Drive chứa tệp dữ liệu đồng bộ vào ô 'Đường dẫn Google Drive'.")
        self.store.configure({
            "sync_download_url": source,
            "auto_sync_enabled": self.auto_sync_checkbox.isChecked(),
        })
        self.sync_now_button.setEnabled(False)
        self._refresh_sync_status_label("Đang tải và đồng bộ dữ liệu mới từ Google Drive...")
        worker = SyncDownloadWorker(source, self)
        worker.completed.connect(self._on_drive_download_completed)
        worker.failed.connect(self._on_drive_download_failed)
        self.sync_download_worker = worker
        worker.start()

    @guarded
    def _on_drive_download_completed(self, bundle: dict):
        self.sync_now_button.setEnabled(True)
        result = self.store.apply_sync_bundle(bundle, force=True)
        self.refresh_exercises()
        self.refresh_ai_lessons()
        self.refresh_reward_summary()
        settings = self.store.settings()
        self.daily_reward_limit.setValue(settings["daily_reward_limit"])
        if settings["reward_minutes"] is not None:
            self.reward_minutes.setValue(settings["reward_minutes"])
        self.gemini_api_key.setText(settings.get("gemini_api_key", ""))
        self.ai_target_questions.setValue(settings.get("ai_target_questions", 10))
        self._refresh_sync_status_label(result["message"])
        QMessageBox.information(self, "Đã đồng bộ dữ liệu", result["message"])

    def _on_drive_download_failed(self, error_text: str):
        self.sync_now_button.setEnabled(True)
        self._refresh_sync_status_label(f"Lỗi đồng bộ Google Drive: {error_text}")
        QMessageBox.warning(self, "Không thể đồng bộ", error_text)

    def closeEvent(self, event):
        if self.update_check_worker and self.update_check_worker.isRunning():
            self.update_check_worker.wait(2000)
        if self.update_download_worker and self.update_download_worker.isRunning():
            self.update_download_worker.wait(2000)
        if self.sync_upload_worker and self.sync_upload_worker.isRunning():
            self.sync_upload_worker.wait(2000)
        if self.sync_download_worker and self.sync_download_worker.isRunning():
            self.sync_download_worker.wait(2000)
        super().closeEvent(event)

    def refresh_pending(self):
        self.submissions = self.store.pending()
        self.pending_list.clear()
        self.submission_text.clear()
        for submission in self.submissions:
            self.pending_list.addItem(f"{submission['day']} | {submission['title']}")
        if self.submissions:
            self.review_status.setText(
                f"Có {len(self.submissions)} bài đang chờ cha mẹ duyệt. "
                "Chọn một bài để xem câu trả lời và duyệt thưởng hoặc yêu cầu làm lại."
            )
        else:
            self.review_status.setText(
                "Chưa có bài chờ duyệt. Bài có câu tự luận sẽ xuất hiện tại đây nếu cần "
                "câu tự luận để đạt ngưỡng; nếu câu trắc nghiệm/trả lời ngắn đã đạt "
                "50%, bài được thưởng ngay mà không cần duyệt."
            )
        self.update_review_actions()

    def update_review_actions(self, *_):
        selected = 0 <= self.pending_list.currentRow() < len(self.submissions)
        self.approve_review_button.setEnabled(selected)
        self.reject_review_button.setEnabled(selected)

    def show_submission(self, index):
        if not 0 <= index < len(self.submissions):
            self.submission_text.clear()
            return
        submission = self.submissions[index]
        lines = []
        for number, (question, answer) in enumerate(zip(
            submission["questions"], submission["answers"]
        )):
            if question["kind"] == "choice":
                answer = question["choices"][answer]
            entry = f"Câu {number + 1}: {question['prompt']}\nTrả lời: {answer}\n"
            if question.get("solution"):
                entry += f"Lời giải gợi ý: {question['solution']}\n"
            lines.append(entry)
        self.submission_text.setPlainText("\n".join(lines))

    @guarded
    def review(self, approve):
        index = self.pending_list.currentRow()
        if index < 0:
            raise ValueError("Hãy chọn bài cần duyệt.")
        minutes = self.store.review(self.submissions[index]["id"], approve)
        self.refresh_pending()
        self.refresh_reward_summary()
        QMessageBox.information(
            self, "Đã duyệt", f"Đã cộng {minutes} phút." if approve else "Con có thể làm lại đề này."
        )

    @guarded
    def revoke(self):
        self.store.revoke_time()
        QMessageBox.information(self, "Đã thu hồi", "Thời gian thưởng đã được thu hồi.")

    @guarded
    def change_password(self):
        password = new_password(self)
        if password is not None:
            self.store.set_password(password)
            QMessageBox.information(self, "Đã lưu", "Mật khẩu đã được thay đổi.")

    def build_service_actions(self, layout):
        row = QHBoxLayout()
        self.service_status = QLabel()
        self.service_status.setObjectName("hint")
        self.service_status.setToolTip(
            "Service KidsroomService.exe chạy nền dưới quyền LocalSystem và mở màn hình "
            "học khi tài khoản trẻ đăng nhập. Mọi thao tác bên dưới cần quyền quản trị Windows."
        )
        row.addWidget(self.service_status, 1)
        self.install_service_button = button("Cài đặt service", self.install_service, row)
        self.install_service_button.setToolTip(
            "Đăng ký KidsroomService.exe để tự khởi động cùng Windows và chọn tài khoản trẻ."
        )
        self.remove_service_button = button("Gỡ service", self.remove_service, row)
        self.remove_service_button.setObjectName("danger")
        self.remove_service_button.setToolTip(
            "Dừng và gỡ đăng ký service; dữ liệu học tập vẫn được giữ nguyên."
        )
        self.start_service_button = button("Khởi động service", self.start_service, row)
        self.stop_service_button = button("Dừng service và thoát", self.stop_service, row)
        self.stop_service_button.setObjectName("danger")
        layout.addLayout(row)
        self.service_timer = QTimer(self)
        self.service_timer.setInterval(3000)
        self.service_timer.timeout.connect(self.refresh_service_status)
        self.service_timer.start()
        self.refresh_service_status()

    def current_service_state(self):
        try:
            return service_control.state()
        except (pywintypes.error, OSError):
            LOG.exception("Cannot read the Kidsroom service state")
            return "unknown"

    def refresh_service_status(self):
        self.service_state = self.current_service_state()
        self.service_status.setText(
            f"Service: {service_control.describe(self.service_state)}"
        )
        self.install_service_button.setEnabled(self.service_state is None)
        self.remove_service_button.setEnabled(self.service_state is not None)
        self.start_service_button.setEnabled(self.service_state in {"stopped", "paused"})
        self.stop_service_button.setEnabled(True)

    def confirm(self, title, text):
        return QMessageBox.question(
            self, title, text
        ) == QMessageBox.StandardButton.Yes

    def run_service_action(self, action: str, account: str = "") -> bool:
        """Run one elevated action and tell the parent whether it took effect."""
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            done = service_control.launch(action, account)
        finally:
            QApplication.restoreOverrideCursor()
            self.refresh_service_status()
        if not done:
            QMessageBox.warning(
                self, "Chưa xác nhận được",
                f"Chưa xác nhận được thao tác {service_control.LABELS[action]}.\n"
                "Có thể bạn đã hủy yêu cầu quyền quản trị của Windows, hoặc service "
                "chưa kịp đổi trạng thái.\n"
                f"Trạng thái hiện tại: {service_control.describe(self.service_state)}.",
            )
        return done

    @guarded
    def install_service(self):
        current = self.current_service_state()
        if current is not None:
            QMessageBox.information(
                self, "Service đã được cài đặt",
                f"Service Kidsroom đã được cài đặt ({service_control.describe(current)}).\n"
                "Hãy dùng nút 'Khởi động service' hoặc 'Gỡ service'.",
            )
            self.refresh_service_status()
            return
        if not self.confirm(
            "Cài đặt Kidsroom Service",
            "Windows sẽ yêu cầu quyền quản trị để đăng ký KidsroomService.exe.\n"
            "Service tự khởi động cùng máy và mở màn hình học khi tài khoản trẻ đăng nhập.\n\n"
            "Tiếp tục?",
        ):
            return
        account, accepted = QInputDialog.getText(
            self, "Tài khoản Windows của trẻ",
            "Tài khoản Windows của trẻ (ví dụ TENMAY\\hocsinh):",
            QLineEdit.EchoMode.Normal, service_control.default_account(),
        )
        if not accepted:
            return
        account = service_control.validate_account(account)
        if not service_control.protected_location() and not self.confirm(
            "Thư mục chưa được bảo vệ",
            f"Chương trình đang chạy từ:\n{Path(sys.executable).parent}\n\n"
            "Service chạy dưới quyền LocalSystem, nên đặt chương trình trong thư mục mà "
            "tài khoản trẻ không sửa được, ví dụ C:\\Program Files\\Kidsroom.\n\n"
            "Vẫn cài đặt từ thư mục này?",
        ):
            return
        if self.run_service_action("install", account):
            QMessageBox.information(
                self, "Đã cài đặt service",
                f"Service Kidsroom đã được cài đặt cho tài khoản {account}.\n"
                "Bấm 'Khởi động service' để chạy ngay, hoặc để Windows tự khởi động "
                "service ở lần đăng nhập sau.",
            )

    @guarded
    def remove_service(self):
        current = self.current_service_state()
        if current is None:
            QMessageBox.information(
                self, "Service chưa cài đặt",
                "Service Kidsroom chưa được cài đặt nên không có gì để gỡ.",
            )
            self.refresh_service_status()
            return
        if not self.confirm(
            "Gỡ Kidsroom Service",
            "Windows sẽ yêu cầu quyền quản trị để dừng và gỡ service KidsroomService.exe.\n"
            "Sau khi gỡ, màn hình học không còn tự mở khi trẻ đăng nhập.\n"
            "Tệp dữ liệu học tập vẫn được giữ nguyên ở nơi đã chọn.\n\n"
            "Tiếp tục?",
        ):
            return
        if self.run_service_action("remove"):
            QMessageBox.information(
                self, "Đã gỡ service",
                "Service Kidsroom đã được gỡ và dữ liệu học tập vẫn còn nguyên.\n"
                "Có thể xóa thư mục cài đặt nếu không còn dùng chương trình.",
            )

    @guarded
    def start_service(self):
        current = self.current_service_state()
        if current is None:
            QMessageBox.information(
                self, "Service chưa cài đặt",
                "Service Kidsroom chưa được cài đặt. Hãy bấm 'Cài đặt service' trước.",
            )
            return
        if current == "running":
            QMessageBox.information(
                self, "Service đang chạy", "Service Kidsroom đang chạy."
            )
            return
        if not self.confirm(
            "Khởi động Kidsroom Service",
            "Windows sẽ yêu cầu quyền quản trị để khởi động service.\n"
            "Service sẽ mở màn hình học khi tài khoản trẻ đăng nhập.\n\n"
            "Tiếp tục?",
        ):
            return
        if self.run_service_action("start"):
            QMessageBox.information(
                self, "Service đã chạy",
                "Service Kidsroom đã được khởi động.\n"
                "Giao diện học sẽ xuất hiện khi tài khoản trẻ đăng nhập.",
            )

    @guarded
    def stop_service(self):
        current = self.current_service_state()
        if current not in (None, "stopped"):
            try:
                self.run_service_action("stop")
            except (OSError, pywintypes.error):
                LOG.exception("Could not stop service before exiting")
        self.exit_requested = True
        self.service_timer.stop()
        if self.parent() and hasattr(self.parent(), "shutdown"):
            self.parent().shutdown()
        self.accept()

    def close_application(self):
        self.exit_requested = True
        self.service_timer.stop()
        if self.parent() and hasattr(self.parent(), "shutdown"):
            self.parent().shutdown()
        self.accept()

    def request_exit(self):
        self.close_application()


def new_password(parent) -> str | None:
    dialog = QDialog(parent)
    dialog.setWindowTitle("Đặt mật khẩu cha mẹ")
    layout = QFormLayout(dialog)
    password = QLineEdit()
    confirm = QLineEdit()
    password.setEchoMode(QLineEdit.EchoMode.Password)
    confirm.setEchoMode(QLineEdit.EchoMode.Password)
    layout.addRow("Mật khẩu (ít nhất 8 ký tự)", password)
    layout.addRow("Nhập lại", confirm)
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save |
                               QDialogButtonBox.StandardButton.Cancel)
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    layout.addRow(buttons)
    if dialog.exec() != QDialog.DialogCode.Accepted:
        return None
    if password.text() != confirm.text():
        raise ValueError("Hai mật khẩu không trùng nhau.")
    if len(password.text()) < 8:
        raise ValueError("Mật khẩu cần ít nhất 8 ký tự.")
    return password.text()
