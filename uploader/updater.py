"""Self-update for the Windows app from the repo's GitHub Releases.

A release is tagged uploader-v<version> and carries the exe plus
<exe>.sha256; the download is used only if its hash matches. A running exe
can't be overwritten but can be renamed, so the swap is: running -> .old,
download -> running, start it, exit. The next start deletes .old."""

import hashlib
import json
import logging
import os
import urllib.request

logger = logging.getLogger("monobot_uploader")

RELEASES_URL = "https://api.github.com/repos/Pokebunny/MonoBot/releases?per_page=30"
TAG_PREFIX = "uploader-v"
EXE_NAME = "MonoBotUploader.exe"


class Release:
    def __init__(self, version: tuple[int, ...], exe_url: str, sha_url: str):
        self.version = version
        self.exe_url = exe_url
        self.sha_url = sha_url

    @property
    def label(self) -> str:
        return ".".join(map(str, self.version))


def parse_version(text: str) -> tuple[int, ...] | None:
    try:
        return tuple(int(part) for part in text.split("."))
    except ValueError:
        return None


def newest_release(releases: list[dict]) -> Release | None:
    """The highest uploader release with both files, from the GitHub API's
    release list. Drafts and pre-releases are left out."""
    best = None
    for release in releases:
        tag = release.get("tag_name", "")
        if release.get("draft") or release.get("prerelease") or not tag.startswith(TAG_PREFIX):
            continue
        version = parse_version(tag[len(TAG_PREFIX) :])
        assets = {a.get("name"): a.get("browser_download_url") for a in release.get("assets", [])}
        exe, sha = assets.get(EXE_NAME), assets.get(EXE_NAME + ".sha256")
        if version and exe and sha and (best is None or version > best.version):
            best = Release(version, exe, sha)
    return best


def _get(url: str, user_agent: str, timeout: int = 60) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": user_agent})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()


def available_update(current: str, user_agent: str) -> Release | None:
    """A release newer than `current`, or None."""
    releases = json.loads(_get(RELEASES_URL, user_agent))
    release = newest_release(releases)
    return release if release and release.version > parse_version(current) else None


def download(release: Release, exe_path: str, user_agent: str) -> str:
    """Fetch the release next to `exe_path` as <exe>.new and return its path.
    Raises ValueError if it doesn't match its published hash."""
    data = _get(release.exe_url, user_agent, timeout=300)
    expected = _get(release.sha_url, user_agent).decode().split()[0].lower()
    if hashlib.sha256(data).hexdigest() != expected:
        raise ValueError(f"v{release.label} didn't match its published hash")
    new_path = exe_path + ".new"
    with open(new_path, "wb") as f:
        f.write(data)
    return new_path


def swap(exe_path: str, new_path: str) -> None:
    """Put `new_path` where the running exe is, keeping the old one as .old."""
    old_path = exe_path + ".old"
    if os.path.exists(old_path):
        os.remove(old_path)
    os.replace(exe_path, old_path)
    try:
        os.replace(new_path, exe_path)
    except OSError:
        os.replace(old_path, exe_path)
        raise


def remove_leftovers(exe_path: str) -> None:
    """Delete the previous version an update left behind."""
    for suffix in (".old", ".new"):
        try:
            os.remove(exe_path + suffix)
        except FileNotFoundError:
            pass
        except OSError as e:
            logger.info("Couldn't remove %s yet (%s)", exe_path + suffix, e)
