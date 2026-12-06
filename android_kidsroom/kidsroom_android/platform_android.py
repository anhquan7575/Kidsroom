from __future__ import annotations

import os
import ssl
import sys
from pathlib import Path


def configure_ssl_certificates() -> str | None:
    """Point OpenSSL on Android to certifi's CA bundle instead of missing Linux /etc/ssl paths."""
    try:
        import certifi

        cafile = certifi.where()
        if cafile and Path(cafile).is_file():
            os.environ["SSL_CERT_FILE"] = cafile
            os.environ["REQUESTS_CA_BUNDLE"] = cafile
            return cafile
    except Exception:
        pass
    return None


def create_ssl_context() -> ssl.SSLContext:
    """Return a verified SSLContext backed by certifi's CA bundle or Android's system CA store."""
    cafile = configure_ssl_certificates()
    if cafile:
        return ssl.create_default_context(cafile=cafile)
    android_cacerts = Path("/system/etc/security/cacerts")
    if android_cacerts.is_dir():
        return ssl.create_default_context(capath=str(android_cacerts))
    return ssl.create_default_context()


def is_android() -> bool:
    return (
        "ANDROID_ARGUMENT" in os.environ
        or "ANDROID_PRIVATE" in os.environ
        or sys.platform == "android"
    )


def app_data_dir() -> Path:
    """Return persistent directory for SQLite database on Android or desktop test environment."""
    try:
        from kivy.app import App

        app = App.get_running_app()
        if app and getattr(app, "user_data_dir", None):
            path = Path(app.user_data_dir)
            path.mkdir(parents=True, exist_ok=True)
            return path
    except Exception:
        pass
    if "ANDROID_PRIVATE" in os.environ:
        path = Path(os.environ["ANDROID_PRIVATE"]) / "kidsroom_data"
    else:
        path = Path.home() / ".kidsroom_android"
    path.mkdir(parents=True, exist_ok=True)
    return path


def database_path() -> Path:
    return app_data_dir() / "kidsroom_android.sqlite3"


def start_android_kiosk_lock() -> bool:
    """
    Pin screen on Android using Activity.startLockTask() (Screen Pinning / Kiosk Mode)
    and keep screen awake when learning screen is active.
    """
    if not is_android():
        return False
    try:
        from jnius import autoclass

        PythonActivity = autoclass("org.kivy.android.PythonActivity")
        activity = PythonActivity.mActivity
        if activity is not None:
            activity.startLockTask()
            return True
    except Exception:
        pass
    return False


def stop_android_kiosk_lock() -> bool:
    """Unpin screen on Android using Activity.stopLockTask() when reward time is active or parent unlocks."""
    if not is_android():
        return False
    try:
        from jnius import autoclass

        PythonActivity = autoclass("org.kivy.android.PythonActivity")
        activity = PythonActivity.mActivity
        if activity is not None:
            activity.stopLockTask()
            return True
    except Exception:
        pass
    return False


def open_android_home_screen() -> bool:
    """Minimize Kidsroom to Android Home screen so the child can use other apps during reward time."""
    if not is_android():
        return False
    try:
        from jnius import autoclass

        Intent = autoclass("android.content.Intent")
        PythonActivity = autoclass("org.kivy.android.PythonActivity")
        activity = PythonActivity.mActivity
        if activity is not None:
            intent = Intent(Intent.ACTION_MAIN)
            intent.addCategory(Intent.CATEGORY_HOME)
            intent.setFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            activity.startActivity(intent)
            return True
    except Exception:
        pass
    return False


def bring_app_to_front() -> bool:
    """Bring Kidsroom activity back to the foreground when reward time expires."""
    if not is_android():
        return False
    try:
        from jnius import autoclass

        Intent = autoclass("android.content.Intent")
        PythonActivity = autoclass("org.kivy.android.PythonActivity")
        activity = PythonActivity.mActivity
        if activity is not None:
            context = activity.getApplicationContext()
            pm = context.getPackageManager()
            intent = pm.getLaunchIntentForPackage(context.getPackageName())
            if intent is not None:
                intent.addFlags(
                    Intent.FLAG_ACTIVITY_NEW_TASK
                    | Intent.FLAG_ACTIVITY_REORDER_TO_FRONT
                    | Intent.FLAG_ACTIVITY_SINGLE_TOP
                )
                context.startActivity(intent)
                return True
    except Exception:
        pass
    return False


def open_url_in_browser(url: str) -> bool:
    """Open an update APK download link or GitHub Release page using Android browser/downloader."""
    if not url:
        return False
    if is_android():
        try:
            from jnius import autoclass

            Intent = autoclass("android.content.Intent")
            Uri = autoclass("android.net.Uri")
            PythonActivity = autoclass("org.kivy.android.PythonActivity")
            activity = PythonActivity.mActivity
            if activity is not None:
                stop_android_kiosk_lock()
                intent = Intent(Intent.ACTION_VIEW, Uri.parse(url))
                intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                activity.startActivity(intent)
                return True
        except Exception:
            return False
    try:
        import webbrowser

        return bool(webbrowser.open(url))
    except Exception:
        return False
