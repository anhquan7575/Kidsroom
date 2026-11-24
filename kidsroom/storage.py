"""Where the family's Kidsroom data is stored.

Everything that belongs to the data set - the database, the storage manifest and
the application log - lives in the folder the parent picks on the first run, so
backing up or moving the family's data means copying one folder.

One small file cannot live inside that folder: ``%LOCALAPPDATA%\\Kidsroom\\
data-folder.txt`` records which folder it is. The single-instance lock stays
there too, because it belongs to the Windows session rather than to the data.

Qt is used only for the folder prompts.
"""

from __future__ import annotations

import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import sqlite3

from PySide6.QtWidgets import QFileDialog, QMessageBox


LOG = logging.getLogger(__name__)

FOLDER_NAME = "Kidsroom"
DEFAULT_FILE_NAME = "data.sqlite3"
ANCHOR_NAME = "data-folder.txt"
MANIFEST_NAME = "storage.json"
LOG_FILE_NAME = "app.log"
MANIFEST_VERSION = 1
FILE_FILTER = "Dữ liệu Kidsroom (*.sqlite3);;Tất cả tệp (*)"

LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"
LOG_MAX_BYTES = 1_000_000
LOG_BACKUPS = 3
_LOG_HANDLER_FLAG = "kidsroom_log_handler"


def session_dir() -> Path:
    """Folder for the anchor file and the session lock."""
    return Path(os.environ["LOCALAPPDATA"]) / FOLDER_NAME


def anchor_path() -> Path:
    """One-line file that remembers which folder holds the family's data."""
    return session_dir() / ANCHOR_NAME


def legacy_pointer_path() -> Path:
    """Pointer written by earlier versions that recorded the database file."""
    return session_dir() / MANIFEST_NAME


def manifest_path(folder: Path) -> Path:
    """Manifest inside a data folder, describing what the folder contains."""
    return Path(folder) / MANIFEST_NAME


def log_path(folder: Path) -> Path:
    """Application log inside a data folder."""
    return Path(folder) / LOG_FILE_NAME


def read_folder() -> Path | None:
    """Return the recorded data folder, or None when nothing usable is recorded."""
    path = anchor_path()
    try:
        recorded = path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return None
    except OSError:
        LOG.warning("Ignoring an unreadable data folder anchor: %s", path)
        return None
    if not recorded:
        return None
    folder = Path(recorded)
    if not folder.is_absolute():
        LOG.warning("Ignoring a relative data folder anchor: %s", path)
        return None
    return folder


def remember_folder(folder: Path) -> None:
    """Record the data folder for the next start, replacing the anchor atomically."""
    session_dir().mkdir(parents=True, exist_ok=True)
    temporary = anchor_path().with_name("data-folder.tmp")
    temporary.write_text(f"{Path(folder)}\n", encoding="utf-8")
    os.replace(temporary, anchor_path())


def read_manifest(folder: Path) -> dict | None:
    """Return the manifest of a data folder, or None when it is missing or broken."""
    try:
        recorded = json.loads(manifest_path(folder).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        LOG.warning("Ignoring an unreadable manifest: %s", manifest_path(folder))
        return None
    if not isinstance(recorded, dict):
        return None
    return recorded


def write_manifest(folder: Path, database_name: str) -> None:
    """Describe the data folder, so a renamed database is still found next time."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    payload = {
        "app": "Kidsroom",
        "version": MANIFEST_VERSION,
        "database": database_name,
    }
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    temporary = manifest_path(folder).with_name("storage.tmp")
    temporary.write_text(text, encoding="utf-8")
    os.replace(temporary, manifest_path(folder))


def database_in(folder: Path) -> Path:
    """Return the database file described by a folder's manifest."""
    folder = Path(folder)
    manifest = read_manifest(folder) or {}
    name = manifest.get("database")
    if (
        not isinstance(name, str)
        or not name
        or Path(name).name != name
        or name in {".", ".."}
    ):
        name = DEFAULT_FILE_NAME
    return folder / name


def remember_database(database: Path) -> None:
    """Record where the database lives, so the next start opens the same file."""
    database = Path(database)
    write_manifest(database.parent, database.name)
    remember_folder(database.parent)
    stale = legacy_pointer_path()
    if stale != manifest_path(database.parent):
        try:
            stale.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            LOG.warning("Could not remove the old pointer %s", stale)


def is_kidsroom_database(database: Path) -> bool:
    """True when the file already holds a Kidsroom database."""
    try:
        connection = sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)
    except (sqlite3.Error, ValueError):
        return False
    try:
        row = connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'settings'"
        ).fetchone()
    except sqlite3.Error:
        return False
    finally:
        connection.close()
    return row is not None


def usable(database: Path) -> bool:
    """True when writing there keeps the family's data: new, empty, or already Kidsroom."""
    try:
        if not database.exists() or database.stat().st_size == 0:
            return True
    except OSError:
        return False
    return is_kidsroom_database(database)


def explain(parent=None) -> None:
    """Describe what a data folder holds before asking for one."""
    QMessageBox.information(
        parent, "Chọn nơi lưu dữ liệu Kidsroom",
        "Đây là lần chạy đầu tiên. Hãy chọn nơi lưu tệp dữ liệu của Kidsroom.\n\n"
        "Thư mục cha mẹ chọn sẽ chứa:\n"
        f"• Tệp dữ liệu ({DEFAULT_FILE_NAME}): mật khẩu của cha mẹ, đề bài, "
        "bài đã nộp và lịch sử thưởng.\n"
        f"• {MANIFEST_NAME}: ghi lại tệp dữ liệu đang dùng trong thư mục.\n"
        f"• {LOG_FILE_NAME}: nhật ký để kiểm tra khi có lỗi.\n"
        "• Thư mục templates: ảnh mẫu cha mẹ đã chọn.\n\n"
        "• Nên chọn ổ đĩa cố định trên máy, không dùng USB rời hay thư mục mạng.\n"
        "• Thư mục phải cho phép tài khoản trẻ ghi được, vì chương trình chạy "
        "dưới tài khoản trẻ.\n"
        f"• Bấm Hủy để dùng thư mục mặc định: {session_dir()}\n\n"
        "Đóng chương trình trước khi sao lưu hoặc di chuyển thư mục này.",
    )


def choose_database(parent=None) -> Path | None:
    """Open the save dialog until the parent picks a usable file; None on cancel."""
    while True:
        path, _ = QFileDialog.getSaveFileName(
            parent, "Chọn nơi lưu dữ liệu Kidsroom", str(session_dir() / DEFAULT_FILE_NAME),
            FILE_FILTER, options=QFileDialog.Option.DontConfirmOverwrite,
        )
        if not path:
            return None
        chosen = Path(path)
        if usable(chosen):
            return chosen
        QMessageBox.warning(
            parent, "Tệp đã có dữ liệu khác",
            f"Tệp này đã tồn tại và không phải dữ liệu Kidsroom:\n{chosen}\n\n"
            "Hãy chọn tên tệp khác để không ghi đè dữ liệu của chương trình khác.",
        )


def ask_database(parent=None) -> Path | None:
    """Ask the parent where to keep the data on the first run."""
    explain(parent)
    return choose_database(parent)


def recover_database(database: Path, error: Exception, parent=None) -> Path | None:
    """Explain a database that cannot be opened and offer another folder."""
    if QMessageBox.question(
        parent, "Không mở được dữ liệu",
        f"Không mở được tệp dữ liệu:\n{database}\n\n{error}\n\n"
        "Nếu ổ đĩa chỉ đang tạm mất kết nối, hãy cắm lại rồi mở lại Kidsroom.\n"
        "Chọn thư mục khác ngay bây giờ?",
    ) != QMessageBox.StandardButton.Yes:
        return None
    return choose_database(parent)


def resolve_database(parent=None) -> Path:
    """Return the database file for this start, asking only on the first run."""
    folder = read_folder()
    if folder is not None:
        return database_in(folder)
    legacy = _legacy_database()
    if legacy is not None:
        return legacy
    chosen = ask_database(parent)
    return session_dir() / DEFAULT_FILE_NAME if chosen is None else chosen


def _legacy_database() -> Path | None:
    """Database recorded by an older version, or the historical default path."""
    try:
        recorded = json.loads(legacy_pointer_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        recorded = None
    if isinstance(recorded, dict):
        database = recorded.get("database")
        if isinstance(database, str) and Path(database).is_absolute():
            return Path(database)
    default = session_dir() / DEFAULT_FILE_NAME
    return default if default.is_file() else None


def configure_logging(folder: Path) -> Path | None:
    """Write the application log into the data folder; None when no file is writable."""
    for target in (log_path(folder), log_path(session_dir())):
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            handler = RotatingFileHandler(
                target, maxBytes=LOG_MAX_BYTES, backupCount=LOG_BACKUPS, encoding="utf-8"
            )
        except OSError:
            continue
        _install_log_handler(handler)
        return target
    return None


def _install_log_handler(handler) -> None:
    """Replace the handler this module installed before, keeping one log file."""
    root = logging.getLogger()
    for existing in list(root.handlers):
        if getattr(existing, _LOG_HANDLER_FLAG, False):
            root.removeHandler(existing)
            existing.close()
    setattr(handler, _LOG_HANDLER_FLAG, True)
    handler.setFormatter(logging.Formatter(LOG_FORMAT))
    root.addHandler(handler)
    root.setLevel(logging.INFO)
