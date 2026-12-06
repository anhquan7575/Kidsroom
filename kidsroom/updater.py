from __future__ import annotations

import json
import logging
import os
import re
import ssl
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

from kidsroom import __version__ as APP_VERSION


LOG = logging.getLogger(__name__)
DEFAULT_UPDATE_REPO = "anhquan7575/Kidsroom"
USER_AGENT = f"Kidsroom-Updater/{APP_VERSION}"


def parse_version(version: str) -> tuple[int, ...]:
    """Parse semantic version strings like 'v0.2.1', '0.2.0', '1.0.0-rc1' into comparable int tuples."""
    cleaned = (version or "").strip()
    if cleaned.lower().startswith("v"):
        cleaned = cleaned[1:]
    # Take numeric components before any '-' or '+' suffix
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


def select_release_asset(assets: list[dict], platform_name: str = "windows") -> dict | None:
    """Choose the best downloadable asset from a GitHub Release assets list."""
    if not isinstance(assets, list):
        return None
    platform_name = platform_name.lower()
    if platform_name == "android":
        for asset in assets:
            name = str(asset.get("name", "")).lower()
            if name.endswith(".apk") and asset.get("browser_download_url"):
                return asset
        return None

    # Windows: prefer Kidsroom*Windows*.zip, then any .zip, then .exe
    for asset in assets:
        name = str(asset.get("name", "")).lower()
        if "windows" in name and name.endswith(".zip") and asset.get("browser_download_url"):
            return asset
    for asset in assets:
        name = str(asset.get("name", "")).lower()
        if name.endswith(".zip") and asset.get("browser_download_url"):
            return asset
    for asset in assets:
        name = str(asset.get("name", "")).lower()
        if name.endswith(".exe") and asset.get("browser_download_url"):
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
    platform_name: str = "windows",
    timeout: int = 15,
) -> dict:
    """Query GitHub Releases API for the latest published version."""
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
    context = ssl.create_default_context()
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
    asset = select_release_asset(release.get("assets") or [], platform_name)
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
            f"Đã có phiên bản mới v{latest_version}!"
            if has_update
            else f"Bạn đang sử dụng phiên bản mới nhất (v{current_version})."
        ),
    }


def download_update_asset(
    download_url: str,
    dest_path: Path,
    *,
    progress_callback=None,
    timeout: int = 120,
) -> Path:
    """Download a release asset cleanly to dest_path using a .part temp file."""
    if not download_url or not download_url.startswith(("https://", "http://")):
        raise ValueError("Liên kết tải bản cập nhật không hợp lệ.")
    dest_path = Path(dest_path)
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    part_path = dest_path.with_suffix(dest_path.suffix + ".part")

    request = urllib.request.Request(
        download_url,
        headers={"User-Agent": USER_AGENT},
        method="GET",
    )
    context = ssl.create_default_context()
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


def safe_extract_zip(zip_path: Path, extract_dir: Path) -> Path:
    """Extract a ZIP archive while guarding against path traversal (Zip Slip)."""
    extract_dir = Path(extract_dir).resolve()
    extract_dir.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path, "r") as archive:
        for member in archive.infolist():
            target = (extract_dir / member.filename).resolve()
            try:
                target.relative_to(extract_dir)
            except ValueError:
                raise ValueError(f"Tệp nén cập nhật chứa đường dẫn không an toàn: {member.filename}") from None
        archive.extractall(extract_dir)

    # Locate folder containing Kidsroom.exe if wrapped in a single subfolder (e.g., Kidsroom/)
    if (extract_dir / "Kidsroom.exe").is_file():
        return extract_dir
    for child in extract_dir.iterdir():
        if child.is_dir() and (child / "Kidsroom.exe").is_file():
            return child
    return extract_dir


def current_install_dir() -> Path | None:
    """Return the Kidsroom installation directory when running as a frozen .exe, else None."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return None


def _directory_writable(directory: Path) -> bool:
    probe = directory / f".kidsroom_update_probe_{os.getpid()}"
    try:
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return True
    except OSError:
        return False


def launch_windows_updater(
    zip_path: Path,
    work_dir: Path,
    *,
    install_dir: Path | None = None,
    pid: int | None = None,
) -> Path:
    """
    Extract downloaded Windows update ZIP and spawn a detached PowerShell updater script
    that waits for Kidsroom.exe to exit, copies new files into install_dir (preserving data/),
    and restarts Kidsroom.exe.
    """
    install_dir = install_dir or current_install_dir()
    if install_dir is None:
        raise ValueError(
            "Chương trình đang chạy trực tiếp từ mã nguồn Python (chưa đóng gói .exe). "
            "Tệp cập nhật đã được tải về; hãy giải nén hoặc chạy git pull để cập nhật."
        )
    work_dir = Path(work_dir)
    staging_root = work_dir / f"staged_{os.getpid()}"
    payload_dir = safe_extract_zip(zip_path, staging_root)
    if not (payload_dir / "Kidsroom.exe").is_file():
        raise ValueError("Gói cập nhật không chứa Kidsroom.exe hợp lệ.")

    pid = os.getpid() if pid is None else pid
    script_path = work_dir / "apply_update.ps1"
    restart_exe = install_dir / "Kidsroom.exe"

    # PowerShell helper waits for old process, copies new files (skipping data/), and relaunches
    script_content = (
        "$ErrorActionPreference = 'Stop'\n"
        f"$oldPid = {int(pid)}\n"
        f"$source = '{str(payload_dir).replace(chr(39), chr(39)*2)}'\n"
        f"$target = '{str(install_dir).replace(chr(39), chr(39)*2)}'\n"
        f"$exe = '{str(restart_exe).replace(chr(39), chr(39)*2)}'\n"
        "$deadline = (Get-Date).AddSeconds(20)\n"
        "while ((Get-Date) -lt $deadline) {\n"
        "    if (-not (Get-Process -Id $oldPid -ErrorAction SilentlyContinue)) { break }\n"
        "    Start-Sleep -Milliseconds 300\n"
        "}\n"
        "Start-Sleep -Milliseconds 500\n"
        "Get-ChildItem -LiteralPath $source -Force | ForEach-Object {\n"
        "    if ($_.Name -ieq 'data') { return }\n"
        "    $dest = Join-Path $target $_.Name\n"
        "    Copy-Item -LiteralPath $_.FullName -Destination $dest -Recurse -Force\n"
        "}\n"
        "if (Test-Path -LiteralPath $exe) {\n"
        "    Start-Process -FilePath $exe -WorkingDirectory $target\n"
        "}\n"
    )
    script_path.write_text(script_content, encoding="utf-8")

    ps_args = f'-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "{script_path}"'
    if _directory_writable(install_dir):
        subprocess.Popen(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-WindowStyle", "Hidden", "-File", str(script_path)],
            creationflags=getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    else:
        import win32api
        import win32con

        result = win32api.ShellExecute(
            0, "runas", "powershell.exe", ps_args, str(work_dir), win32con.SW_HIDE
        )
        if result <= 32:
            raise OSError(
                f"Không thể xin quyền quản trị để ghi đè thư mục cài đặt {install_dir} (mã lỗi {result})."
            )
    return script_path
