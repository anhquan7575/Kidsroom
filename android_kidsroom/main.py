"""Buildozer / Kivy entry point for Kidsroom Android."""

from kidsroom_android import platform_android
from kidsroom_android.mobile_app import run_kivy_app


if __name__ == "__main__":
    platform_android.configure_ssl_certificates()
    run_kivy_app()
