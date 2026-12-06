from __future__ import annotations

import hashlib
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from kidsroom_android.platform_android import create_ssl_context


SYNC_SCHEMA_VERSION = 1
DEFAULT_SYNC_FILENAME = "kidsroom-sync.json"
USER_AGENT = "Kidsroom-DriveSync/1.0"

GOOGLE_APPS_SCRIPT_TEMPLATE = """// Dán đoạn mã này vào https://script.google.com (Dự án mới)
// Sau đó bấm: Triển khai (Deploy) -> Tùy chọn triển khai mới -> Ứng dụng web (Web app)
// - Thực thi dưới tư cách: Tôi (Me)
// - Ai có quyền truy cập: Bất kỳ ai (Anyone)
// Sao chép URL ứng dụng web (https://script.google.com/macros/s/.../exec) dán vào Kidsroom!

const SECRET_TOKEN = ""; // Tùy chọn: đặt mật khẩu ngắn (trùng với ô Mã bảo mật trong Kidsroom)
const FILE_NAME = "kidsroom-sync.json";

function findOrCreateFile_(content) {
  const files = DriveApp.getFilesByName(FILE_NAME);
  let file;
  if (files.hasNext()) {
    file = files.next();
    file.setContent(content);
  } else {
    file = DriveApp.createFile(FILE_NAME, content, MimeType.PLAIN_TEXT);
    file.setSharing(DriveApp.Access.ANYONE_WITH_LINK, DriveApp.Permission.VIEW);
  }
  return file;
}

function doPost(e) {
  try {
    const payload = JSON.parse(e.postData.contents);
    if (SECRET_TOKEN && payload.token !== SECRET_TOKEN) {
      return ContentService.createTextOutput(JSON.stringify({ ok: false, error: "Sai mã bảo mật" }))
        .setMimeType(ContentService.MimeType.JSON);
    }
    const bundleJson = JSON.stringify(payload.bundle, null, 2);
    const file = findOrCreateFile_(bundleJson);
    const id = file.getId();
    return ContentService.createTextOutput(JSON.stringify({
      ok: true,
      file_id: id,
      view_url: "https://drive.google.com/file/d/" + id + "/view?usp=sharing",
      download_url: "https://drive.google.com/uc?export=download&id=" + id
    })).setMimeType(ContentService.MimeType.JSON);
  } catch (err) {
    return ContentService.createTextOutput(JSON.stringify({ ok: false, error: String(err) }))
      .setMimeType(ContentService.MimeType.JSON);
  }
}

function doGet() {
  const files = DriveApp.getFilesByName(FILE_NAME);
  if (!files.hasNext()) {
    return ContentService.createTextOutput(JSON.stringify({ ok: false, error: "Chưa có dữ liệu đồng bộ" }))
      .setMimeType(ContentService.MimeType.JSON);
  }
  const content = files.next().getBlob().getDataAsString("UTF-8");
  return ContentService.createTextOutput(content).setMimeType(ContentService.MimeType.JSON);
}
"""


def compute_bundle_hash(settings: dict, exercises: list[dict], ai_lessons: list[dict]) -> str:
    canonical = json.dumps(
        {
            "settings": settings,
            "exercises": exercises,
            "ai_lessons": ai_lessons,
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def extract_google_drive_file_id(url: str) -> str | None:
    """Extract Google Drive file ID from common share/open/uc URLs."""
    text = (url or "").strip()
    if not text:
        return None
    patterns = [
        r"drive\.google\.com/file/d/([A-Za-z0-9_-]{10,})",
        r"drive\.google\.com/open\?(?:[^#]*&)?id=([A-Za-z0-9_-]{10,})",
        r"(?:drive|docs)\.google\.com/uc\?(?:[^#]*&)?id=([A-Za-z0-9_-]{10,})",
        r"drive\.usercontent\.google\.com/download\?(?:[^#]*&)?id=([A-Za-z0-9_-]{10,})",
    ]
    for pattern in patterns:
        match = re.search(pattern, text)
        if match:
            return match.group(1)
    return None


def is_http_url(text: str) -> bool:
    stripped = (text or "").strip().lower()
    return stripped.startswith("https://") or stripped.startswith("http://")


def normalize_download_url(source: str) -> str:
    """Convert a Google Drive share URL into a direct download URL; leave other URLs or local paths as-is."""
    source = (source or "").strip()
    if not source:
        raise ValueError("Chưa nhập đường dẫn Google Drive chứa dữ liệu đồng bộ.")
    file_id = extract_google_drive_file_id(source)
    if file_id:
        return f"https://drive.google.com/uc?export=download&id={file_id}"
    return source


def validate_sync_bundle(data: object) -> dict:
    if not isinstance(data, dict):
        raise ValueError("Dữ liệu đồng bộ không hợp lệ (không phải đối tượng JSON).")
    if data.get("app") != "kidsroom" or data.get("schema_version") != SYNC_SCHEMA_VERSION:
        raise ValueError("Tệp không phải là tệp dữ liệu đồng bộ hợp lệ của Kidsroom.")
    if not isinstance(data.get("settings"), dict):
        raise ValueError("Dữ liệu đồng bộ thiếu mục cấu hình (settings).")
    if not isinstance(data.get("exercises"), list):
        raise ValueError("Dữ liệu đồng bộ thiếu danh sách đề bài (exercises).")
    if not isinstance(data.get("ai_lessons"), list):
        raise ValueError("Dữ liệu đồng bộ thiếu danh sách bài học AI (ai_lessons).")
    return data


def _http_get_text(url: str, timeout: int = 25) -> str:
    request = urllib.request.Request(
        url,
        headers={"User-Agent": USER_AGENT, "Accept": "application/json, text/plain, */*"},
        method="GET",
    )
    context = create_ssl_context()
    try:
        with urllib.request.urlopen(request, timeout=timeout, context=context) as response:
            return response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as error:
        if error.code in (401, 403):
            raise ValueError(
                "Không có quyền truy cập đường dẫn Google Drive (HTTP 403). "
                "Hãy bật quyền chia sẻ 'Bất kỳ ai có đường liên kết' (Người xem)."
            ) from None
        if error.code == 404:
            raise ValueError("Không tìm thấy tệp dữ liệu đồng bộ trên đường dẫn đã nhập (HTTP 404).") from None
        raise ValueError(f"Lỗi tải dữ liệu đồng bộ (HTTP {error.code}).") from None
    except urllib.error.URLError as error:
        raise ValueError(f"Không thể kết nối mạng để đồng bộ dữ liệu: {error.reason}") from None
    except TimeoutError:
        raise ValueError("Quá thời gian chờ khi tải dữ liệu đồng bộ (Timeout).") from None


def download_sync_bundle(source: str, *, timeout: int = 25) -> dict:
    """Download and parse a Kidsroom sync bundle from Google Drive URL, Apps Script URL, or local Drive path."""
    normalized = normalize_download_url(source)
    if not is_http_url(normalized):
        path = Path(normalized)
        if path.is_dir():
            path = path / DEFAULT_SYNC_FILENAME
        if not path.is_file():
            raise ValueError(f"Không tìm thấy tệp dữ liệu đồng bộ tại: {path}")
        try:
            raw_text = path.read_text(encoding="utf-8")
        except OSError as error:
            raise ValueError(f"Không đọc được tệp đồng bộ: {error}") from None
    else:
        raw_text = _http_get_text(normalized, timeout=timeout)
        # Handle Google Drive virus-scan confirmation HTML if returned for larger files
        if raw_text.lstrip().startswith("<") and "confirm=" in raw_text:
            confirm_match = re.search(r"confirm=([0-9A-Za-z_-]+)", raw_text)
            file_id = extract_google_drive_file_id(source) or extract_google_drive_file_id(normalized)
            if confirm_match and file_id:
                confirm_url = (
                    f"https://drive.usercontent.google.com/download?id={file_id}"
                    f"&export=download&confirm={confirm_match.group(1)}"
                )
                raw_text = _http_get_text(confirm_url, timeout=timeout)

    try:
        parsed = json.loads(raw_text)
    except json.JSONDecodeError:
        if raw_text.lstrip().startswith("<"):
            raise ValueError(
                "Đường dẫn Google Drive trả về trang web thay vì tệp JSON. "
                "Hãy kiểm tra lại quyền chia sẻ tệp là 'Bất kỳ ai có đường liên kết' (Người xem)."
            ) from None
        raise ValueError("Nội dung tệp đồng bộ không đúng định dạng JSON.") from None

    if isinstance(parsed, dict) and parsed.get("ok") is False and parsed.get("error"):
        raise ValueError(f"Máy chủ Google Drive báo lỗi: {parsed['error']}")
    return validate_sync_bundle(parsed)


def upload_sync_bundle_to_drive(
    bundle: dict,
    target: str,
    *,
    secret: str = "",
    timeout: int = 30,
) -> dict:
    """
    Upload a Kidsroom sync bundle directly from the app:
    - If `target` is an HTTPS URL (Google Apps Script Web App URL), POSTs the bundle to Google Drive
      and returns the shareable Google Drive link (`view_url` / `download_url`).
    - If `target` is a local Google Drive Desktop folder or file path, writes `kidsroom-sync.json`
      directly into that synced folder.
    """
    validate_sync_bundle(bundle)
    target = (target or "").strip()
    if not target:
        raise ValueError(
            "Hãy nhập URL Google Apps Script hoặc chọn thư mục Google Drive trên máy trước khi tải lên."
        )

    if not is_http_url(target):
        dest = Path(target)
        if dest.suffix.lower() != ".json":
            dest.mkdir(parents=True, exist_ok=True)
            dest = dest / DEFAULT_SYNC_FILENAME
        else:
            dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(dest.suffix + ".tmp")
        tmp.write_text(json.dumps(bundle, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(dest)
        return {
            "mode": "local_drive",
            "path": str(dest),
            "share_url": str(dest),
            "message": f"Đã xuất dữ liệu đồng bộ vào thư mục Google Drive:\n{dest}",
        }

    payload = json.dumps(
        {
            "token": (secret or "").strip(),
            "filename": DEFAULT_SYNC_FILENAME,
            "bundle": bundle,
        },
        ensure_ascii=False,
    ).encode("utf-8")
    request = urllib.request.Request(
        target,
        data=payload,
        headers={"Content-Type": "application/json; charset=utf-8", "User-Agent": USER_AGENT},
        method="POST",
    )
    context = create_ssl_context()
    try:
        with urllib.request.urlopen(request, timeout=timeout, context=context) as response:
            resp_text = response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as error:
        raise ValueError(f"Tải lên Google Drive thất bại (HTTP {error.code}). Hãy kiểm tra lại URL Web App.") from None
    except urllib.error.URLError as error:
        raise ValueError(f"Không thể kết nối mạng để tải lên Google Drive: {error.reason}") from None
    except TimeoutError:
        raise ValueError("Quá thời gian chờ khi tải dữ liệu lên Google Drive (Timeout).") from None

    try:
        result = json.loads(resp_text)
    except json.JSONDecodeError:
        raise ValueError(
            "Google Apps Script không trả về JSON hợp lệ. Hãy kiểm tra lại quyền truy cập Web App là 'Bất kỳ ai (Anyone)'."
        ) from None

    if not isinstance(result, dict) or not result.get("ok"):
        raise ValueError(f"Google Drive từ chối tải lên: {result.get('error', 'Lỗi không xác định')}")

    share_url = str(result.get("view_url") or result.get("download_url") or target)
    return {
        "mode": "apps_script",
        "file_id": str(result.get("file_id", "")),
        "view_url": str(result.get("view_url", "")),
        "download_url": str(result.get("download_url", "")),
        "share_url": share_url,
        "message": (
            "Đã tải toàn bộ dữ liệu lên Google Drive thành công!\n"
            f"Đường dẫn dán vào máy của con:\n{share_url}"
        ),
    }
