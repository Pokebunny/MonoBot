"""MonoBot Uploader for Windows: monobot_uploader.py in a tray icon, built
into one exe by .github/workflows/uploader-release.yml.

The first run copies the exe to INSTALL_DIR and restarts from there, so
startup and updates don't depend on where it was downloaded; it then asks for
the setup code from /uploadtoken and starts with Windows. Settings and log
are the script's (~/.monobot_uploader.*), so switching from the script keeps
the upload history. --portable skips installing and autostart."""

import argparse
import ctypes
import logging
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.error

import monobot_uploader as core
import updater

logger = logging.getLogger("monobot_uploader")

APP_NAME = "MonoBot Uploader"
INSTALL_DIR = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "MonoBotUploader")
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
MUTEX_NAME = "Local\\MonoBotUploader"
UPDATE_CHECK_SECONDS = 6 * 3600
FROZEN = getattr(sys, "frozen", False)
ERROR_ALREADY_EXISTS = 183


# -- Windows bits ---------------------------------------------------------------

_instance_handle = None


def acquire_instance(wait: float = 0) -> bool:
    """Whether this is the only running copy. `wait` covers a handover, where
    the previous copy is still exiting."""
    global _instance_handle
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    deadline = time.time() + wait
    while True:
        handle = kernel32.CreateMutexW(None, False, MUTEX_NAME)
        if ctypes.get_last_error() != ERROR_ALREADY_EXISTS:
            _instance_handle = handle
            return True
        kernel32.CloseHandle(handle)
        if time.time() >= deadline:
            return False
        time.sleep(0.5)


def release_instance() -> None:
    global _instance_handle
    if _instance_handle:
        ctypes.WinDLL("kernel32").CloseHandle(_instance_handle)
        _instance_handle = None


def message_box(text: str) -> None:
    ctypes.windll.user32.MessageBoxW(None, text, APP_NAME, 0x40)


def autostart_enabled() -> bool:
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            value, _ = winreg.QueryValueEx(key, APP_NAME)
    except OSError:
        return False
    return os.path.normcase(value.strip('"')) == os.path.normcase(sys.executable)


def set_autostart(on: bool) -> None:
    import winreg

    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
        if on:
            winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, f'"{sys.executable}"')
        else:
            try:
                winreg.DeleteValue(key, APP_NAME)
            except FileNotFoundError:
                pass


def launch(exe: str, *args: str) -> None:
    """Start `exe` as its own app. Without the reset a onefile exe started from
    another would reuse the parent's unpacked files, deleted as it exits."""
    env = {**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"}
    flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    subprocess.Popen([exe, *args], env=env, creationflags=flags, close_fds=True)


def installed_path() -> str:
    return os.path.join(INSTALL_DIR, updater.EXE_NAME)


def is_installed_copy() -> bool:
    return os.path.normcase(os.path.abspath(sys.executable)) == os.path.normcase(installed_path())


def icon_image(size: int = 64):
    from PIL import Image, ImageDraw, ImageFont

    image = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((0, 0, size - 1, size - 1), radius=size // 5, fill=(88, 101, 242))
    font = ImageFont.load_default(size=int(size * 0.7))
    draw.text((size / 2, size / 2), "M", font=font, fill="white", anchor="mm")
    return image


# -- setup window ---------------------------------------------------------------


def ask_setup(first_run: bool) -> dict | None:
    """The setup code, checked with the bot: {server, token, user, backfill},
    or None if the window was closed."""
    import tkinter as tk
    from tkinter import ttk

    result = {}
    root = tk.Tk()
    root.title(APP_NAME)
    root.resizable(False, False)
    try:
        from PIL import ImageTk

        root.iconphoto(True, ImageTk.PhotoImage(icon_image(32), master=root))
    except ImportError:
        pass
    frame = ttk.Frame(root, padding=16)
    frame.grid()
    ttk.Label(
        frame,
        text="In Discord, run /uploadtoken and paste the setup code it sends you (it starts with MB1-).",
        wraplength=420,
    ).grid(sticky="w")
    entry = ttk.Entry(frame, width=64)
    entry.grid(pady=8, sticky="we")
    entry.focus()
    backfill = tk.BooleanVar(value=True)
    if first_run:
        ttk.Checkbutton(
            frame,
            text="Also upload all my existing monobattle replays (the bot skips games it already has)",
            variable=backfill,
        ).grid(sticky="w")
    status = ttk.Label(frame, text="", foreground="#b00020", wraplength=420)
    status.grid(sticky="w", pady=(6, 0))

    def say(text: str, error: bool = True):
        status.config(text=text, foreground="#b00020" if error else "")
        root.update()

    def start(*_):
        parsed = core.parse_setup(entry.get())
        if parsed is None:
            say("That isn't a setup code. Copy the whole MB1-… line from the bot's message.")
            return
        say("Checking with the bot…", error=False)
        try:
            user = core.check_token(*parsed)
        except core.BadToken:
            say("The bot doesn't know that code. Run /uploadtoken new in Discord for a fresh one.")
            return
        except (urllib.error.URLError, OSError, ValueError, KeyError) as e:
            say(f"Couldn't reach the bot ({e}). Check your connection and try again.")
            return
        result.update(server=parsed[0], token=parsed[1], user=user, backfill=backfill.get())
        root.destroy()

    ttk.Button(frame, text="Start uploading", command=start).grid(sticky="e", pady=(10, 0))
    root.bind("<Return>", start)
    root.mainloop()
    return result or None


# -- the tray app ---------------------------------------------------------------


class App:
    def __init__(self, config: dict, installed: bool):
        self.config = config
        self.installed = installed  # autostart and updates only apply to the installed exe
        self.status = "Starting…"
        self.paused = False  # the bot refused the token
        self.stop = threading.Event()
        self.check_now = threading.Event()
        self.pending_update: str | None = None
        self.setup_open = threading.Lock()
        self.icon = None

    def run(self) -> None:
        import pystray

        item = pystray.MenuItem
        menu = pystray.Menu(
            item(lambda _: self.status, None, enabled=False),
            pystray.Menu.SEPARATOR,
            item("Open log", lambda: os.startfile(core.LOG_PATH)),
            item("Upload all my existing replays", self.backfill),
            item("Change setup code…", self.resetup),
            item(
                "Start with Windows",
                self.toggle_autostart,
                checked=lambda _: autostart_enabled(),
                visible=self.installed,
            ),
            item("Check for updates", self.check_now.set, visible=self.installed),
            item(f"Quit (v{core.VERSION})", self.quit),
        )
        self.icon = pystray.Icon("MonoBotUploader", icon_image(), APP_NAME, menu)
        threading.Thread(target=self.work, daemon=True).start()
        self.icon.run()

    def set_status(self, text: str) -> None:
        self.status = text
        if self.icon is not None:
            self.icon.title = f"{APP_NAME}: {text}"[:127]
            self.icon.update_menu()

    def notify(self, text: str) -> None:
        try:
            self.icon.notify(text, APP_NAME)
        except Exception:
            logger.debug("Notification failed", exc_info=True)

    def uploaded(self, name: str, what: str) -> None:
        self.set_status(f"{what} ({time.strftime('%H:%M')})")
        if what.startswith("stored"):
            self.notify(f"Game {what}")

    def work(self) -> None:
        self.check_token()
        uploader = core.Uploader(self.config, core.CONFIG_PATH, on_result=self.uploaded)
        next_update_check = 0.0
        while not self.stop.is_set():
            if not self.paused:
                try:
                    if not uploader.folders():
                        self.set_status("No StarCraft II replay folders found")
                    elif self.status == "Starting…":
                        self.set_status("Watching for replays")
                    uploader.scan()
                except core.BadToken:
                    self.refused()
                except Exception:
                    logger.exception("Scan failed")
            if self.installed and (self.check_now.is_set() or time.time() >= next_update_check):
                manual = self.check_now.is_set()
                self.check_now.clear()
                next_update_check = time.time() + UPDATE_CHECK_SECONDS
                if self.update(manual):
                    return
            self.stop.wait(core.POLL_SECONDS)

    def check_token(self) -> None:
        try:
            user = core.check_token(self.config["server_url"], self.config["token"])
            logger.info("Uploading as %s", user)
            self.set_status(f"Uploading as {user}")
        except core.BadToken:
            self.refused()
        except (urllib.error.URLError, OSError, ValueError, KeyError) as e:
            logger.warning("Can't reach %s right now (%s); will keep trying", self.config["server_url"], e)

    def refused(self) -> None:
        logger.error("The bot stopped accepting this token")
        self.paused = True
        self.set_status("The bot refused the token: use Change setup code")
        self.notify("The bot stopped accepting your token. Run /uploadtoken new in Discord, then Change setup code.")

    def update(self, manual: bool) -> bool:
        """Download a newer version and stop the tray so main() swaps it in."""
        try:
            release = updater.available_update(core.VERSION, core.USER_AGENT)
            if release is None:
                if manual:
                    self.notify(f"You're on the latest version (v{core.VERSION}).")
                return False
            logger.info("Updating to v%s", release.label)
            self.set_status(f"Updating to v{release.label}…")
            self.pending_update = updater.download(release, sys.executable, core.USER_AGENT)
        except Exception as e:
            logger.warning("Update check failed: %s", e)
            if manual:
                self.notify(f"Couldn't check for updates ({e}).")
            return False
        self.icon.stop()
        return True

    def backfill(self) -> None:
        core.backfill(self.config)
        core.save_json(core.CONFIG_PATH, self.config)
        self.notify("Uploading your existing monobattle replays.")

    def resetup(self) -> None:
        threading.Thread(target=self._resetup, daemon=True).start()

    def _resetup(self) -> None:
        if not self.setup_open.acquire(blocking=False):
            return
        try:
            answer = ask_setup(first_run=False)
        finally:
            self.setup_open.release()
        if answer is None:
            return
        self.config["server_url"], self.config["token"] = answer["server"], answer["token"]
        core.save_json(core.CONFIG_PATH, self.config)
        self.paused = False
        logger.info("Uploading as %s", answer["user"])
        self.set_status(f"Uploading as {answer['user']}")

    def toggle_autostart(self) -> None:
        set_autostart(not autostart_enabled())

    def quit(self) -> None:
        self.stop.set()
        self.icon.stop()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="MonoBotUploader")
    parser.add_argument("--portable", action="store_true", help="run from here: no install, no autostart, no updates")
    parser.add_argument("--handover", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    core.setup_logging(console=False)

    if not acquire_instance(wait=15 if args.handover else 0):
        if not args.handover:
            message_box("MonoBot Uploader is already running. It's in the tray, by the clock (under ^ if hidden).")
        return 0
    installed = FROZEN and not args.portable
    if installed and not is_installed_copy():
        os.makedirs(INSTALL_DIR, exist_ok=True)
        shutil.copy2(sys.executable, installed_path())
        release_instance()
        launch(installed_path(), "--handover")
        return 0
    if installed:
        updater.remove_leftovers(sys.executable)
    logger.info("MonoBot Uploader v%s starting", core.VERSION)

    config = core.load_json(core.CONFIG_PATH)
    if not (config.get("server_url") and config.get("token")):
        answer = ask_setup(first_run=True)
        if answer is None:
            return 0
        config["server_url"], config["token"] = answer["server"], answer["token"]
        config.setdefault("since", time.time())
        if answer["backfill"]:
            core.backfill(config)
        if installed:
            set_autostart(True)
    config.setdefault("since", time.time())
    core.save_json(core.CONFIG_PATH, config)

    app = App(config, installed)
    app.run()
    if app.pending_update:
        try:
            updater.swap(sys.executable, app.pending_update)
        except OSError:
            logger.exception("Couldn't swap in the update; restarting the current version")
        release_instance()
        launch(sys.executable, "--handover")
    return 0


if __name__ == "__main__":
    sys.exit(main())
