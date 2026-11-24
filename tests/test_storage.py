import os
os.environ["QT_QPA_PLATFORM"] = "offscreen"

import json
import logging
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PySide6.QtWidgets import QApplication, QMessageBox

from kidsroom import storage
from kidsroom.core import Store


class StorageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.addCleanup(self.remove_log_handlers)
        self.root = Path(self.temporary.name)
        local = self.root / "LocalAppData"
        local.mkdir()
        environment = patch.dict(os.environ, {"LOCALAPPDATA": str(local)}, clear=False)
        environment.start()
        self.addCleanup(environment.stop)
        self.session = local / "Kidsroom"
        self.folder = self.root / "HocTap"

    def remove_log_handlers(self):
        root = logging.getLogger()
        for handler in list(root.handlers):
            if getattr(handler, storage._LOG_HANDLER_FLAG, False):
                root.removeHandler(handler)
                handler.close()

    def create_database(self, name="saved.sqlite3", folder=None) -> Path:
        path = (folder or self.folder) / name
        store = Store(path)
        store.set_password("parent123")
        store.close()
        return path

    def test_anchor_records_the_data_folder(self):
        self.assertEqual(storage.session_dir(), self.session)
        self.assertEqual(storage.anchor_path(), self.session / "data-folder.txt")
        storage.remember_folder(self.folder)
        self.assertEqual(storage.read_folder(), self.folder)
        self.assertEqual(storage.anchor_path().read_text(encoding="utf-8").strip(),
                         str(self.folder))
        self.assertEqual(sorted(p.name for p in self.session.iterdir()),
                         ["data-folder.txt"])

    def test_ignores_missing_empty_or_relative_anchors(self):
        self.assertIsNone(storage.read_folder())
        self.session.mkdir(parents=True)
        for payload in ("  \n", "HocTap\\du-lieu\n"):
            with self.subTest(payload=payload):
                storage.anchor_path().write_text(payload, encoding="utf-8")
                self.assertIsNone(storage.read_folder())

    def test_manifest_and_log_live_in_the_data_folder(self):
        storage.remember_database(self.folder / "kidsroom.sqlite3")
        manifest = json.loads((self.folder / "storage.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest, {
            "app": "Kidsroom", "version": 1, "database": "kidsroom.sqlite3",
        })
        self.assertEqual(storage.database_in(self.folder), self.folder / "kidsroom.sqlite3")
        self.assertEqual(storage.log_path(self.folder), self.folder / "app.log")

    def test_manifest_falls_back_to_the_default_file_name(self):
        self.folder.mkdir(parents=True)
        self.assertEqual(storage.database_in(self.folder),
                         self.folder / storage.DEFAULT_FILE_NAME)
        for payload in ('{"database": "../../etc/passwd"}', "[]", "not json"):
            with self.subTest(payload=payload):
                (self.folder / "storage.json").write_text(payload, encoding="utf-8")
                self.assertEqual(storage.database_in(self.folder),
                                 self.folder / storage.DEFAULT_FILE_NAME)

    def test_existing_kidsroom_database_is_accepted(self):
        self.assertTrue(storage.usable(self.create_database()))

    def test_other_sqlite_file_is_refused(self):
        stranger = self.folder / "other.sqlite3"
        stranger.parent.mkdir(parents=True)
        connection = sqlite3.connect(stranger)
        connection.execute("CREATE TABLE notes (body TEXT)")
        connection.commit()
        connection.close()
        self.assertFalse(storage.usable(stranger))

    def test_missing_and_empty_files_are_accepted(self):
        self.assertTrue(storage.usable(self.root / "new.sqlite3"))
        empty = self.root / "empty.sqlite3"
        empty.touch()
        self.assertTrue(storage.usable(empty))

    def test_resolve_returns_the_remembered_location_without_asking(self):
        database = self.create_database()
        storage.remember_database(database)
        with patch.object(storage, "ask_database") as ask:
            self.assertEqual(storage.resolve_database(), database)
        ask.assert_not_called()

    def test_resolve_uses_a_renamed_database_from_the_manifest(self):
        storage.remember_database(self.create_database("bai-hoc-2026.sqlite3"))
        with patch.object(storage, "ask_database") as ask:
            self.assertEqual(storage.resolve_database(),
                             self.folder / "bai-hoc-2026.sqlite3")
        ask.assert_not_called()

    def test_resolve_keeps_an_installation_that_predates_the_choice(self):
        self.session.mkdir(parents=True)
        (self.session / "data.sqlite3").touch()
        with patch.object(storage, "ask_database") as ask:
            self.assertEqual(storage.resolve_database(),
                             self.session / "data.sqlite3")
        ask.assert_not_called()

    def test_resolve_migrates_the_previous_absolute_pointer(self):
        old = self.root / "OldFolder" / "kidsroom.sqlite3"
        old.parent.mkdir(parents=True)
        old.touch()
        self.session.mkdir(parents=True)
        (self.session / "storage.json").write_text(
            json.dumps({"database": str(old)}), encoding="utf-8"
        )
        with patch.object(storage, "ask_database") as ask:
            self.assertEqual(storage.resolve_database(), old)
        ask.assert_not_called()
        storage.remember_database(old)
        self.assertEqual(storage.read_folder(), old.parent)
        self.assertFalse((self.session / "storage.json").exists())
        self.assertTrue((old.parent / "storage.json").is_file())

    def test_resolve_asks_on_the_first_run_and_uses_the_choice(self):
        chosen = self.folder / "kidsroom.sqlite3"
        with patch.object(storage, "ask_database", return_value=chosen) as ask:
            self.assertEqual(storage.resolve_database(), chosen)
        ask.assert_called_once()
        # Nothing is remembered until the database actually opens.
        self.assertIsNone(storage.read_folder())

    def test_resolve_falls_back_to_the_default_when_cancelled(self):
        with patch.object(storage, "ask_database", return_value=None):
            self.assertEqual(storage.resolve_database(),
                             self.session / "data.sqlite3")

    def test_dialog_explains_the_folder_contents_and_returns_the_file(self):
        chosen = self.folder / "kidsroom.sqlite3"
        with patch(
            "kidsroom.storage.QMessageBox.information"
        ) as explanation, patch(
            "kidsroom.storage.QFileDialog.getSaveFileName",
            return_value=(str(chosen), storage.FILE_FILTER),
        ) as dialog:
            self.assertEqual(storage.ask_database(), chosen)
        text = explanation.call_args.args[2]
        self.assertIn("lần chạy đầu tiên", text)
        self.assertIn("storage.json", text)
        self.assertIn("app.log", text)
        self.assertEqual(dialog.call_args.args[2],
                         str(self.session / "data.sqlite3"))
        self.assertIn("*.sqlite3", dialog.call_args.args[3])

    def test_dialog_returns_none_when_the_parent_cancels(self):
        with patch("kidsroom.storage.QMessageBox.information"), \
                patch("kidsroom.storage.QFileDialog.getSaveFileName",
                      return_value=("", "")):
            self.assertIsNone(storage.ask_database())

    def test_dialog_refuses_another_programs_database_and_asks_again(self):
        stranger = self.folder / "other.sqlite3"
        stranger.parent.mkdir(parents=True)
        connection = sqlite3.connect(stranger)
        connection.execute("CREATE TABLE notes (body TEXT)")
        connection.commit()
        connection.close()
        chosen = self.folder / "kidsroom.sqlite3"
        with patch("kidsroom.storage.QMessageBox.information"), \
                patch(
                    "kidsroom.storage.QFileDialog.getSaveFileName",
                    side_effect=[(str(stranger), storage.FILE_FILTER),
                                 (str(chosen), storage.FILE_FILTER)],
                ) as dialog, patch(
                    "kidsroom.storage.QMessageBox.warning"
                ) as warning:
            self.assertEqual(storage.ask_database(), chosen)
        self.assertEqual(dialog.call_count, 2)
        self.assertIn(str(stranger), warning.call_args.args[2])

    def test_dialog_accepts_restoring_an_existing_kidsroom_database(self):
        backup = self.create_database()
        with patch("kidsroom.storage.QMessageBox.information"), \
                patch("kidsroom.storage.QFileDialog.getSaveFileName",
                      return_value=(str(backup), storage.FILE_FILTER)):
            self.assertEqual(storage.ask_database(), backup)
        store = Store(backup)
        try:
            self.assertTrue(store.authenticate("parent123"))
        finally:
            store.close()

    def test_choose_without_explanation_is_used_when_recovering(self):
        chosen = self.folder / "kidsroom.sqlite3"
        with patch("kidsroom.storage.QMessageBox.information") as explanation, \
                patch("kidsroom.storage.QFileDialog.getSaveFileName",
                      return_value=(str(chosen), storage.FILE_FILTER)):
            self.assertEqual(storage.choose_database(), chosen)
        explanation.assert_not_called()

    def test_recovery_offers_another_folder_when_the_file_is_unusable(self):
        chosen = self.folder / "kidsroom.sqlite3"
        with patch(
            "kidsroom.storage.QMessageBox.question",
            return_value=QMessageBox.StandardButton.Yes,
        ) as question, patch(
            "kidsroom.storage.QFileDialog.getSaveFileName",
            return_value=(str(chosen), storage.FILE_FILTER),
        ):
            self.assertEqual(
                storage.recover_database(self.root / "E" / "data.sqlite3",
                                         FileNotFoundError("gone")),
                chosen,
            )
        self.assertIn("Chọn thư mục khác", question.call_args.args[2])

    def test_recovery_keeps_the_old_location_when_the_parent_declines(self):
        with patch(
            "kidsroom.storage.QMessageBox.question",
            return_value=QMessageBox.StandardButton.No,
        ), patch("kidsroom.storage.QFileDialog.getSaveFileName") as dialog:
            self.assertIsNone(
                storage.recover_database(self.root / "E" / "data.sqlite3",
                                         FileNotFoundError("gone"))
            )
        dialog.assert_not_called()

    def test_logging_goes_into_the_data_folder(self):
        log = storage.configure_logging(self.folder)
        self.assertEqual(log, self.folder / "app.log")
        logging.getLogger("kidsroom.storage-test").warning("ghi từ thư mục dữ liệu")
        self.assertIn("ghi từ thư mục dữ liệu", log.read_text(encoding="utf-8"))

    def test_logging_falls_back_to_the_session_folder(self):
        blocked = self.root / "blocked"
        blocked.write_text("not a folder", encoding="utf-8")
        log = storage.configure_logging(blocked / "data")
        self.assertEqual(log, self.session / "app.log")
        self.assertTrue(log.is_file())

    def test_logging_keeps_a_single_handler_and_one_log_file(self):
        first = storage.configure_logging(self.folder)
        second = storage.configure_logging(self.session)
        handlers = [handler for handler in logging.getLogger().handlers
                    if getattr(handler, storage._LOG_HANDLER_FLAG, False)]
        self.assertEqual(len(handlers), 1)
        self.assertNotEqual(first, second)
        logging.getLogger("kidsroom.storage-test").warning("ghi lần hai")
        self.assertIn("ghi lần hai", second.read_text(encoding="utf-8"))

    def test_first_run_and_restart_keep_everything_in_one_folder(self):
        chosen = self.folder / "kidsroom.sqlite3"
        with patch.object(storage, "ask_database", return_value=chosen):
            database = storage.resolve_database()
        storage.configure_logging(database.parent)
        store = Store(database)
        store.set_password("parent123")
        store.close()
        storage.remember_database(database)
        logging.getLogger("kidsroom.storage-test").warning("nhật ký trong thư mục")
        with patch.object(storage, "ask_database") as ask:
            self.assertEqual(storage.resolve_database(), database)
        ask.assert_not_called()
        self.assertEqual(sorted(p.name for p in self.folder.iterdir()),
                         ["app.log", "kidsroom.sqlite3", "storage.json"])
        self.assertEqual(sorted(p.name for p in self.session.iterdir()),
                         ["data-folder.txt"])
        restarted = Store(database)
        try:
            self.assertTrue(restarted.authenticate("parent123"))
        finally:
            restarted.close()


if __name__ == "__main__":
    unittest.main()
