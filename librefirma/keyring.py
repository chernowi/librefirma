"""Remembered certificate passwords: the desktop keyring on Linux (GNOME
Keyring / KWallet through libsecret), Credential Manager on Windows, the
login keychain on macOS.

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

elif sys.platform == "darwin":
    # The classic SecKeychain calls: deprecated in favour of SecItem*, which
    # need CoreFoundation dictionaries, but still supported and far simpler
    # to reach with ctypes. Items are generic passwords, service "LibreFirma",
    # account = the certificate id.
    import ctypes
    from ctypes import POINTER, byref, c_char_p, c_int32, c_uint32, c_void_p

    _SERVICE = b"LibreFirma"
    _ERR_DUPLICATE = -25299
    try:
        _sec = ctypes.CDLL("/System/Library/Frameworks/Security.framework/Security")
        _cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        _sec.SecKeychainAddGenericPassword.argtypes = [
            c_void_p, c_uint32, c_char_p, c_uint32, c_char_p, c_uint32, c_char_p, POINTER(c_void_p)]
        _sec.SecKeychainFindGenericPassword.argtypes = [
            c_void_p, c_uint32, c_char_p, c_uint32, c_char_p,
            POINTER(c_uint32), POINTER(c_void_p), POINTER(c_void_p)]
        _sec.SecKeychainItemModifyAttributesAndData.argtypes = [c_void_p, c_void_p, c_uint32, c_char_p]
        _sec.SecKeychainItemDelete.argtypes = [c_void_p]
        _sec.SecKeychainItemFreeContent.argtypes = [c_void_p, c_void_p]
        for name in ("SecKeychainAddGenericPassword", "SecKeychainFindGenericPassword",
                     "SecKeychainItemModifyAttributesAndData", "SecKeychainItemDelete",
                     "SecKeychainItemFreeContent"):
            getattr(_sec, name).restype = c_int32
        _cf.CFRelease.argtypes = [c_void_p]
        available = True
    except (OSError, AttributeError):
        available = False

    def _find(cert_id: str, want_password: bool):
        """(status, password or None, item ref or None); the caller releases the item."""
        account = cert_id.encode()
        length, data, item = c_uint32(), c_void_p(), c_void_p()
        status = _sec.SecKeychainFindGenericPassword(
            None, len(_SERVICE), _SERVICE, len(account), account,
            byref(length) if want_password else None, byref(data) if want_password else None,
            byref(item))
        if status != 0:
            return status, None, None
        password = None
        if want_password and data.value:
            password = ctypes.string_at(data, length.value).decode("utf-8", "replace")
            _sec.SecKeychainItemFreeContent(None, data)
        return status, password, item

    def store(cert_id: str, label: str, password: str) -> None:
        if not available:
            return
        account, secret = cert_id.encode(), password.encode()
        item = c_void_p()
        status = _sec.SecKeychainAddGenericPassword(
            None, len(_SERVICE), _SERVICE, len(account), account, len(secret), secret, byref(item))
        if status == _ERR_DUPLICATE:
            status, _, item = _find(cert_id, False)
            if status == 0:
                _sec.SecKeychainItemModifyAttributesAndData(item, None, len(secret), secret)
        if item and item.value:
            _cf.CFRelease(item)

    def lookup(cert_id: str) -> str | None:
        if not available:
            return None
        status, password, item = _find(cert_id, True)
        if item and item.value:
            _cf.CFRelease(item)
        return password if status == 0 else None

    def clear(cert_id: str) -> None:
        if not available:
            return
        status, _, item = _find(cert_id, False)
        if status == 0 and item.value:
            _sec.SecKeychainItemDelete(item)
            _cf.CFRelease(item)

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
