"""Install Google's pinned Android Platform Tools after explicit SDK consent."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import shutil
import ssl
import stat
import sys
import tempfile
from urllib import request
import zipfile

from . import config_paths

# Stable channel from Google's repository2-1.xml. Never resolve a moving latest URL.
VERSION = "37.0.3"
_ARCHIVES = {
    "darwin": ("darwin", "df21339b9371fef9b19264404338dc686f59a88a1dce634b963da344909001d6"),
    "win32": ("win", "89d108360a3bf2924d3bea837239edaccc22fd6ff5befd3787c4348a9fe4f09d"),
}
_DOWNLOAD_LIMIT = 24 * 1024 * 1024
_EXTRACT_LIMIT = 64 * 1024 * 1024
_PLATFORM = sys.platform


def _binary() -> str:
    return "adb.exe" if _PLATFORM == "win32" else "adb"


def _managed() -> Path:
    return config_paths.state_dir() / "android-sdk" / "platform-tools"


def _usable(path: Path) -> bool:
    return path.is_file() and os.access(path, os.X_OK)


def find_adb() -> Path | None:
    """Resolve existing tools without starting ADB, writing files or using the network."""
    binary = _binary()
    selected = shutil.which(binary)
    if selected:
        return Path(selected).absolute()
    roots = [Path(os.environ[key]).expanduser() for key in ("ANDROID_HOME", "ANDROID_SDK_ROOT")
             if os.environ.get(key)]
    if _PLATFORM == "win32" and os.environ.get("LOCALAPPDATA"):
        roots.append(Path(os.environ["LOCALAPPDATA"]) / "Android" / "Sdk")
    if _PLATFORM == "darwin":
        roots.append(Path.home() / "Library" / "Android" / "sdk")
    candidates = [root / "platform-tools" / binary for root in roots]
    if _PLATFORM == "darwin":
        candidates.extend([Path.home() / "sdk/platform-tools/adb",
                           Path("/opt/homebrew/bin/adb"), Path("/usr/local/bin/adb")])
    candidates.append(_managed() / binary)
    return next((path.absolute() for path in candidates if _usable(path)), None)


class _NoRedirects(request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _download(destination: Path) -> None:
    suffix, expected = _ARCHIVES[_PLATFORM]
    url = f"https://dl.google.com/android/repository/platform-tools_r{VERSION}-{suffix}.zip"
    context = ssl.create_default_context()
    try:
        import certifi
    except ImportError:
        pass
    else:
        # Standalone runtimes may not have an OpenSSL system certificate path.
        context.load_verify_locations(certifi.where())
    opener = request.build_opener(_NoRedirects(), request.HTTPSHandler(context=context))
    digest = hashlib.sha256()
    with opener.open(url, timeout=30) as response, destination.open("xb") as output:
        if response.status != 200 or response.geturl() != url:
            raise OSError("Unexpected Google Platform Tools download response")
        while chunk := response.read(256 * 1024):
            if output.tell() + len(chunk) > _DOWNLOAD_LIMIT:
                raise OSError("Google Platform Tools download exceeded the size limit")
            digest.update(chunk)
            output.write(chunk)
    if digest.hexdigest() != expected:
        raise OSError("Google Platform Tools failed SHA-256 verification")


def _extract(archive: Path, staging: Path) -> None:
    # Only materialize ADB, its runtime libraries and the license/version files.
    required = {_binary(), "NOTICE.txt", "source.properties"}
    required.update({"AdbWinApi.dll", "AdbWinUsbApi.dll"} if _PLATFORM == "win32"
                    else {"lib64/libc++.dylib"})
    with zipfile.ZipFile(archive) as package:
        members = package.infolist()
        if len(members) > 128 or sum(entry.file_size for entry in members) > _EXTRACT_LIMIT:
            raise ValueError("Platform Tools archive exceeded safety limits")
        for entry in members:
            name = entry.filename
            if (not name.startswith("platform-tools/") or "\\" in name or ":" in name
                    or ".." in name.split("/") or stat.S_ISLNK(entry.external_attr >> 16)):
                raise ValueError("Unexpected Platform Tools archive path")
            relative = name.removeprefix("platform-tools/")
            if relative not in required:
                continue
            target = staging / relative
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with package.open(entry) as source, target.open("xb") as output:
                shutil.copyfileobj(source, output)
            target.chmod(0o700 if relative == _binary() else 0o600)
            required.remove(relative)
    if required:
        raise ValueError("Incomplete Google Platform Tools archive")


def ensure_adb() -> Path:
    """Return a local ADB executable. The caller obtains SDK license consent first."""
    existing = find_adb()
    if existing:
        return existing
    if _PLATFORM not in _ARCHIVES:
        raise OSError("Automatic Platform Tools setup supports only Windows and macOS")
    target = _managed()
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if target.is_symlink() or target.parent.is_symlink():
        raise OSError("Refusing to install through a linked SDK directory")
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".install-") as work:
        archive = Path(work) / "tools.zip"
        staging = Path(work) / "platform-tools"
        _download(archive)
        _extract(archive, staging)
        try:
            staging.rename(target)
        except OSError:
            # A concurrent installer may have finished first. Preserve existing files.
            if not _usable(target / _binary()):
                raise
    return target / _binary()
