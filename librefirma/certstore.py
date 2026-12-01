"""The user's certificates: copied into the app's data folder, with their
passwords kept in the desktop keyring (GNOME Keyring / KWallet via libsecret).

Only metadata (name, issuer, expiry) lives in settings.json, so the list can be
shown without unlocking anything. The private key is loaded on demand.
"""

from __future__ import annotations

import os
import shutil
import threading
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

from gi.repository import GLib

from . import certs
from .settings import Settings, data_dir

try:
    import gi

    gi.require_version("Secret", "1")
    from gi.repository import Secret

    _SCHEMA = Secret.Schema.new(
        "io.github.chernowi.LibreFirma.Certificate",
        Secret.SchemaFlags.NONE,
        {"certificate": Secret.SchemaAttributeType.STRING},
    )
except (ImportError, ValueError):  # libsecret not installed
    Secret = None
    _SCHEMA = None


@dataclass
class StoredCertificate:
    id: str
    holder_name: str
    issuer: str
    not_after: str  # ISO 8601
    file: str

    @property
    def expiry(self) -> datetime:
        return datetime.fromisoformat(self.not_after)

    @property
    def expired(self) -> bool:
        return self.expiry < datetime.now(self.expiry.tzinfo)


class CertStore:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._loaded: dict[str, certs.Certificate] = {}
        self._session_passwords: dict[str, str] = {}

    @property
    def keyring_available(self) -> bool:
        return Secret is not None

    # ---- listing --------------------------------------------------------

    def all(self) -> list[StoredCertificate]:
        out = []
        for entry in self.settings.get("certificates", []):
            try:
                out.append(StoredCertificate(**entry))
            except TypeError:
                continue
        return out

    def get(self, cert_id: str) -> StoredCertificate | None:
        return next((c for c in self.all() if c.id == cert_id), None)

    @property
    def active(self) -> StoredCertificate | None:
        items = self.all()
        found = self.get(self.settings.get("active_certificate", ""))
        return found or (items[0] if items else None)

    def set_active(self, cert_id: str):
        self.settings["active_certificate"] = cert_id
        self.settings.save()

    def loaded(self, cert_id: str) -> certs.Certificate | None:
        return self._loaded.get(cert_id)

    # ---- adding / removing ---------------------------------------------

    def add(self, path: str | Path, password: str, remember: bool) -> StoredCertificate:
        """Validate a .p12/.pfx, keep a private copy and (optionally) its password.

        Raises certs.WrongPassword / certs.CertificateError.
        """
        cert = certs.load_pkcs12(path, password)
        cert_id = cert.fingerprint[:24]

        folder = data_dir() / "certificates"
        folder.mkdir(parents=True, exist_ok=True)
        os.chmod(folder, 0o700)
        dest = folder / f"{cert_id}.p12"
        if Path(path).resolve() != dest.resolve():
            shutil.copyfile(path, dest)
        os.chmod(dest, 0o600)

        stored = StoredCertificate(
            id=cert_id,
            holder_name=cert.holder_name,
            issuer=cert.issuer,
            not_after=cert.not_after.isoformat(),
            file=str(dest),
        )
        entries = [e for e in self.settings.get("certificates", []) if e.get("id") != cert_id]
        entries.append(asdict(stored))
        self.settings["certificates"] = entries
        self.settings["active_certificate"] = cert_id
        self.settings.save()

        cert.path = dest
        self._loaded[cert_id] = cert
        self._remember(stored, password, remember)
        return stored

    def remove(self, cert_id: str):
        stored = self.get(cert_id)
        self._loaded.pop(cert_id, None)
        self._session_passwords.pop(cert_id, None)
        self.settings["certificates"] = [
            e for e in self.settings.get("certificates", []) if e.get("id") != cert_id
        ]
        if self.settings.get("active_certificate") == cert_id:
            self.settings["active_certificate"] = ""
        self.settings.save()
        if stored:
            try:
                Path(stored.file).unlink()
            except OSError:
                pass
        if Secret is not None:
            try:
                Secret.password_clear_sync(_SCHEMA, {"certificate": cert_id}, None)
            except GLib.Error:
                pass

    # ---- unlocking ------------------------------------------------------

    def unlock_with_password(self, cert_id: str, password: str, remember: bool) -> certs.Certificate:
        stored = self.get(cert_id)
        if stored is None:
            raise certs.CertificateError("This certificate was removed")
        cert = certs.load_pkcs12(stored.file, password)
        self._loaded[cert_id] = cert
        self._remember(stored, password, remember)
        return cert

    def unlock_async(self, cert_id: str, callback):
        """Try the saved password in a worker thread.

        Calls callback(cert, None) on success, or callback(None, reason) where
        reason is "no-password", "wrong-password", or an error message.
        """
        if cert_id in self._loaded:
            callback(self._loaded[cert_id], None)
            return
        stored = self.get(cert_id)
        if stored is None:
            callback(None, "This certificate was removed")
            return
        if not Path(stored.file).is_file():
            callback(None, "The certificate file is missing. Remove it and add it again.")
            return

        def work():
            password = self._session_passwords.get(cert_id)
            if password is None and Secret is not None:
                try:
                    password = Secret.password_lookup_sync(_SCHEMA, {"certificate": cert_id}, None)
                except GLib.Error:
                    password = None
            if password is None:
                GLib.idle_add(callback, None, "no-password")
                return
            try:
                cert = certs.load_pkcs12(stored.file, password)
            except certs.WrongPassword:
                GLib.idle_add(callback, None, "wrong-password")
                return
            except certs.CertificateError as e:
                GLib.idle_add(callback, None, str(e))
                return
            self._loaded[cert_id] = cert
            GLib.idle_add(callback, cert, None)

        threading.Thread(target=work, daemon=True).start()

    def _remember(self, stored: StoredCertificate, password: str, remember: bool):
        self._session_passwords[stored.id] = password
        if Secret is None:
            return
        attrs = {"certificate": stored.id}
        try:
            if remember:
                Secret.password_store_sync(
                    _SCHEMA, attrs, Secret.COLLECTION_DEFAULT,
                    f"LibreFirma certificate: {stored.holder_name}", password, None,
                )
            else:
                Secret.password_clear_sync(_SCHEMA, attrs, None)
        except GLib.Error:
            pass  # keyring unavailable or locked: the session copy still works
