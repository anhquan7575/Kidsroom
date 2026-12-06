from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from pathlib import Path

from kidsroom_android import __version__ as APP_VERSION
from kidsroom_android.platform_android import create_ssl_context


DEFAULT_UPDATE_REPO = "anhquan7575/Kidsroom"
USER_AGENT = f"Kidsroom-Android-Updater/{APP_VERSION}"


def parse_version(version: str) -> tuple[int, ...]:
    cleaned = (version or "").strip()
    if cleaned.lower().startswith("v"):
        cleaned = cleaned[1:]
    core = re.split(r"[-+]", cleaned, maxsplit=1)[0]
    parts = [int(part) for part in re.findall(r"\d+", core)]
    return tuple(parts) if parts else (0,)


def is_newer_version(latest: str, current: str = APP_VERSION) -> bool:
    latest_parts = list(parse_version(latest))
    current_parts = list(parse_version(current))
    width = max(len(latest_parts), len(current_parts))
    latest_parts.extend([0] * (width - len(latest_parts)))
    current_parts.extend([0] * (width - len(current_parts)))
    return tuple(latest_parts) > tuple(current_parts)


def select_android_asset(assets: list[dict]) -> dict | None:
    if not isinstance(assets, list):
        return None
    for asset in assets:
        name = str(asset.get("name", "")).lower()
        if name.endswith(".apk") and asset.get("browser_download_url"):
            return asset
    return None


def _validate_repo(repo: str) -> str:
    repo = (repo or DEFAULT_UPDATE_REPO).strip().strip("/")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
        raise ValueError("Tên kho GitHub không hợp lệ (ví dụ: anhquan7575/Kidsroom).")
    return repo


def check_for_update(
    current_version: str = APP_VERSION,
    repo: str = DEFAULT_UPDATE_REPO,
    *,
    timeout: int = 15,
) -> dict:
    """Query GitHub Releases API for the latest Android APK release."""
    repo = _validate_repo(repo)
    url = f"https://api.github.com/repos/{repo}/releases/latest"
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": USER_AGENT,
        },
        method="GET",
    )
    context = create_ssl_context()
    try:
        with urllib.request.urlopen(request, timeout=timeout, context=context) as response:
            release = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return {
                "has_update": False,
                "current_version": current_version,
                "latest_version": current_version,
                "tag_name": f"v{current_version}",
                "release_name": "",
                "release_notes": "",
                "release_url": f"https://github.com/{repo}/releases",
                "asset_name": "",
                "download_url": "",
                "asset_size": 0,
                "message": "Chưa có bản phát hành (Release) chính thức nào trên GitHub.",
            }
        if error.code == 403:
            raise ValueError(
                "Đã vượt giới hạn truy cập GitHub API (HTTP 403). Vui lòng thử lại sau vài phút."
            ) from None
        raise ValueError(f"Không kiểm tra được phiên bản mới (HTTP {error.code}).") from None
    except urllib.error.URLError as error:
        raise ValueError(f"Không thể kết nối mạng để kiểm tra cập nhật: {error.reason}") from None
    except TimeoutError:
        raise ValueError("Kiểm tra cập nhật bị quá thời gian chờ (Timeout).") from None

    tag_name = str(release.get("tag_name") or "").strip()
    latest_version = tag_name.lstrip("vV") or current_version
    asset = select_android_asset(release.get("assets") or [])
    has_update = is_newer_version(latest_version, current_version)
    return {
        "has_update": has_update,
        "current_version": current_version,
        "latest_version": latest_version,
        "tag_name": tag_name,
        "release_name": str(release.get("name") or tag_name).strip(),
        "release_notes": str(release.get("body") or "").strip(),
        "release_url": str(release.get("html_url") or f"https://github.com/{repo}/releases"),
        "asset_name": str(asset.get("name", "")) if asset else "",
        "download_url": str(asset.get("browser_download_url", "")) if asset else "",
        "asset_size": int(asset.get("size", 0)) if asset else 0,
        "message": (
            f"Đã có phiên bản Android mới v{latest_version}!"
            if has_update
            else f"Bạn đang sử dụng phiên bản mới nhất (v{current_version})."
        ),
    }


def download_apk(
    download_url: str,
    dest_path: Path,
    *,
    progress_callback=None,
    timeout: int = 120,
) -> Path:
    if not download_url or not download_url.startswith(("https://", "http://")):
        raise ValueError("Liên kết tải tệp APK không hợp lệ.")
    dest_path = Path(dest_path)
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    part_path = dest_path.with_suffix(dest_path.suffix + ".part")

    request = urllib.request.Request(
        download_url,
        headers={"User-Agent": USER_AGENT},
        method="GET",
    )
    context = create_ssl_context()
    try:
        with urllib.request.urlopen(request, timeout=timeout, context=context) as response:
            total = int(response.headers.get("Content-Length") or 0)
            downloaded = 0
            with part_path.open("wb") as handle:
                while True:
                    chunk = response.read(65536)
                    if not chunk:
                        break
                    handle.write(chunk)
                    downloaded += len(chunk)
                    if progress_callback:
                        progress_callback(downloaded, total)
        part_path.replace(dest_path)
    except Exception:
        if part_path.exists():
            try:
                part_path.unlink()
            except OSError:
                pass
        raise
    return dest_path
