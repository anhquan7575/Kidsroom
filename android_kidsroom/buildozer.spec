[app]
title = Kidsroom
package.name = kidsroom
package.domain = org.kidsroom
source.dir = .
source.include_exts = py,png,jpg,kv,atlas,json,txt,md
version = 0.2.1

# Pure Python + Kivy + SQLite3 + PyJNIus for Android LockTask/Intents
# Pin python3==3.11.6 and hostpython3==3.11.6 so Cython 0.29.x / Kivy 2.3.0 C-API compiles cleanly
requirements = python3==3.11.6,hostpython3==3.11.6,kivy==2.3.0,sqlite3,pyjnius,openssl,certifi

orientation = portrait
fullscreen = 1

android.permissions = INTERNET,WAKE_LOCK,REORDER_TASKS,FOREGROUND_SERVICE,REQUEST_INSTALL_PACKAGES
android.api = 34
android.minapi = 24
android.ndk = 25b
android.archs = arm64-v8a
android.accept_sdk_license = True
android.allow_backup = True

[buildozer]
log_level = 2
warn_on_root = 1
