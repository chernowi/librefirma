"""Compatibility patches for pyHanko.

AES-256 revision 5 encryption
-----------------------------
Before ISO 32000-2 standardised AES-256 as revision 6, Adobe shipped an
earlier variant in Acrobat 9 (Adobe Extension Level 3), recorded as ``/R 5``.
It uses the same /O, /U, /OE, /UE and /Perms layout and the same AESV3 crypt
filter as revision 6; only the password hash differs: one plain SHA-256 of
password + salt (+ /U for the owner password) instead of the iterated
algorithm 2.B.

iText still writes revision 5, and so do the e-Apostille services that use it
(the UK FCDO, among others). pyHanko only knows revision 6, so it rejects the
empty user password of such files and LibreFirma would ask for a password the
user does not have.

``install()`` teaches pyHanko's standard security handler to authenticate
revision 5 files. Everything after authentication (decrypting objects,
encrypting incremental updates) is shared with revision 6 and needs no
change. The file's own /Encrypt dictionary is reused for updates, so the
saved file stays revision 5.
"""

from __future__ import annotations

from hashlib import sha256

_installed = False


def _r5_authenticate(handler, password):
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    from pyhanko.pdf_utils.crypt import standard
    from pyhanko.pdf_utils.crypt.api import AuthStatus

    pw = standard._r6_normalise_pw(password)
    o_entry = standard._R6KeyEntry.from_bytes(handler.odata)
    u_entry = standard._R6KeyEntry.from_bytes(handler.udata)

    def h(salt: bytes, extra: bytes = b"") -> bytes:
        return sha256(pw + salt + extra).digest()

    if h(o_entry.validation_salt, handler.udata) == o_entry.hash_value:
        status = AuthStatus.OWNER
        interm, wrapped = h(o_entry.key_salt, handler.udata), handler.oeseed
    elif h(u_entry.validation_salt) == u_entry.hash_value:
        status = AuthStatus.USER
        interm, wrapped = h(u_entry.key_salt), handler.ueseed
    else:
        return AuthStatus.FAILED, None

    dec = Cipher(algorithms.AES(interm), modes.CBC(b"\0" * 16)).decryptor()
    key = dec.update(wrapped) + dec.finalize()
    handler._credential = standard._PasswordCredential({"pwd_bytes": pw})
    return status, key


def install() -> None:
    """Patch pyHanko once. Safe to call many times."""
    global _installed
    if _installed:
        return
    _installed = True

    from pyhanko.pdf_utils.crypt import standard

    cls = standard.StandardSecurityHandler
    orig_instantiate = cls.instantiate_from_pdf_object.__func__
    orig_auth_r6 = cls._authenticate_r6

    def instantiate_from_pdf_object(klass, encrypt_dict):
        handler = orig_instantiate(klass, encrypt_dict)
        try:
            handler._librefirma_r5 = int(encrypt_dict["/R"]) == 5
        except (KeyError, TypeError, ValueError):
            handler._librefirma_r5 = False
        return handler

    def _authenticate_r6(self, password):
        # pyHanko maps the unknown /R 5 to revision OTHER, which compares as
        # newer than revision 6 and so lands here.
        if getattr(self, "_librefirma_r5", False):
            return _r5_authenticate(self, password)
        return orig_auth_r6(self, password)

    cls.instantiate_from_pdf_object = classmethod(instantiate_from_pdf_object)
    cls._authenticate_r6 = _authenticate_r6
