from __future__ import annotations

import json
import random
import threading
import time
import unicodedata
from pathlib import Path

from kidsroom_android import (
    __version__ as APP_VERSION, ai_tutor, drive_sync, platform_android, updater, vietnamese_ime,
)
from kidsroom_android.ai_tutor import BUNDLED_AI_LESSONS
from kidsroom_android.core import MAX_EXERCISE_ATTEMPTS, Store, validate_questions
from kidsroom_android.exams import BUNDLED_EXAMS


TYPING_SENTENCES = [
    "Học tập mỗi ngày giúp em khám phá thế giới rộng lớn.",
    "Tập hợp các số tự nhiên được ký hiệu là chữ N.",
    "Muốn nhân hai lũy thừa cùng cơ số ta giữ nguyên cơ số và cộng hai số mũ.",
    "Số nguyên tố là số tự nhiên lớn hơn 1 chỉ có hai ước là 1 và chính nó.",
    "Diện tích hình chữ nhật bằng chiều dài nhân với chiều rộng cùng đơn vị đo.",
    "Kiên trì rèn luyện bàn phím giúp em gõ chữ nhanh và chính xác hơn.",
]


class MobileSessionController:
    """
    Headless-testable controller that wraps all Kidsroom Android UI workflows:
    - Student mission list, exam submission, built-in typing practice, AI study tutor
    - Reward timer start/pause/expiration and Android Kiosk LockTask control
    - Parent authentication, reward settings, exam CRUD/JSON import, essay review, AI lesson management
    """

    def __init__(self, store: Store):
        self.store = store
        self.using_reward_time = False
        self.parent_open = False
        self.active_ai_lesson: dict | None = None
        self.active_ai_question: dict | None = None
        self.ai_question_queue: list[dict] = []
        self.ai_asked_prompts: set[str] = set()
        self.ai_correct_count = 0
        self.ai_target_count = 10
        self.available_update: dict | None = None

    def check_for_update(self) -> dict:
        repo = self.store.settings().get("update_repo", updater.DEFAULT_UPDATE_REPO)
        info = updater.check_for_update(APP_VERSION, repo)
        self.available_update = info
        return info

    def upload_to_drive(self, target: str, *, secret: str = "", include_api_key: bool = True) -> dict:
        bundle = self.store.export_sync_bundle(include_api_key=include_api_key)
        self.store.configure({
            "sync_upload_target": target.strip(),
            "sync_upload_secret": secret.strip(),
        })
        return drive_sync.upload_sync_bundle_to_drive(bundle, target, secret=secret)

    def sync_from_drive(self, source: str | None = None, *, force: bool = False) -> dict:
        url = (source if source is not None else self.store.settings().get("sync_download_url", "")).strip()
        if not url:
            raise ValueError("Chưa thiết lập đường dẫn Google Drive để đồng bộ.")
        bundle = drive_sync.download_sync_bundle(url)
        return self.store.apply_sync_bundle(bundle, force=force)

    def seed_defaults(self):
        self.store.seed_exams(BUNDLED_EXAMS)
        self.store.seed_ai_lessons(BUNDLED_AI_LESSONS)
        # Typing practice is currently locked on Android
        settings = self.store.settings()
        if settings["typing_exe"] or settings["typing_template"]:
            self.store.configure({
                "typing_exe": "",
                "typing_template": "",
            })

    def start_ai_session(self, lesson_id: int | None = None) -> dict:
        lessons = self.store.ai_lessons(visible_only=True)
        if not lessons:
            raise ValueError("Chưa có bài học AI nào hiển thị. Hãy nhờ cha mẹ bật bài học trong Quản lý.")
        progress = self.store.reward_progress()
        if lesson_id is None:
            chosen = next(
                (
                    l for l in lessons
                    if not progress["tasks"].get(f"ai_lesson:{l['id']}", {}).get("reason")
                ),
                lessons[0],
            )
        else:
            chosen = self.store.ai_lesson(lesson_id)
        self.store.require_reward(f"ai_lesson:{chosen['id']}")
        self.active_ai_lesson = chosen
        self.ai_correct_count = 0
        self.ai_target_count = chosen["target_questions"]
        self.ai_question_queue = list(chosen["question_bank"])
        if chosen.get("random_order", True):
            random.shuffle(self.ai_question_queue)
        self.ai_asked_prompts = set()
        return self.next_ai_question()

    def next_ai_question(self) -> dict:
        if not self.active_ai_lesson:
            raise ValueError("Chưa bắt đầu bài học AI.")
        if not self.ai_question_queue:
            settings = self.store.settings()
            api_key = settings.get("gemini_api_key", "").strip()
            model = settings.get("gemini_model", ai_tutor.DEFAULT_GEMINI_MODEL)
            if api_key:
                batch_size = max(10, self.ai_target_count - self.ai_correct_count + 4)
                generated = ai_tutor.generate_question_batch(
                    api_key,
                    self.active_ai_lesson,
                    count=batch_size,
                    model=model,
                    avoid_prompts=list(self.ai_asked_prompts),
                )
                self.store.append_ai_lesson_questions(self.active_ai_lesson["id"], generated)
                self.active_ai_lesson = self.store.ai_lesson(self.active_ai_lesson["id"])
                for q in generated:
                    if q["prompt"] not in self.ai_asked_prompts:
                        self.ai_question_queue.append(q)
                if not self.ai_question_queue:
                    self.ai_question_queue.extend(generated)
            else:
                bank = self.active_ai_lesson.get("question_bank", [])
                if not bank:
                    raise ValueError(
                        "Bài học này chưa có câu hỏi lưu sẵn và cha mẹ chưa nhập Gemini API Key."
                    )
                self.ai_asked_prompts.clear()
                self.ai_question_queue = list(bank)
                if self.active_ai_lesson.get("random_order", True):
                    random.shuffle(self.ai_question_queue)

        self.active_ai_question = self.ai_question_queue.pop(0)
        self.ai_asked_prompts.add(self.active_ai_question["prompt"])
        return self.active_ai_question

    def submit_ai_answer(self, student_answer: object) -> dict:
        if not self.active_ai_lesson or not self.active_ai_question:
            raise ValueError("Chưa có câu hỏi AI đang mở.")
        q = self.active_ai_question
        is_correct, feedback = ai_tutor.check_answer_locally(q, student_answer)
        similar_question = None

        if not is_correct and q["kind"] == "short":
            settings = self.store.settings()
            api_key = settings.get("gemini_api_key", "").strip()
            model = settings.get("gemini_model", ai_tutor.DEFAULT_GEMINI_MODEL)
            if api_key:
                try:
                    ai_eval = ai_tutor.evaluate_and_explain_with_ai(
                        api_key,
                        self.active_ai_lesson,
                        q,
                        str(student_answer),
                        model=model,
                    )
                    is_correct = ai_eval["correct"]
                    feedback = ai_eval["feedback"]
                    similar_question = ai_eval.get("similar_question")
                except ValueError:
                    pass
            if not is_correct and not feedback:
                accepted_display = ", ".join(q.get("accepted", []))
                explanation = q.get("explanation", "")
                feedback = (
                    f"Câu trả lời '{student_answer}' chưa chính xác.\n"
                    f"Đáp án đúng là: {accepted_display}."
                )
                if explanation:
                    feedback += f"\n\nHướng dẫn cách giải:\n{explanation}"

        if is_correct:
            self.ai_correct_count += 1
            if self.ai_correct_count >= self.ai_target_count:
                minutes = self.store.reward_ai_lesson(self.active_ai_lesson["id"])
                return {
                    "correct": True,
                    "completed_lesson": True,
                    "minutes": minutes,
                    "correct_count": self.ai_correct_count,
                    "target_count": self.ai_target_count,
                    "feedback": feedback,
                }
            return {
                "correct": True,
                "completed_lesson": False,
                "correct_count": self.ai_correct_count,
                "target_count": self.ai_target_count,
                "feedback": feedback,
            }

        if similar_question:
            self.ai_question_queue.insert(0, similar_question)
            self.store.append_ai_lesson_questions(
                self.active_ai_lesson["id"], [similar_question]
            )
        elif not self.ai_question_queue:
            self.ai_question_queue.append(q)

        return {
            "correct": False,
            "completed_lesson": False,
            "correct_count": self.ai_correct_count,
            "target_count": self.ai_target_count,
            "feedback": feedback,
        }


def run_kivy_app():
    from kivy.app import App
    from kivy.clock import Clock
    from kivy.core.window import Window
    from kivy.metrics import dp
    from kivy.uix.boxlayout import BoxLayout
    from kivy.uix.button import Button
    from kivy.uix.checkbox import CheckBox
    from kivy.uix.gridlayout import GridLayout
    from kivy.uix.label import Label
    from kivy.uix.popup import Popup
    from kivy.uix.scrollview import ScrollView
    from kivy.uix.spinner import Spinner, SpinnerOption
    from kivy.uix.tabbedpanel import TabbedPanel, TabbedPanelItem
    from kivy.uix.textinput import TextInput

    Window.clearcolor = (0.06, 0.08, 0.13, 1)

    class WrappedSpinnerOption(SpinnerOption):
        def __init__(self, **kwargs):
            super().__init__(**kwargs)
            self.background_normal = ""
            self.background_color = (0.14, 0.19, 0.29, 1)
            self.color = (0.95, 0.97, 1, 1)
            self.halign = "left"
            self.valign = "middle"
            self.size_hint_y = None
            self.height = dp(48)
            self.bind(
                width=lambda inst, val: setattr(inst, "text_size", (max(dp(40), val - dp(24)), None)),
                texture_size=lambda inst, val: setattr(inst, "height", max(dp(48), val[1] + dp(20))),
            )

    class WrappedSpinner(Spinner):
        def __init__(self, **kwargs):
            kwargs.setdefault("option_cls", WrappedSpinnerOption)
            super().__init__(**kwargs)
            self.background_normal = ""
            self.background_color = (0.16, 0.22, 0.33, 1)
            self.color = (0.95, 0.97, 1, 1)
            self.halign = "left"
            self.valign = "middle"
            self.bind(
                width=lambda inst, val: setattr(inst, "text_size", (max(dp(40), val - dp(24)), None)),
                texture_size=lambda inst, val: setattr(inst, "height", max(dp(46), val[1] + dp(18)))
                if self.size_hint_y is None else None,
            )

    class ChoiceSelector(GridLayout):
        """Stacked multi-line tappable cards for multiple-choice questions — never clips long text."""

        def __init__(self, choices: list[str], **kwargs):
            super().__init__(cols=1, spacing=dp(6), size_hint_y=None, **kwargs)
            self.bind(minimum_height=self.setter("height"))
            self.choices = list(choices)
            self.selected_index = -1
            self._buttons: list[Button] = []
            for idx, choice_text in enumerate(self.choices):
                btn = Button(
                    text=f"○  {choice_text}",
                    size_hint_y=None,
                    height=dp(48),
                    background_normal="",
                    background_color=(0.12, 0.16, 0.25, 1),
                    color=(0.94, 0.96, 1, 1),
                    halign="left",
                    valign="middle",
                )
                btn.bind(
                    width=lambda inst, val: setattr(inst, "text_size", (max(dp(40), val - dp(26)), None)),
                    texture_size=lambda inst, val: setattr(inst, "height", max(dp(48), val[1] + dp(20))),
                    on_release=lambda _, i=idx: self.select(i),
                )
                self._buttons.append(btn)
                self.add_widget(btn)

        def select(self, index: int):
            self.selected_index = index
            for idx, btn in enumerate(self._buttons):
                if idx == index:
                    btn.text = f"●  {self.choices[idx]}"
                    btn.background_color = (0.36, 0.30, 0.80, 1)
                    btn.bold = True
                else:
                    btn.text = f"○  {self.choices[idx]}"
                    btn.background_color = (0.12, 0.16, 0.25, 1)
                    btn.bold = False

        def set_disabled(self, disabled: bool):
            for btn in self._buttons:
                btn.disabled = disabled

    def make_btn(text: str, callback, *, primary=False, danger=False, warn=False, height=dp(46)):
        if primary:
            bg = (0.40, 0.34, 0.85, 1)
        elif danger:
            bg = (0.55, 0.22, 0.30, 1)
        elif warn:
            bg = (0.75, 0.48, 0.12, 1)
        else:
            bg = (0.16, 0.22, 0.33, 1)
        btn = Button(
            text=text,
            size_hint_y=None,
            height=height,
            background_normal="",
            background_color=bg,
            color=(0.95, 0.97, 1, 1),
            bold=True,
        )
        btn.bind(on_release=lambda *_: callback())
        return btn

    class VietnameseTextInput(TextInput):
        """TextInput with built-in Vietnamese Telex support for Android SDL2 & Bluetooth keyboards."""

        def __init__(self, *, telex_enabled: bool = True, **kwargs):
            kwargs.setdefault("input_type", "text")
            kwargs.setdefault("keyboard_suggestions", True)
            super().__init__(**kwargs)
            self.telex_enabled = telex_enabled

        def insert_text(self, substring, from_undo=False):
            if not from_undo and self.telex_enabled and not self.password and substring:
                cidx = self.cursor_index()
                prefix = self.text[:cidx]
                suffix = self.text[cidx:]
                new_prefix = vietnamese_ime.apply_telex_to_text(prefix, substring)
                if new_prefix != prefix + substring:
                    self.text = new_prefix + suffix
                    self.cursor = self.get_cursor_from_index(len(new_prefix))
                    return
                substring = unicodedata.normalize("NFC", substring)
            return super().insert_text(substring, from_undo=from_undo)

    def make_vn_input_row(
        hint_text: str,
        *,
        multiline: bool = False,
        height=dp(46),
        dialog_title: str = "Nhập tiếng Việt",
    ):
        row = BoxLayout(size_hint_y=None, height=height, spacing=dp(6))
        ti = VietnameseTextInput(
            multiline=multiline,
            hint_text=hint_text,
            size_hint_y=None,
            height=height,
            telex_enabled=True,
        )
        row.add_widget(ti)

        mode_btn = make_btn("VN", lambda: None, height=height)
        mode_btn.size_hint_x = None
        mode_btn.width = dp(52)

        def toggle_telex():
            ti.telex_enabled = not ti.telex_enabled
            mode_btn.text = "VN" if ti.telex_enabled else "EN"
            mode_btn.background_color = (0.40, 0.34, 0.85, 1) if ti.telex_enabled else (0.16, 0.22, 0.33, 1)

        mode_btn.background_color = (0.40, 0.34, 0.85, 1)
        mode_btn.bind(on_release=lambda *_: toggle_telex())
        row.add_widget(mode_btn)

        def open_native_kb():
            platform_android.open_native_android_text_input(
                dialog_title,
                ti.text,
                lambda val: setattr(ti, "text", unicodedata.normalize("NFC", val)),
                multiline=multiline,
            )

        if platform_android.is_android():
            native_btn = make_btn("Gõ", open_native_kb, height=height)
            native_btn.size_hint_x = None
            native_btn.width = dp(52)
            row.add_widget(native_btn)

        return row, ti

    def make_wrapped_label(text: str, *, font_size="15sp", bold=False, color=(0.93, 0.95, 1, 1)):
        lbl = Label(
            text=text,
            font_size=font_size,
            bold=bold,
            color=color,
            size_hint_y=None,
            halign="left",
            valign="top",
        )
        lbl.bind(
            width=lambda instance, value: setattr(instance, "text_size", (value - dp(12), None)),
            texture_size=lambda instance, value: setattr(instance, "height", max(dp(28), value[1] + dp(8))),
        )
        return lbl

    class KidsroomAndroidApp(App):
        def __init__(self, **kwargs):
            super().__init__(**kwargs)
            self.title = "Kidsroom Android"
            self.store: Store | None = None
            self.controller: MobileSessionController | None = None
            self.selected_exercise_id: int | None = None

        def build(self):
            db_file = platform_android.database_path()
            self.store = Store(db_file)
            self.controller = MobileSessionController(self.store)
            self.controller.seed_defaults()

            Window.bind(on_keyboard=self._on_key_down)

            self.root_box = BoxLayout(orientation="vertical", padding=dp(14), spacing=dp(10))
            self._build_learning_screen()

            Clock.schedule_interval(self._tick, 1.0)
            Clock.schedule_once(lambda *_: self._check_initial_password(), 0.2)
            if self.store.settings().get("auto_check_updates", True):
                Clock.schedule_once(lambda *_: self._start_background_update_check(), 2.5)
            Clock.schedule_once(lambda *_: self._start_background_drive_sync(), 3.5)
            Clock.schedule_interval(lambda *_: self._start_background_drive_sync(), 15 * 60.0)
            return self.root_box

        def _start_background_drive_sync(self):
            if not self.store or self.controller.parent_open:
                return
            settings = self.store.settings()
            source = settings.get("sync_download_url", "").strip()
            if not settings.get("auto_sync_enabled", True) or not source:
                return

            def _worker():
                try:
                    bundle = drive_sync.download_sync_bundle(source)

                    def _apply_on_main(*_):
                        try:
                            res = self.store.apply_sync_bundle(bundle, force=False)
                            if res.get("updated"):
                                self.refresh_learning_screen()
                                self.message_label.text = "Đã tự động đồng bộ bài tập mới từ Google Drive!"
                        except Exception:
                            pass

                    Clock.schedule_once(_apply_on_main, 0)
                except Exception:
                    pass

            threading.Thread(target=_worker, daemon=True).start()

        def _start_background_update_check(self):
            def _worker():
                try:
                    info = self.controller.check_for_update()
                    if info.get("has_update"):
                        Clock.schedule_once(
                            lambda *_: setattr(
                                self.parent_btn,
                                "text",
                                f"Cha mẹ · Bản mới v{info['latest_version']}",
                            ),
                            0,
                        )
                except Exception:
                    pass

            threading.Thread(target=_worker, daemon=True).start()

        def on_stop(self):
            if self.store:
                self.store.close()

        def _on_key_down(self, window, key, *args):
            # Intercept Android Back button (key == 27) when child is locked in learning screen
            if key == 27:
                if not self.controller.using_reward_time and not self.controller.parent_open:
                    return True
            return False

        def show_alert(self, title: str, message: str):
            box = BoxLayout(orientation="vertical", padding=dp(14), spacing=dp(12))
            scroll = ScrollView()
            lbl = make_wrapped_label(message, font_size="15sp")
            scroll.add_widget(lbl)
            box.add_widget(scroll)
            popup = Popup(title=title, content=box, size_hint=(0.9, 0.55))
            box.add_widget(make_btn("Đồng ý", popup.dismiss, primary=True))
            popup.open()

        def _check_initial_password(self):
            platform_android.start_android_kiosk_lock()
            if not self.store.get("password"):
                self._open_set_password_popup(first_setup=True)

        def _open_set_password_popup(self, first_setup=False):
            box = BoxLayout(orientation="vertical", padding=dp(14), spacing=dp(10))
            box.add_widget(
                make_wrapped_label(
                    "Cha mẹ hãy đặt mật khẩu quản lý (ít nhất 8 ký tự):"
                    if first_setup
                    else "Nhập mật khẩu mới (ít nhất 8 ký tự):"
                )
            )
            pw1 = TextInput(password=True, multiline=False, hint_text="Mật khẩu (tối thiểu 8 ký tự)", size_hint_y=None, height=dp(44))
            pw2 = TextInput(password=True, multiline=False, hint_text="Nhập lại mật khẩu", size_hint_y=None, height=dp(44))
            box.add_widget(pw1)
            box.add_widget(pw2)

            popup = Popup(
                title="Thiết lập mật khẩu cha mẹ",
                content=box,
                size_hint=(0.92, 0.58),
                auto_dismiss=not first_setup,
            )

            def save_pw():
                if pw1.text != pw2.text:
                    self.show_alert("Lỗi", "Hai mật khẩu không trùng nhau.")
                    return
                try:
                    self.store.set_password(pw1.text)
                except ValueError as err:
                    self.show_alert("Lỗi", str(err))
                    return
                popup.dismiss()
                if first_setup:
                    self._open_parent_dashboard()
                else:
                    self.show_alert("Đã lưu", "Mật khẩu cha mẹ đã được cập nhật.")

            row = BoxLayout(size_hint_y=None, height=dp(46), spacing=dp(8))
            row.add_widget(make_btn("Lưu mật khẩu", save_pw, primary=True))
            if not first_setup:
                row.add_widget(make_btn("Hủy", popup.dismiss))
            box.add_widget(row)
            popup.open()

        def _build_learning_screen(self):
            self.root_box.clear_widgets()
            top = BoxLayout(size_hint_y=None, height=dp(46), spacing=dp(8))
            top.add_widget(
                Label(
                    text="KIDSROOM ANDROID · GÓC HỌC TẬP",
                    bold=True,
                    color=(0.71, 0.67, 1, 1),
                    halign="left",
                )
            )
            self.parent_btn = make_btn("Cha mẹ · Quản lý", self.prompt_parent_login, height=dp(42))
            self.parent_btn.size_hint_x = None
            self.parent_btn.width = dp(175)
            top.add_widget(self.parent_btn)
            self.root_box.add_widget(top)

            hero = BoxLayout(orientation="vertical", size_hint_y=None, height=dp(84), padding=dp(8))
            hero.add_widget(
                Label(
                    text="Học một chút, khám phá thật nhiều",
                    font_size="20sp",
                    bold=True,
                    color=(0.95, 0.96, 1, 1),
                )
            )
            self.message_label = Label(
                text="Chọn đề bài hoặc học với Gia sư AI để nhận thời gian thưởng!",
                font_size="13sp",
                color=(0.72, 0.77, 0.86, 1),
            )
            hero.add_widget(self.message_label)
            self.root_box.add_widget(hero)

            status_row = BoxLayout(size_hint_y=None, height=dp(42), spacing=dp(8))
            self.reward_timer_label = Label(
                text="Thời gian thưởng: 00:00",
                bold=True,
                color=(0.64, 0.94, 0.86, 1),
            )
            self.reward_summary_label = Label(
                text="Lượt thưởng hôm nay: 0 / 4 · Vòng 1",
                bold=True,
                color=(0.64, 0.94, 0.86, 1),
            )
            status_row.add_widget(self.reward_timer_label)
            status_row.add_widget(self.reward_summary_label)
            self.root_box.add_widget(status_row)

            scroll = ScrollView()
            self.mission_grid = GridLayout(cols=1, spacing=dp(8), size_hint_y=None, padding=dp(4))
            self.mission_grid.bind(minimum_height=self.mission_grid.setter("height"))
            scroll.add_widget(self.mission_grid)
            self.root_box.add_widget(scroll)

            actions1 = BoxLayout(size_hint_y=None, height=dp(48), spacing=dp(8))
            self.start_exam_btn = make_btn("Làm đề đã chọn", self.start_selected_exam, primary=True)
            self.ai_study_btn = make_btn("Học bài với AI", self.open_ai_study_popup, primary=True)
            actions1.add_widget(self.start_exam_btn)
            actions1.add_widget(self.ai_study_btn)
            self.root_box.add_widget(actions1)

            actions2 = BoxLayout(size_hint_y=None, height=dp(48), spacing=dp(8))
            self.typing_btn = make_btn("🔒 Luyện gõ phím (Đang khóa)", self.open_typing_popup)
            self.typing_btn.disabled = True
            self.use_device_btn = make_btn("Sử dụng thiết bị", self.toggle_use_device, warn=True)
            actions2.add_widget(self.typing_btn)
            actions2.add_widget(self.use_device_btn)
            self.root_box.add_widget(actions2)

            self.refresh_learning_screen()

        def refresh_learning_screen(self):
            progress = self.store.reward_progress()
            reward_seconds = self.store.reward_time()
            self.reward_timer_label.text = (
                f"Thời gian thưởng: {reward_seconds // 60:02d}:{reward_seconds % 60:02d}"
            )
            self.reward_summary_label.text = (
                f"Hôm nay: {progress['used']}/{progress['limit']} · Vòng {progress['round']}"
            )

            exercises = self.store.exercises(visible_only=True)
            self.mission_grid.clear_widgets()
            if exercises and self.selected_exercise_id not in {e["id"] for e in exercises}:
                self.selected_exercise_id = exercises[0]["id"]

            for ex in exercises:
                task = progress["tasks"].get(f"exercise:{ex['id']}", {})
                if task.get("reason"):
                    state = (
                        "Hết lượt hôm nay"
                        if progress["used"] >= progress["limit"]
                        else f"Đã làm {MAX_EXERCISE_ATTEMPTS} lần · Chọn đề khác"
                    )
                elif task.get("pending"):
                    state = f"Chờ cha mẹ duyệt · Đã làm {task.get('attempts', 0)}/{MAX_EXERCISE_ATTEMPTS}"
                else:
                    state = (
                        f"+{self.store.reward_minutes(ex['minutes'])} phút · "
                        f"Đã làm {task.get('attempts', 0)}/{MAX_EXERCISE_ATTEMPTS} lần"
                    )
                is_selected = ex["id"] == self.selected_exercise_id
                prefix = "▶ " if is_selected else "   "
                btn = Button(
                    text=f"{prefix}{ex['title']}\n   {ex['subject']}  ·  {state}",
                    size_hint_y=None,
                    height=dp(64),
                    background_normal="",
                    background_color=(0.24, 0.22, 0.42, 1) if is_selected else (0.10, 0.14, 0.22, 1),
                    halign="left",
                    valign="middle",
                )
                btn.bind(
                    width=lambda inst, val: setattr(inst, "text_size", (max(dp(40), val - dp(24)), None)),
                    texture_size=lambda inst, val: setattr(inst, "height", max(dp(64), val[1] + dp(22))),
                    on_release=lambda _, eid=ex["id"]: self._select_exercise(eid),
                )
                self.mission_grid.add_widget(btn)

            visible_ai = self.store.ai_lessons(visible_only=True)
            available_ai = [
                l for l in visible_ai
                if not progress["tasks"].get(f"ai_lesson:{l['id']}", {}).get("reason")
            ]
            self.ai_study_btn.disabled = not (available_ai and progress["used"] < progress["limit"])
            if not visible_ai:
                self.ai_study_btn.text = "Học với AI (Chưa có bài)"
            elif progress["used"] >= progress["limit"]:
                self.ai_study_btn.text = "Học với AI · Hết lượt"
            else:
                self.ai_study_btn.text = (
                    f"Học bài với AI ({len(available_ai)}/{len(visible_ai)} · Vòng {progress.get('ai_round', 1)})"
                )

            if self.controller.using_reward_time:
                self.use_device_btn.text = "Tạm dừng giờ thưởng"
            else:
                self.use_device_btn.text = "Sử dụng thiết bị"

        def _select_exercise(self, exercise_id: int):
            self.selected_exercise_id = exercise_id
            self.refresh_learning_screen()

        def _tick(self, *_):
            if not self.store or self.controller.parent_open:
                return
            remaining = self.store.remaining()
            total_reward = self.store.reward_time()
            self.reward_timer_label.text = (
                f"Thời gian thưởng: {total_reward // 60:02d}:{total_reward % 60:02d}"
            )
            if self.controller.using_reward_time:
                if remaining <= 0:
                    self.controller.using_reward_time = False
                    platform_android.bring_app_to_front()
                    platform_android.start_android_kiosk_lock()
                    self.message_label.text = "Đã hết thời gian thưởng! Hãy làm bài tiếp để nhận thưởng nhé."
                    self.refresh_learning_screen()

        def toggle_use_device(self):
            if self.controller.using_reward_time:
                paused = self.store.pause_reward_time()
                self.controller.using_reward_time = False
                platform_android.start_android_kiosk_lock()
                self.message_label.text = (
                    f"Đã tạm dừng giờ khám phá (còn {paused // 60:02d}:{paused % 60:02d})."
                )
                self.refresh_learning_screen()
                return

            seconds = self.store.start_reward_time()
            if not seconds:
                self.show_alert(
                    "Không còn thời gian thưởng",
                    "Em chưa có thời gian thưởng. Hãy làm đề bài hoặc Học bài với AI để nhận thưởng nhé!",
                )
                return
            self.controller.using_reward_time = True
            platform_android.stop_android_kiosk_lock()
            platform_android.open_android_home_screen()
            self.message_label.text = (
                f"Đang dùng thời gian thưởng ({seconds // 60:02d}:{seconds % 60:02d})."
            )
            self.refresh_learning_screen()

        def announce_reward(self, minutes: int):
            self.refresh_learning_screen()
            self.show_alert("Hoàn thành xuất sắc!", f"Chúc mừng em được thưởng thêm {minutes} phút!")

        def start_selected_exam(self):
            if self.selected_exercise_id is None:
                self.show_alert("Thông báo", "Chưa có đề bài nào được chọn.")
                return
            try:
                exercise = self.store.exercise(self.selected_exercise_id)
                self.store.require_reward(f"exercise:{exercise['id']}")
            except ValueError as err:
                self.show_alert("Không thể mở đề", str(err))
                return

            box = BoxLayout(orientation="vertical", padding=dp(12), spacing=dp(10))
            reward_min = self.store.reward_minutes(exercise["minutes"])
            box.add_widget(
                make_wrapped_label(
                    f"{exercise['title']} ({exercise['subject']}) · Thưởng +{reward_min} phút\n"
                    "Cần đúng ít nhất 50% số câu hỏi để hoàn thành.",
                    bold=True,
                )
            )
            scroll = ScrollView()
            q_list = GridLayout(cols=1, spacing=dp(12), size_hint_y=None, padding=dp(4))
            q_list.bind(minimum_height=q_list.setter("height"))

            answer_widgets = []
            for idx, q in enumerate(exercise["questions"]):
                q_list.add_widget(
                    make_wrapped_label(
                        f"Câu {idx + 1}. {q['prompt']}",
                        bold=True,
                        color=(1.0, 0.72, 0.33, 1),
                    )
                )
                if q["kind"] == "choice":
                    selector = ChoiceSelector(list(q["choices"]))
                    q_list.add_widget(selector)
                    answer_widgets.append(("choice", selector, q["choices"]))
                elif q["kind"] == "short":
                    ti_row, ti = make_vn_input_row(
                        "Nhập câu trả lời (gõ Telex: aa=â, dd=đ, s/f/r/x/j)...",
                        multiline=False,
                        height=dp(46),
                        dialog_title=f"Trả lời Câu {idx + 1}",
                    )
                    q_list.add_widget(ti_row)
                    answer_widgets.append(("short", ti, None))
                else:
                    ti_row, ti = make_vn_input_row(
                        "Trình bày bài làm tự luận (hỗ trợ gõ Telex tiếng Việt)...",
                        multiline=True,
                        height=dp(104),
                        dialog_title=f"Bài làm Tự luận Câu {idx + 1}",
                    )
                    q_list.add_widget(ti_row)
                    answer_widgets.append(("essay", ti, None))

            scroll.add_widget(q_list)
            box.add_widget(scroll)
            popup = Popup(title=exercise["title"], content=box, size_hint=(0.96, 0.94))

            def submit_exam():
                answers = []
                for kind, widget, choices in answer_widgets:
                    if kind == "choice":
                        answers.append(widget.selected_index)
                    else:
                        answers.append(widget.text)
                try:
                    outcome = self.store.submit(exercise["id"], answers)
                except ValueError as err:
                    self.show_alert("Lỗi nộp bài", str(err))
                    return
                popup.dismiss()
                self.refresh_learning_screen()
                score = f"Đúng {outcome['correct_count']}/{outcome['total_questions']} câu chấm tự động."
                if outcome["status"] == "rewarded":
                    self.announce_reward(outcome["minutes"])
                elif outcome["status"] == "pending":
                    self.show_alert("Đã nộp bài", f"{score}\nBài tự luận đang chờ cha mẹ duyệt.")
                else:
                    self.show_alert("Chưa đạt 50%", f"{score}\nHãy chọn đề khác trong vòng này nhé!")

            btn_row = BoxLayout(size_hint_y=None, height=dp(46), spacing=dp(8))
            btn_row.add_widget(make_btn("Nộp bài", submit_exam, primary=True))
            btn_row.add_widget(make_btn("Quay lại", popup.dismiss))
            box.add_widget(btn_row)
            popup.open()

        def open_typing_popup(self):
            self.show_alert(
                "Luyện gõ phím đang tạm khóa",
                "Tính năng Luyện gõ phím hiện đang được khóa trên máy Android. Em hãy chọn Làm đề bài hoặc Học bài với AI nhé!",
            )
            return

            target_rounds = 3
            state = {"done": 0, "current": random.choice(TYPING_SENTENCES)}

            box = BoxLayout(orientation="vertical", padding=dp(14), spacing=dp(10))
            progress_lbl = make_wrapped_label(f"Tiến độ gõ phím: 0 / {target_rounds} câu chính xác", bold=True)
            sample_lbl = make_wrapped_label(f"Hãy gõ chính xác câu sau:\n\n{state['current']}", font_size="17sp", color=(1, 0.75, 0.35, 1))
            hint_telex = make_wrapped_label(
                "Hỗ trợ gõ tiếng Việt kiểu Telex (aa=â, ee=ê, oo=ô, aw=ă, ow=ơ, uw=ư, dd=đ; dấu: s, f, r, x, j). "
                "Hoặc bấm nút 'Gõ' bên phải để nhập bằng bàn phím Android gốc.",
                font_size="12sp",
                color=(0.72, 0.77, 0.86, 1),
            )
            input_row, input_box = make_vn_input_row(
                "Gõ lại câu mẫu tiếng Việt tại đây...",
                multiline=False,
                height=dp(48),
                dialog_title="Luyện gõ tiếng Việt",
            )
            box.add_widget(progress_lbl)
            box.add_widget(sample_lbl)
            box.add_widget(hint_telex)
            box.add_widget(input_row)

            popup = Popup(title="Luyện gõ phím trên Android", content=box, size_hint=(0.94, 0.78))

            def check_typing():
                typed_norm = " ".join(unicodedata.normalize("NFC", input_box.text).split())
                target_norm = " ".join(unicodedata.normalize("NFC", state["current"]).split())
                if typed_norm == target_norm:
                    state["done"] += 1
                    if state["done"] >= target_rounds:
                        try:
                            minutes = self.store.reward_typing()
                        except ValueError as err:
                            self.show_alert("Lỗi", str(err))
                            return
                        popup.dismiss()
                        self.announce_reward(minutes)
                        return
                    state["current"] = random.choice(TYPING_SENTENCES)
                    progress_lbl.text = f"Tiến độ gõ phím: {state['done']} / {target_rounds} câu chính xác"
                    sample_lbl.text = f"Hãy gõ chính xác câu sau:\n\n{state['current']}"
                    input_box.text = ""
                else:
                    self.show_alert("Chưa khớp", "Câu em gõ chưa khớp hoàn toàn với câu mẫu. Hãy kiểm tra lại dấu câu và chính tả nhé!")

            row = BoxLayout(size_hint_y=None, height=dp(46), spacing=dp(8))
            row.add_widget(make_btn("Kiểm tra câu gõ", check_typing, primary=True))
            row.add_widget(make_btn("Đóng", popup.dismiss))
            box.add_widget(row)
            popup.open()

        def open_ai_study_popup(self):
            lessons = self.store.ai_lessons(visible_only=True)
            if not lessons:
                self.show_alert("Học với AI", "Chưa có bài học AI nào hiển thị.")
                return
            progress = self.store.reward_progress()
            available_lessons = [
                l for l in lessons
                if not progress["tasks"].get(f"ai_lesson:{l['id']}", {}).get("reason")
            ]
            if not available_lessons:
                self.show_alert("Học với AI", "Đã hết lượt thưởng hôm nay. Hẹn em ngày mai!")
                return

            box = BoxLayout(orientation="vertical", padding=dp(12), spacing=dp(10))
            top_row = BoxLayout(size_hint_y=None, height=dp(52), spacing=dp(8))

            lesson_map = {}
            spinner_values = []
            for l in lessons:
                t_state = progress["tasks"].get(f"ai_lesson:{l['id']}", {})
                order_txt = "Ngẫu nhiên" if l.get("random_order", True) else "Theo thứ tự"
                if t_state.get("attempt_limit_reached"):
                    label = f"🔒 [Đã xong vòng này] {l['title']}"
                else:
                    label = f"{l['title']} ({order_txt} · {l['target_questions']} câu)"
                lesson_map[label] = l
                spinner_values.append(label)

            first_label = next(
                lbl for lbl, l in lesson_map.items() if l["id"] == available_lessons[0]["id"]
            )
            lesson_spinner = WrappedSpinner(text=first_label, values=spinner_values)
            top_row.add_widget(lesson_spinner)

            banner_lbl = make_wrapped_label("", bold=True, color=(0.64, 0.94, 0.86, 1))
            prompt_lbl = make_wrapped_label("", font_size="16sp", bold=True, color=(1, 0.74, 0.35, 1))
            short_row, short_input = make_vn_input_row(
                "Nhập đáp án của em (hỗ trợ Telex tiếng Việt)...",
                multiline=False,
                height=dp(46),
                dialog_title="Nhập câu trả lời",
            )
            answer_holder = GridLayout(cols=1, spacing=dp(8), size_hint_y=None)
            answer_holder.bind(minimum_height=answer_holder.setter("height"))

            question_scroll = ScrollView(size_hint_y=0.58)
            question_container = GridLayout(cols=1, spacing=dp(10), size_hint_y=None, padding=dp(4))
            question_container.bind(minimum_height=question_container.setter("height"))
            question_container.add_widget(prompt_lbl)
            question_container.add_widget(answer_holder)
            question_scroll.add_widget(question_container)

            feedback_scroll = ScrollView(size_hint_y=0.42)
            feedback_lbl = make_wrapped_label(
                "Sau khi em kiểm tra đáp án, Gia sư AI sẽ giải thích chi tiết tại đây."
            )
            feedback_scroll.add_widget(feedback_lbl)

            popup = Popup(title="Học bài với Gia sư AI (Gemini)", content=box, size_hint=(0.96, 0.95))
            awaiting_next = {"value": False}
            active_choice_selector = {"widget": None}

            def render_current_question():
                lesson = self.controller.active_ai_lesson
                q = self.controller.active_ai_question
                order_txt = "Ngẫu nhiên" if lesson.get("random_order", True) else "Theo thứ tự"
                banner_lbl.text = (
                    f"Vòng AI {self.store.reward_progress().get('ai_round', 1)} · {lesson['title']} ({order_txt}) · "
                    f"Tiến độ: {self.controller.ai_correct_count}/{self.controller.ai_target_count} câu đúng"
                )
                prompt_lbl.text = (
                    f"Câu hỏi (Mục tiêu câu đúng thứ {self.controller.ai_correct_count + 1}/"
                    f"{self.controller.ai_target_count}):\n{q['prompt']}"
                )
                answer_holder.clear_widgets()
                active_choice_selector["widget"] = None
                if q["kind"] == "choice":
                    selector = ChoiceSelector(list(q["choices"]))
                    active_choice_selector["widget"] = selector
                    answer_holder.add_widget(selector)
                else:
                    short_input.text = ""
                    short_input.disabled = False
                    answer_holder.add_widget(short_row)
                question_scroll.scroll_y = 1
                awaiting_next["value"] = False
                check_btn.text = "Kiểm tra đáp án"

            def load_chosen_lesson(*_):
                chosen = lesson_map.get(lesson_spinner.text)
                if not chosen:
                    return
                try:
                    self.controller.start_ai_session(chosen["id"])
                    feedback_lbl.text = "Hãy đọc kỹ câu hỏi và trả lời nhé!"
                    render_current_question()
                except ValueError as err:
                    self.show_alert("Bài học đã khóa trong vòng này", str(err))

            start_lesson_btn = make_btn("Chọn bài", load_chosen_lesson, primary=True, height=dp(52))
            start_lesson_btn.size_hint_x = None
            start_lesson_btn.width = dp(105)
            top_row.add_widget(start_lesson_btn)

            def on_check_or_next():
                if awaiting_next["value"]:
                    try:
                        self.controller.next_ai_question()
                        render_current_question()
                    except ValueError as err:
                        self.show_alert("Lỗi AI", str(err))
                    return

                q = self.controller.active_ai_question
                if not q:
                    return
                if q["kind"] == "choice":
                    sel = active_choice_selector["widget"]
                    ans = sel.selected_index if sel is not None else -1
                else:
                    ans = short_input.text
                try:
                    result = self.controller.submit_ai_answer(ans)
                except ValueError as err:
                    self.show_alert("Chưa nhập đáp án", str(err))
                    return

                if active_choice_selector["widget"] is not None:
                    active_choice_selector["widget"].set_disabled(True)
                short_input.disabled = True
                if result["correct"]:
                    feedback_lbl.text = (
                        f"✅ CHÍNH XÁC! (+1 câu đúng · {result['correct_count']}/{result['target_count']})\n\n"
                        f"{result['feedback']}"
                    )
                    if result["completed_lesson"]:
                        popup.dismiss()
                        self.announce_reward(result["minutes"])
                        return
                else:
                    feedback_lbl.text = (
                        "❌ CHƯA ĐÚNG (Câu này không tính điểm. Hãy xem lời giải bên dưới, "
                        "Gia sư AI sẽ đưa câu hỏi tương tự để em làm lại nhé!)\n\n"
                        f"{result['feedback']}"
                    )
                banner_lbl.text = (
                    f"Tiến độ: {result['correct_count']}/{result['target_count']} câu đúng"
                )
                awaiting_next["value"] = True
                check_btn.text = "Câu hỏi tiếp theo →"

            box.add_widget(top_row)
            box.add_widget(banner_lbl)
            box.add_widget(question_scroll)
            box.add_widget(make_wrapped_label("Lời giảng của Gia sư AI:", bold=True))
            box.add_widget(feedback_scroll)

            btn_row = BoxLayout(size_hint_y=None, height=dp(48), spacing=dp(8))
            check_btn = make_btn("Kiểm tra đáp án", on_check_or_next, primary=True)
            btn_row.add_widget(check_btn)
            btn_row.add_widget(make_btn("Quay lại", popup.dismiss))
            box.add_widget(btn_row)

            load_chosen_lesson()
            popup.open()

        def prompt_parent_login(self):
            if not self.store.get("password"):
                self._open_set_password_popup(first_setup=True)
                return
            box = BoxLayout(orientation="vertical", padding=dp(14), spacing=dp(10))
            box.add_widget(make_wrapped_label("Nhập mật khẩu quản lý của cha mẹ:"))
            pw_input = TextInput(password=True, multiline=False, hint_text="Mật khẩu cha mẹ", size_hint_y=None, height=dp(44))
            box.add_widget(pw_input)
            popup = Popup(title="Xác thực Cha mẹ", content=box, size_hint=(0.88, 0.45))

            def verify():
                try:
                    ok = self.store.authenticate(pw_input.text)
                except ValueError as err:
                    self.show_alert("Tạm khóa", str(err))
                    return
                if not ok:
                    self.show_alert("Sai mật khẩu", "Mật khẩu không đúng. Sai 5 lần sẽ tạm khóa 60 giây.")
                    return
                popup.dismiss()
                self._open_parent_dashboard()

            row = BoxLayout(size_hint_y=None, height=dp(46), spacing=dp(8))
            row.add_widget(make_btn("Đăng nhập", verify, primary=True))
            row.add_widget(make_btn("Hủy", popup.dismiss))
            box.add_widget(row)
            popup.open()

        def _open_parent_dashboard(self):
            self.controller.parent_open = True
            platform_android.stop_android_kiosk_lock()

            box = BoxLayout(orientation="vertical", padding=dp(10), spacing=dp(8))
            tabs = TabbedPanel(do_default_tab=False, tab_width=dp(135))

            # Tab 1: Thưởng & Thời gian
            tab_reward = TabbedPanelItem(text="Lượt thưởng")
            reward_box = BoxLayout(orientation="vertical", padding=dp(12), spacing=dp(10))
            settings = self.store.settings()
            reward_box.add_widget(make_wrapped_label("Tổng số lần thưởng tối đa mỗi ngày (0 - 100):"))
            limit_in = TextInput(text=str(settings["daily_reward_limit"]), multiline=False, input_filter="int", size_hint_y=None, height=dp(42))
            reward_box.add_widget(limit_in)
            reward_box.add_widget(make_wrapped_label("Số phút mỗi lần thưởng (1 - 240 phút):"))
            min_in = TextInput(text=str(settings["reward_minutes"] or 15), multiline=False, input_filter="int", size_hint_y=None, height=dp(42))
            reward_box.add_widget(min_in)

            def save_reward():
                try:
                    self.store.configure({
                        "daily_reward_limit": int(limit_in.text or "0"),
                        "reward_minutes": int(min_in.text or "15"),
                    })
                    self.refresh_learning_screen()
                    self.show_alert("Đã lưu", "Đã lưu thiết lập thời gian và lượt thưởng.")
                except ValueError as err:
                    self.show_alert("Lỗi", str(err))

            reward_box.add_widget(make_btn("Lưu thiết lập thưởng", save_reward, primary=True))
            reward_box.add_widget(
                make_btn(
                    "Thu hồi thời gian thưởng hiện tại",
                    lambda: (self.store.revoke_time(), self.refresh_learning_screen(), self.show_alert("Đã thu hồi", "Đã thu hồi thời gian thưởng.")),
                    danger=True,
                )
            )
            reward_box.add_widget(make_btn("Đổi mật khẩu cha mẹ", lambda: self._open_set_password_popup(False)))
            reward_box.add_widget(WidgetSpacer())
            tab_reward.add_widget(reward_box)
            tabs.add_widget(tab_reward)

            # Tab 2: Học với AI (Gemini)
            tab_ai = TabbedPanelItem(text="Học với AI")
            ai_box = BoxLayout(orientation="vertical", padding=dp(10), spacing=dp(8))
            api_row = BoxLayout(size_hint_y=None, height=dp(42), spacing=dp(6))
            api_in = TextInput(
                text=settings.get("gemini_api_key", ""),
                password=True,
                multiline=False,
                hint_text="Gemini API Key (AIzaSy...)",
            )
            api_row.add_widget(api_in)
            toggle_pw_btn = make_btn("Hiện/Ẩn", lambda: setattr(api_in, "password", not api_in.password), height=dp(42))
            toggle_pw_btn.size_hint_x = None
            toggle_pw_btn.width = dp(90)
            api_row.add_widget(toggle_pw_btn)
            ai_box.add_widget(api_row)

            model_row = BoxLayout(size_hint_y=None, height=dp(42), spacing=dp(6))
            model_ids = [m[0] for m in ai_tutor.GEMINI_MODELS]
            cur_model = settings.get("gemini_model", ai_tutor.DEFAULT_GEMINI_MODEL)
            model_sp = WrappedSpinner(text=cur_model if cur_model in model_ids else ai_tutor.DEFAULT_GEMINI_MODEL, values=model_ids)
            target_in = TextInput(
                text=str(settings.get("ai_target_questions", 10)),
                multiline=False,
                input_filter="int",
                hint_text="Số câu đúng",
                size_hint_x=None,
                width=dp(90),
            )
            model_row.add_widget(model_sp)
            model_row.add_widget(target_in)
            ai_box.add_widget(model_row)

            ai_lessons_scroll = ScrollView()
            ai_lessons_grid = GridLayout(cols=1, spacing=dp(6), size_hint_y=None)
            ai_lessons_grid.bind(minimum_height=ai_lessons_grid.setter("height"))
            ai_lessons_scroll.add_widget(ai_lessons_grid)

            def refresh_ai_list():
                ai_lessons_grid.clear_widgets()
                for lesson in self.store.ai_lessons():
                    row = BoxLayout(size_hint_y=None, height=dp(52), spacing=dp(4))
                    vis_txt = "Hiện" if lesson["visible"] else "Ẩn"
                    ord_txt = "Ngẫu nhiên" if lesson.get("random_order", True) else "Thứ tự"
                    info_lbl = make_wrapped_label(
                        f"[{vis_txt} · {ord_txt}] {lesson['title']} "
                        f"({lesson['target_questions']} câu · Kho: {len(lesson['question_bank'])})",
                        font_size="13sp",
                    )
                    row.add_widget(info_lbl)
                    b_vis = make_btn(
                        "Ẩn/Hiện",
                        lambda lid=lesson["id"], v=lesson["visible"]: (
                            self.store.set_ai_lesson_visible(lid, not v),
                            refresh_ai_list(),
                        ),
                        height=dp(44),
                    )
                    b_vis.size_hint_x = None
                    b_vis.width = dp(82)
                    b_ord = make_btn(
                        "Đổi TT",
                        lambda lid=lesson["id"], r=lesson.get("random_order", True): (
                            self.store.set_ai_lesson_random_order(lid, not r),
                            refresh_ai_list(),
                        ),
                        height=dp(44),
                    )
                    b_ord.size_hint_x = None
                    b_ord.width = dp(78)
                    b_gen = make_btn(
                        "+15 câu AI",
                        lambda l=lesson: pregen_lesson(l),
                        primary=True,
                        height=dp(44),
                    )
                    b_gen.size_hint_x = None
                    b_gen.width = dp(95)
                    row.add_widget(b_vis)
                    row.add_widget(b_ord)
                    row.add_widget(b_gen)
                    ai_lessons_grid.add_widget(row)

            def save_ai_config():
                try:
                    t_val = int(target_in.text or "10")
                    self.store.configure({
                        "gemini_api_key": api_in.text.strip(),
                        "gemini_model": model_sp.text,
                        "ai_target_questions": t_val,
                    })
                    for lesson in self.store.ai_lessons():
                        self.store.save_ai_lesson(
                            title=lesson["title"],
                            subject=lesson["subject"],
                            description=lesson["description"],
                            visible=lesson["visible"],
                            target_questions=t_val,
                            minutes=lesson["minutes"],
                            question_bank=lesson["question_bank"],
                            lesson_id=lesson["id"],
                            random_order=lesson.get("random_order", True),
                        )
                    refresh_ai_list()
                    self.refresh_learning_screen()
                    self.show_alert("Đã lưu", f"Đã lưu Gemini API Key và áp dụng mục tiêu {t_val} câu đúng.")
                except ValueError as err:
                    self.show_alert("Lỗi", str(err))

            def pregen_lesson(lesson: dict):
                key = api_in.text.strip() or self.store.settings().get("gemini_api_key", "")
                mdl = model_sp.text or ai_tutor.DEFAULT_GEMINI_MODEL
                try:
                    new_qs = ai_tutor.generate_question_batch(
                        key,
                        lesson,
                        count=15,
                        model=mdl,
                        avoid_prompts=[q["prompt"] for q in lesson["question_bank"]],
                    )
                    total = self.store.append_ai_lesson_questions(lesson["id"], new_qs)
                    refresh_ai_list()
                    self.show_alert("Thành công", f"Đã tạo thêm câu hỏi bằng Gemini. Tổng kho bài này: {total} câu.")
                except ValueError as err:
                    self.show_alert("Lỗi Gemini API", str(err))

            ai_box.add_widget(make_btn("Lưu cấu hình AI & Áp dụng số câu", save_ai_config, primary=True, height=dp(42)))
            ai_box.add_widget(ai_lessons_scroll)
            refresh_ai_list()
            tab_ai.add_widget(ai_box)
            tabs.add_widget(tab_ai)

            # Tab 3: Kho đề bài & Nhập JSON
            tab_exams = TabbedPanelItem(text="Kho đề bài")
            ex_box = BoxLayout(orientation="vertical", padding=dp(10), spacing=dp(8))
            ex_scroll = ScrollView()
            ex_grid = GridLayout(cols=1, spacing=dp(6), size_hint_y=None)
            ex_grid.bind(minimum_height=ex_grid.setter("height"))
            ex_scroll.add_widget(ex_grid)

            def refresh_ex_list():
                ex_grid.clear_widgets()
                for ex in self.store.exercises():
                    row = BoxLayout(size_hint_y=None, height=dp(48), spacing=dp(6))
                    vis = "Hiện" if ex["visible"] else "Ẩn"
                    row.add_widget(make_wrapped_label(f"[{vis}] {ex['subject']} · {ex['title']}", font_size="13sp"))
                    b_toggle = make_btn(
                        "Hiện/Ẩn",
                        lambda eid=ex["id"], v=ex["visible"]: (
                            self.store.set_visible(eid, not v),
                            refresh_ex_list(),
                            self.refresh_learning_screen(),
                        ),
                        height=dp(42),
                    )
                    b_toggle.size_hint_x = None
                    b_toggle.width = dp(95)
                    row.add_widget(b_toggle)
                    ex_grid.add_widget(row)

            json_in = TextInput(
                multiline=True,
                hint_text='Dán JSON đề thi vào đây ({"title": "...", "questions": [...]}) để thêm đề mới...',
                size_hint_y=None,
                height=dp(90),
            )

            def import_json_now():
                try:
                    ids = self.store.import_exam_json(json_in.text)
                    json_in.text = ""
                    refresh_ex_list()
                    self.refresh_learning_screen()
                    self.show_alert("Thành công", f"Đã nhập {len(ids)} đề thi từ JSON.")
                except ValueError as err:
                    self.show_alert("Lỗi JSON", str(err))

            ex_box.add_widget(ex_scroll)
            ex_box.add_widget(json_in)
            ex_box.add_widget(make_btn("Thêm đề từ JSON", import_json_now, primary=True, height=dp(44)))
            refresh_ex_list()
            tab_exams.add_widget(ex_box)
            tabs.add_widget(tab_exams)

            # Tab 4: Duyệt bài tự luận
            tab_review = TabbedPanelItem(text="Duyệt bài")
            rev_box = BoxLayout(orientation="vertical", padding=dp(10), spacing=dp(8))
            rev_scroll = ScrollView()
            rev_grid = GridLayout(cols=1, spacing=dp(8), size_hint_y=None)
            rev_grid.bind(minimum_height=rev_grid.setter("height"))
            rev_scroll.add_widget(rev_grid)

            def refresh_pending_list():
                rev_grid.clear_widgets()
                pending = self.store.pending()
                if not pending:
                    rev_grid.add_widget(make_wrapped_label("Chưa có bài tự luận nào chờ duyệt."))
                    return
                for sub in pending:
                    lines = [f"{sub['day']} · {sub['title']} (+{sub['minutes']} phút)"]
                    for idx, (q, a) in enumerate(zip(sub["questions"], sub["answers"])):
                        lines.append(f"Câu {idx + 1}: {q['prompt']}\nTrả lời: {a}")
                    rev_grid.add_widget(make_wrapped_label("\n".join(lines), font_size="13sp"))
                    act = BoxLayout(size_hint_y=None, height=dp(42), spacing=dp(8))
                    act.add_widget(
                        make_btn(
                            "Duyệt & Thưởng",
                            lambda sid=sub["id"]: (
                                self.store.review(sid, True),
                                refresh_pending_list(),
                                self.refresh_learning_screen(),
                            ),
                            primary=True,
                            height=dp(40),
                        )
                    )
                    act.add_widget(
                        make_btn(
                            "Yêu cầu làm lại",
                            lambda sid=sub["id"]: (
                                self.store.review(sid, False),
                                refresh_pending_list(),
                                self.refresh_learning_screen(),
                            ),
                            danger=True,
                            height=dp(40),
                        )
                    )
                    rev_grid.add_widget(act)

            refresh_pending_list()
            rev_box.add_widget(rev_scroll)
            tab_review.add_widget(rev_box)
            tabs.add_widget(tab_review)

            # Tab 5: Cập nhật tự động
            tab_update = TabbedPanelItem(text="Cập nhật")
            upd_box = BoxLayout(orientation="vertical", padding=dp(12), spacing=dp(8))
            upd_box.add_widget(
                make_wrapped_label(f"Phiên bản hiện tại: v{APP_VERSION}", bold=True, color=(0.31, 0.93, 0.77, 1))
            )
            auto_row = BoxLayout(size_hint_y=None, height=dp(36), spacing=dp(8))
            auto_cb = CheckBox(active=bool(settings.get("auto_check_updates", True)), size_hint_x=None, width=dp(36))
            auto_row.add_widget(auto_cb)
            auto_row.add_widget(make_wrapped_label("Tự động kiểm tra phiên bản mới khi mở ứng dụng", font_size="14sp"))
            upd_box.add_widget(auto_row)

            repo_in = TextInput(
                text=settings.get("update_repo", updater.DEFAULT_UPDATE_REPO),
                multiline=False,
                hint_text="Kho GitHub (ví dụ: anhquan7575/Kidsroom)",
                size_hint_y=None,
                height=dp(42),
            )
            upd_box.add_widget(repo_in)

            upd_status_lbl = make_wrapped_label(
                self.controller.available_update["message"]
                if self.controller.available_update
                else "Bấm 'Kiểm tra cập nhật ngay' để kiểm tra phiên bản Android mới.",
                bold=True,
                color=(0.64, 0.94, 0.86, 1),
            )
            upd_box.add_widget(upd_status_lbl)

            upd_notes_scroll = ScrollView()
            upd_notes_lbl = make_wrapped_label(
                self.controller.available_update.get("release_notes", "")
                if self.controller.available_update
                else "Ghi chú phát hành sẽ hiển thị tại đây."
            )
            upd_notes_scroll.add_widget(upd_notes_lbl)
            upd_box.add_widget(upd_notes_scroll)

            install_apk_btn = make_btn(
                "Tải & Cài đặt bản mới (.apk)",
                lambda: install_latest_apk(),
                primary=True,
                height=dp(44),
            )
            install_apk_btn.disabled = not bool(
                self.controller.available_update and self.controller.available_update.get("has_update")
            )

            def save_upd_cfg():
                try:
                    repo_val = repo_in.text.strip() or updater.DEFAULT_UPDATE_REPO
                    updater._validate_repo(repo_val)
                    self.store.configure({
                        "auto_check_updates": bool(auto_cb.active),
                        "update_repo": repo_val,
                    })
                    self.show_alert("Đã lưu", "Đã lưu thiết lập cập nhật tự động.")
                except ValueError as err:
                    self.show_alert("Lỗi", str(err))

            def run_upd_check():
                upd_status_lbl.text = "Đang kiểm tra phiên bản mới từ GitHub..."
                repo_val = repo_in.text.strip() or updater.DEFAULT_UPDATE_REPO

                def _bg():
                    try:
                        info = updater.check_for_update(APP_VERSION, repo_val)
                        self.controller.available_update = info

                        def _ui(*_):
                            upd_status_lbl.text = info.get("message", "")
                            upd_notes_lbl.text = info.get("release_notes") or "Không có ghi chú phát hành."
                            install_apk_btn.disabled = not bool(info.get("has_update"))
                            if info.get("has_update"):
                                self.parent_btn.text = f"Cha mẹ · Bản mới v{info['latest_version']}"
                            else:
                                self.parent_btn.text = "Cha mẹ · Quản lý"

                        Clock.schedule_once(_ui, 0)
                    except Exception as err:
                        err_msg = str(err)
                        Clock.schedule_once(lambda *_: setattr(upd_status_lbl, "text", f"Lỗi: {err_msg}"), 0)

                threading.Thread(target=_bg, daemon=True).start()

            def install_latest_apk():
                info = self.controller.available_update
                if not info or not info.get("has_update"):
                    self.show_alert("Thông báo", "Hiện chưa có bản cập nhật mới.")
                    return
                target_url = info.get("download_url") or info.get("release_url")
                if not platform_android.open_url_in_browser(target_url):
                    self.show_alert("Liên kết tải bản mới", f"Hãy mở đường dẫn sau để tải file APK:\n{target_url}")

            upd_actions = BoxLayout(size_hint_y=None, height=dp(44), spacing=dp(6))
            upd_actions.add_widget(make_btn("Lưu cài đặt", save_upd_cfg, height=dp(44)))
            upd_actions.add_widget(make_btn("Kiểm tra ngay", run_upd_check, primary=True, height=dp(44)))
            upd_box.add_widget(upd_actions)
            upd_box.add_widget(install_apk_btn)
            tab_update.add_widget(upd_box)
            tabs.add_widget(tab_update)

            # Tab 6: Đồng bộ Google Drive
            tab_drive = TabbedPanelItem(text="Google Drive")
            drv_scroll = ScrollView()
            drv_box = GridLayout(cols=1, spacing=dp(8), size_hint_y=None, padding=dp(10))
            drv_box.bind(minimum_height=drv_box.setter("height"))

            drv_box.add_widget(make_wrapped_label("1. Máy Cha mẹ — Tải dữ liệu lên Google Drive:", bold=True, color=(1, 0.74, 0.35, 1)))
            up_target_in = TextInput(
                text=settings.get("sync_upload_target", ""),
                multiline=False,
                hint_text="URL Google Apps Script (https://script.google.com/macros/s/.../exec)",
                size_hint_y=None,
                height=dp(42),
            )
            drv_box.add_widget(up_target_in)
            up_secret_in = TextInput(
                text=settings.get("sync_upload_secret", ""),
                password=True,
                multiline=False,
                hint_text="Mã bảo mật (tùy chọn)",
                size_hint_y=None,
                height=dp(42),
            )
            drv_box.add_widget(up_secret_in)

            drv_status = make_wrapped_label(
                "Dán URL Google Drive vào mục 2 trên máy của con để tự động đồng bộ giống máy cha mẹ.",
                color=(0.64, 0.94, 0.86, 1),
            )

            def do_upload_drive():
                target_val = up_target_in.text.strip()
                secret_val = up_secret_in.text.strip()
                if not target_val:
                    self.show_alert("Thiếu URL", "Hãy nhập URL Google Apps Script trước khi tải lên.")
                    return
                drv_status.text = "Đang tải dữ liệu lên Google Drive..."
                bundle = self.store.export_sync_bundle(include_api_key=True)
                self.store.configure({"sync_upload_target": target_val, "sync_upload_secret": secret_val})

                def _bg():
                    try:
                        res = drive_sync.upload_sync_bundle_to_drive(bundle, target_val, secret=secret_val)
                        msg = res.get("message", "Đã tải lên thành công!")
                        Clock.schedule_once(lambda *_: (setattr(drv_status, "text", msg), self.show_alert("Đã tải lên Google Drive", msg)), 0)
                    except Exception as err:
                        emsg = str(err)
                        Clock.schedule_once(lambda *_: (setattr(drv_status, "text", f"Lỗi: {emsg}"), self.show_alert("Lỗi tải lên", emsg)), 0)

                threading.Thread(target=_bg, daemon=True).start()

            drv_box.add_widget(make_btn("Tải dữ liệu lên Google Drive", do_upload_drive, primary=True, height=dp(44)))

            drv_box.add_widget(make_wrapped_label("2. Máy của Con — Tự động đồng bộ từ Google Drive:", bold=True, color=(1, 0.74, 0.35, 1)))
            dl_url_in = TextInput(
                text=settings.get("sync_download_url", ""),
                multiline=False,
                hint_text="Link chia sẻ Google Drive (https://drive.google.com/file/d/.../view) hoặc URL Apps Script",
                size_hint_y=None,
                height=dp(42),
            )
            drv_box.add_widget(dl_url_in)

            auto_sync_row = BoxLayout(size_hint_y=None, height=dp(36), spacing=dp(8))
            auto_sync_cb = CheckBox(active=bool(settings.get("auto_sync_enabled", True)), size_hint_x=None, width=dp(36))
            auto_sync_row.add_widget(auto_sync_cb)
            auto_sync_row.add_widget(make_wrapped_label("Tự động đồng bộ dữ liệu mới từ Google Drive", font_size="14sp"))
            drv_box.add_widget(auto_sync_row)

            def save_drv_cfg():
                self.store.configure({
                    "sync_upload_target": up_target_in.text.strip(),
                    "sync_upload_secret": up_secret_in.text.strip(),
                    "sync_download_url": dl_url_in.text.strip(),
                    "auto_sync_enabled": bool(auto_sync_cb.active),
                })
                self.show_alert("Đã lưu", "Đã lưu thiết lập đồng bộ Google Drive.")

            def do_sync_drive_now():
                src_val = dl_url_in.text.strip()
                if not src_val:
                    self.show_alert("Thiếu đường dẫn", "Hãy dán đường dẫn Google Drive trước khi đồng bộ.")
                    return
                self.store.configure({
                    "sync_download_url": src_val,
                    "auto_sync_enabled": bool(auto_sync_cb.active),
                })
                drv_status.text = "Đang tải dữ liệu đồng bộ từ Google Drive..."

                def _bg():
                    try:
                        bundle = drive_sync.download_sync_bundle(src_val)

                        def _apply(*_):
                            try:
                                res = self.store.apply_sync_bundle(bundle, force=True)
                                refresh_ex_list()
                                refresh_ai_list()
                                self.refresh_learning_screen()
                                drv_status.text = res["message"]
                                self.show_alert("Đồng bộ thành công", res["message"])
                            except Exception as err:
                                drv_status.text = f"Lỗi: {err}"
                                self.show_alert("Lỗi đồng bộ", str(err))

                        Clock.schedule_once(_apply, 0)
                    except Exception as err:
                        emsg = str(err)
                        Clock.schedule_once(lambda *_: (setattr(drv_status, "text", f"Lỗi: {emsg}"), self.show_alert("Lỗi đồng bộ", emsg)), 0)

                threading.Thread(target=_bg, daemon=True).start()

            drv_actions = BoxLayout(size_hint_y=None, height=dp(44), spacing=dp(6))
            drv_actions.add_widget(make_btn("Lưu đường dẫn", save_drv_cfg, height=dp(44)))
            drv_actions.add_widget(make_btn("Đồng bộ ngay", do_sync_drive_now, primary=True, height=dp(44)))
            drv_box.add_widget(drv_actions)
            drv_box.add_widget(drv_status)

            drv_scroll.add_widget(drv_box)
            tab_drive.add_widget(drv_scroll)
            tabs.add_widget(tab_drive)

            box.add_widget(tabs)

            popup = Popup(
                title="Quản lý của Cha mẹ (Android)",
                content=box,
                size_hint=(0.98, 0.96),
                auto_dismiss=False,
            )

            def close_management():
                self.controller.parent_open = False
                popup.dismiss()
                if not self.controller.using_reward_time:
                    platform_android.start_android_kiosk_lock()
                self.refresh_learning_screen()

            def exit_app_immediately():
                self.controller.parent_open = False
                platform_android.stop_android_kiosk_lock()
                popup.dismiss()
                self.stop()

            bottom_row = BoxLayout(size_hint_y=None, height=dp(48), spacing=dp(8))
            bottom_row.add_widget(make_btn("Thoát hẳn ứng dụng", exit_app_immediately, danger=True))
            bottom_row.add_widget(make_btn("Đóng quản lý", close_management, primary=True))
            box.add_widget(bottom_row)
            popup.open()

    class WidgetSpacer(Label):
        pass

    KidsroomAndroidApp().run()
