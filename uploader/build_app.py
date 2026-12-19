"""Build dist/MonoBotUploader.exe and its .sha256 (CI runs this; needs
requirements-app.txt). Run from this folder."""

import hashlib
import subprocess
import sys

import app

app.icon_image(256).save("icon.ico", sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
subprocess.run(
    [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--onefile",
        "--windowed",
        "--name",
        "MonoBotUploader",
        "--icon",
        "icon.ico",
        # pystray picks its backend at runtime, out of PyInstaller's sight.
        "--hidden-import",
        "pystray._win32",
        "app.py",
    ],
    check=True,
)
with open("dist/MonoBotUploader.exe", "rb") as f:
    digest = hashlib.sha256(f.read()).hexdigest()
with open("dist/MonoBotUploader.exe.sha256", "w") as f:
    f.write(f"{digest}  MonoBotUploader.exe\n")
print(digest)
