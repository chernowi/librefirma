"""Small JSON settings file. Never stores passwords (those go to the keyring)."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from .signing import DATE_FORMATS, DEFAULT_TEMPLATE

_DEFAULTS = {
    "certificates": [],  # see certstore.StoredCertificate
    "active_certificate": "",
    "template": DEFAULT_TEMPLATE,
    "date_format": DATE_FORMATS[0][0],
    "border": True,
    "reason": "",
    "location": "",
    "text_size": 11,
    "last_folder": "",
    "window_size": [1180, 800],
}


def _windows_dir(var: str, csidl: int) -> Path:
    base = os.environ.get(var)
    if not base:  # ask Windows (CSIDL_APPDATA / CSIDL_LOCAL_APPDATA)
        import ctypes

        buf = ctypes.create_unicode_buffer(260)
        ctypes.windll.shell32.SHGetFolderPathW(None, csidl, None, 0, buf)
        base = buf.value or os.path.expanduser("~")
    return Path(base) / "LibreFirma"


def _mac_dir(kind: str) -> Path:
    return Path(os.path.expanduser(f"~/Library/{kind}")) / "LibreFirma"


def config_dir() -> Path:
    if sys.platform == "win32":  # %APPDATA%\LibreFirma
        return _windows_dir("APPDATA", 0x1A)
    if sys.platform == "darwin":
        return _mac_dir("Application Support")
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return Path(base) / "librefirma"


def data_dir() -> Path:
    if sys.platform == "win32":  # certificates stay on this computer
        return _windows_dir("LOCALAPPDATA", 0x1C)
    if sys.platform == "darwin":
        return _mac_dir("Application Support")
    base = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    return Path(base) / "librefirma"


def cache_dir() -> Path:
    if sys.platform == "win32":
        return _windows_dir("LOCALAPPDATA", 0x1C) / "Cache"
    if sys.platform == "darwin":
        return _mac_dir("Caches")
    base = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
    return Path(base) / "librefirma"


def _path() -> Path:
    return config_dir() / "settings.json"


class Settings(dict):
    def __init__(self):
        super().__init__(_DEFAULTS)
        self.legacy_certificate: str | None = None
        try:
            self.update(json.loads(_path().read_text(encoding="utf-8")))
        except (OSError, ValueError):
            self._import_legacy()

    def _import_legacy(self):
        """Carry over preferences from the app's earlier name, Sello."""
        old = _path().parent.parent / "sello" / "settings.json"
        try:
            data = json.loads(old.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        for key in ("template", "date_format", "border", "reason", "location",
                    "last_folder", "window_size"):
            if key in data:
                self[key] = data[key]
        path = data.get("certificate_path")
        if path and Path(path).is_file():
            self.legacy_certificate = path

    def save(self):
        path = _path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self, indent=2, ensure_ascii=False), encoding="utf-8")
            tmp.replace(path)
        except OSError:
            pass
