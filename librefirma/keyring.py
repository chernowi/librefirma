"""Remembered certificate passwords: the desktop keyring on Linux (GNOME
Keyring / KWallet through libsecret), Credential Manager on Windows.

Every function is safe to call from a worker thread and never raises: when
the keyring is unavailable or locked, lookups return None and stores do
nothing (LibreFirma then keeps the password for the session only).
"""

from __future__ import annotations

import sys

_TARGET = "LibreFirma certificate "  # + certificate id

if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    class _CREDENTIAL(ctypes.Structure):
        _fields_ = [
            ("Flags", wintypes.DWORD),
            ("Type", wintypes.DWORD),
            ("TargetName", wintypes.LPWSTR),
            ("Comment", wintypes.LPWSTR),
            ("LastWritten", wintypes.FILETIME),
            ("CredentialBlobSize", wintypes.DWORD),
            ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
            ("Persist", wintypes.DWORD),
            ("AttributeCount", wintypes.DWORD),
            ("Attributes", ctypes.c_void_p),
            ("TargetAlias", wintypes.LPWSTR),
            ("UserName", wintypes.LPWSTR),
        ]

    _adv = ctypes.WinDLL("advapi32", use_last_error=True)
    _adv.CredWriteW.argtypes = [ctypes.POINTER(_CREDENTIAL), wintypes.DWORD]
    _adv.CredWriteW.restype = wintypes.BOOL
    _adv.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                               ctypes.POINTER(ctypes.POINTER(_CREDENTIAL))]
    _adv.CredReadW.restype = wintypes.BOOL
    _adv.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
    _adv.CredDeleteW.restype = wintypes.BOOL
    _adv.CredFree.argtypes = [ctypes.c_void_p]
    _CRED_TYPE_GENERIC = 1
    _CRED_PERSIST_LOCAL_MACHINE = 2  # this user, this computer (not roamed)

    available = True

    def store(cert_id: str, label: str, password: str) -> None:
        blob = password.encode("utf-16-le")
        buf = (ctypes.c_ubyte * max(1, len(blob))).from_buffer_copy(blob or b"\0")
        cred = _CREDENTIAL(
            Type=_CRED_TYPE_GENERIC,
            TargetName=_TARGET + cert_id,
            Comment=label,
            CredentialBlobSize=len(blob),
            CredentialBlob=buf,
            Persist=_CRED_PERSIST_LOCAL_MACHINE,
            UserName="LibreFirma",
        )
        _adv.CredWriteW(ctypes.byref(cred), 0)

    def lookup(cert_id: str) -> str | None:
        p = ctypes.POINTER(_CREDENTIAL)()
        if not _adv.CredReadW(_TARGET + cert_id, _CRED_TYPE_GENERIC, 0, ctypes.byref(p)):
            return None
        try:
            c = p.contents
            return ctypes.string_at(c.CredentialBlob, c.CredentialBlobSize).decode("utf-16-le")
        finally:
            _adv.CredFree(p)

    def clear(cert_id: str) -> None:
        _adv.CredDeleteW(_TARGET + cert_id, _CRED_TYPE_GENERIC, 0)

else:
    try:
        import gi

        gi.require_version("Secret", "1")
        from gi.repository import GLib, Secret

        _SCHEMA = Secret.Schema.new(
            "io.github.chernowi.LibreFirma.Certificate",
            Secret.SchemaFlags.NONE,
            {"certificate": Secret.SchemaAttributeType.STRING},
        )
        available = True
    except (ImportError, ValueError):  # libsecret not installed
        available = False

    def store(cert_id: str, label: str, password: str) -> None:
        if not available:
            return
        try:
            Secret.password_store_sync(_SCHEMA, {"certificate": cert_id},
                                       Secret.COLLECTION_DEFAULT, label, password, None)
        except GLib.Error:
            pass  # keyring unavailable or locked

    def lookup(cert_id: str) -> str | None:
        if not available:
            return None
        try:
            return Secret.password_lookup_sync(_SCHEMA, {"certificate": cert_id}, None)
        except GLib.Error:
            return None

    def clear(cert_id: str) -> None:
        if not available:
            return
        try:
            Secret.password_clear_sync(_SCHEMA, {"certificate": cert_id}, None)
        except GLib.Error:
            pass
