"""Certificates installed in Windows, smart cards included (the DNIe).

Windows lists the certificates of an inserted smart card in the user's
"Personal" store (the Certificate Propagation service copies them there), next
to software certificates imported from a .p12 or by the FNMT web page. Their
private keys never leave the card or Windows: signing goes through CNG
(NCryptSignHash), and Windows itself asks for the PIN.

Everything is plain ctypes on DLLs that ship with Windows (crypt32, ncrypt,
advapi32, winscard), so no driver or middleware has to be installed beyond
the card's minidriver, which Windows Update installs by itself the first time
a DNIe is inserted.
"""

from __future__ import annotations

import ctypes
import hashlib
import sys
from ctypes import wintypes
from dataclasses import dataclass

if sys.platform != "win32":  # pragma: no cover - imported only on Windows
    raise ImportError("wincert is Windows only")

from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.serialization import Encoding
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from . import certs

_crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
_ncrypt = ctypes.WinDLL("ncrypt", use_last_error=True)
_advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)


class _CERT_CONTEXT(ctypes.Structure):
    _fields_ = [
        ("dwCertEncodingType", wintypes.DWORD),
        ("pbCertEncoded", ctypes.POINTER(ctypes.c_ubyte)),
        ("cbCertEncoded", wintypes.DWORD),
        ("pCertInfo", ctypes.c_void_p),
        ("hCertStore", ctypes.c_void_p),
    ]


_PCCERT = ctypes.POINTER(_CERT_CONTEXT)


class _KEY_PROV_INFO(ctypes.Structure):
    _fields_ = [
        ("pwszContainerName", wintypes.LPWSTR),
        ("pwszProvName", wintypes.LPWSTR),
        ("dwProvType", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("cProvParam", wintypes.DWORD),
        ("rgProvParam", ctypes.c_void_p),
        ("dwKeySpec", wintypes.DWORD),
    ]


class _PKCS1_PADDING(ctypes.Structure):
    _fields_ = [("pszAlgId", wintypes.LPCWSTR)]


_crypt32.CertOpenStore.restype = ctypes.c_void_p
_crypt32.CertOpenStore.argtypes = [ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p,
                                   wintypes.DWORD, ctypes.c_void_p]
_crypt32.CertCloseStore.argtypes = [ctypes.c_void_p, wintypes.DWORD]
_crypt32.CertEnumCertificatesInStore.restype = _PCCERT
_crypt32.CertEnumCertificatesInStore.argtypes = [ctypes.c_void_p, _PCCERT]
_crypt32.CertDuplicateCertificateContext.restype = _PCCERT
_crypt32.CertDuplicateCertificateContext.argtypes = [_PCCERT]
_crypt32.CertFreeCertificateContext.argtypes = [_PCCERT]
_crypt32.CertGetCertificateContextProperty.restype = wintypes.BOOL
_crypt32.CertGetCertificateContextProperty.argtypes = [
    _PCCERT, wintypes.DWORD, ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD)]
_crypt32.CryptAcquireCertificatePrivateKey.restype = wintypes.BOOL
_crypt32.CryptAcquireCertificatePrivateKey.argtypes = [
    _PCCERT, wintypes.DWORD, ctypes.c_void_p, ctypes.POINTER(ctypes.c_size_t),
    ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.BOOL)]

_ncrypt.NCryptSignHash.restype = ctypes.c_long
_ncrypt.NCryptSignHash.argtypes = [
    ctypes.c_size_t, ctypes.c_void_p, ctypes.c_char_p, wintypes.DWORD,
    ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), wintypes.DWORD]
_ncrypt.NCryptSetProperty.restype = ctypes.c_long
_ncrypt.NCryptSetProperty.argtypes = [ctypes.c_size_t, wintypes.LPCWSTR, ctypes.c_void_p,
                                      wintypes.DWORD, wintypes.DWORD]
_ncrypt.NCryptGetProperty.restype = ctypes.c_long
_ncrypt.NCryptGetProperty.argtypes = [ctypes.c_size_t, wintypes.LPCWSTR, ctypes.c_void_p,
                                      wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), wintypes.DWORD]
_ncrypt.NCryptFreeObject.argtypes = [ctypes.c_size_t]

_advapi32.CryptCreateHash.restype = wintypes.BOOL
_advapi32.CryptCreateHash.argtypes = [ctypes.c_size_t, wintypes.DWORD, ctypes.c_size_t,
                                      wintypes.DWORD, ctypes.POINTER(ctypes.c_size_t)]
_advapi32.CryptSetHashParam.restype = wintypes.BOOL
_advapi32.CryptSetHashParam.argtypes = [ctypes.c_size_t, wintypes.DWORD, ctypes.c_char_p,
                                        wintypes.DWORD]
_advapi32.CryptSignHashW.restype = wintypes.BOOL
_advapi32.CryptSignHashW.argtypes = [ctypes.c_size_t, wintypes.DWORD, wintypes.LPCWSTR,
                                     wintypes.DWORD, ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD)]
_advapi32.CryptDestroyHash.argtypes = [ctypes.c_size_t]
_advapi32.CryptReleaseContext.argtypes = [ctypes.c_size_t, wintypes.DWORD]
_advapi32.CryptAcquireContextW.restype = wintypes.BOOL
_advapi32.CryptAcquireContextW.argtypes = [ctypes.POINTER(ctypes.c_size_t), wintypes.LPCWSTR,
                                           wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]

_CERT_STORE_PROV_SYSTEM_W = 10
_CERT_SYSTEM_STORE_CURRENT_USER = 1 << 16
_CERT_SYSTEM_STORE_LOCAL_MACHINE = 2 << 16
_CERT_STORE_READONLY_FLAG = 0x8000
_CERT_STORE_OPEN_EXISTING_FLAG = 0x4000
_CERT_KEY_PROV_INFO_PROP_ID = 2
_CRYPT_ACQUIRE_CACHE_FLAG = 0x1
_CRYPT_ACQUIRE_COMPARE_KEY_FLAG = 0x4
_CRYPT_ACQUIRE_PREFER_NCRYPT_KEY_FLAG = 0x20000
_CERT_NCRYPT_KEY_SPEC = 0xFFFFFFFF
_BCRYPT_PAD_PKCS1 = 2
_PROV_RSA_AES = 24
_MS_ENH_RSA_AES_PROV = "Microsoft Enhanced RSA and AES Cryptographic Provider"
_HP_HASHVAL = 2
_CALG = {"sha1": 0x8004, "sha256": 0x800C, "sha384": 0x800D, "sha512": 0x800E}

# HRESULTs worth a human message.
_CANCELLED = {0x800704C7, 0x8010006E}  # ERROR_CANCELLED, SCARD_W_CANCELLED_BY_USER
_ERRORS = {
    0x8010000C: "Insert the smart card (DNIe) that holds this certificate.",  # NO_SMARTCARD
    0x80100069: "The smart card was removed. Insert it and try again.",  # REMOVED_CARD
    0x8010002E: "The card reader isn't connected.",  # NO_READERS_AVAILABLE
    0x8010006B: "Wrong PIN.",  # SCARD_W_WRONG_CHV
    0x8010006C: "The card is blocked after too many wrong PINs. Unblock it at a "
                "DNIe update point (Punto de Actualización).",  # CHV_BLOCKED
    0x80090016: "Windows can't find this certificate's private key. If it is on a "
                "smart card, insert the card.",  # NTE_BAD_KEYSET
    0x80090010: "Access to the private key was denied.",  # NTE_PERM
    0x8009000D: "Windows can't find this certificate's private key.",  # NTE_NO_KEY
}


class Cancelled(certs.CertificateError):
    """The user dismissed the PIN prompt."""


def _fail(what: str, code: int):
    code &= 0xFFFFFFFF
    if code in _CANCELLED:
        raise Cancelled("Signing was cancelled")
    msg = _ERRORS.get(code)
    if msg is None:
        msg = f"{what} failed: {ctypes.FormatError(code).strip()} (0x{code:08X})"
    raise certs.CertificateError(msg)


def _hresult_from_win32(err: int) -> int:
    if err <= 0 or err & 0x80000000:
        return err
    return 0x80070000 | (err & 0xFFFF)


# ---------------------------------------------------------------------------
# reading the store


@dataclass
class WindowsCertificate:
    thumbprint: str  # SHA-1 of the DER, hex lowercase (what certmgr shows)
    der: bytes
    cert: x509.Certificate
    provider: str
    smartcard: bool

    @property
    def id(self) -> str:
        return "win-" + self.thumbprint


def _open(name: str, location: int):
    return _crypt32.CertOpenStore(
        _CERT_STORE_PROV_SYSTEM_W, 0, None,
        location | _CERT_STORE_READONLY_FLAG | _CERT_STORE_OPEN_EXISTING_FLAG,
        ctypes.c_wchar_p(name))


def _iter_store(name: str, location: int = _CERT_SYSTEM_STORE_CURRENT_USER):
    """Yield (context, der) pairs. Contexts are only valid during iteration."""
    store = _open(name, location)
    if not store:
        return
    try:
        ctx = _crypt32.CertEnumCertificatesInStore(store, None)
        while ctx:
            c = ctx.contents
            yield ctx, ctypes.string_at(c.pbCertEncoded, c.cbCertEncoded)
            ctx = _crypt32.CertEnumCertificatesInStore(store, ctx)
    finally:
        _crypt32.CertCloseStore(store, 0)


def _key_provider(ctx) -> str | None:
    """Provider name of the certificate's private key, None without one."""
    size = wintypes.DWORD(0)
    if not _crypt32.CertGetCertificateContextProperty(
            ctx, _CERT_KEY_PROV_INFO_PROP_ID, None, ctypes.byref(size)):
        return None
    buf = ctypes.create_string_buffer(size.value)
    if not _crypt32.CertGetCertificateContextProperty(
            ctx, _CERT_KEY_PROV_INFO_PROP_ID, buf, ctypes.byref(size)):
        return None
    info = ctypes.cast(buf, ctypes.POINTER(_KEY_PROV_INFO)).contents
    return info.pwszProvName or ""


_SIGNING_EKUS = {
    ExtendedKeyUsageOID.CLIENT_AUTH,
    ExtendedKeyUsageOID.EMAIL_PROTECTION,
    ExtendedKeyUsageOID.ANY_EXTENDED_KEY_USAGE,
    x509.ObjectIdentifier("1.3.6.1.5.5.7.3.36"),  # id-kp-documentSigning
    x509.ObjectIdentifier("1.3.6.1.4.1.311.10.3.12"),  # Microsoft document signing
    x509.ObjectIdentifier("1.2.840.113583.1.1.5"),  # Adobe Authentic Documents Trust
}


def _usable_for_signing(cert: x509.Certificate) -> bool:
    if cert.subject == cert.issuer:
        return False  # self-signed: test and development certificates
    try:
        ku = cert.extensions.get_extension_for_class(x509.KeyUsage).value
        if not (ku.digital_signature or ku.content_commitment):
            return False
    except x509.ExtensionNotFound:
        pass
    try:
        eku = cert.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
        if not _SIGNING_EKUS.intersection(eku):
            return False  # e.g. TLS server certificates
    except x509.ExtensionNotFound:
        pass
    cn = " ".join(a.value for a in cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME))
    # The DNIe carries two certificates. "AUTENTICACIÓN" is for logging in;
    # documents are signed with "FIRMA".
    if "(AUTENTICACI" in cn.upper():
        return False
    return True


def personal_certificates() -> list[WindowsCertificate]:
    """Signing certificates with a private key in the user's Personal store."""
    out = []
    seen = set()
    for ctx, der in _iter_store("MY"):
        provider = _key_provider(ctx)
        if provider is None:
            continue
        thumb = hashlib.sha1(der).hexdigest()
        if thumb in seen:
            continue
        try:
            cert = x509.load_der_x509_certificate(der)
        except ValueError:
            continue
        if not _usable_for_signing(cert):
            continue
        seen.add(thumb)
        out.append(WindowsCertificate(
            thumbprint=thumb, der=der, cert=cert, provider=provider,
            smartcard="smart card" in provider.lower(),
        ))
    out.sort(key=lambda c: (not c.smartcard, certs.holder_name(c.cert).lower()))
    return out


def _find_context(thumbprint: str):
    """A duplicated context for the certificate (free with CertFreeCertificateContext)."""
    for ctx, der in _iter_store("MY"):
        if hashlib.sha1(der).hexdigest() == thumbprint:
            return _crypt32.CertDuplicateCertificateContext(ctx)
    return None


def _issuer_chain(cert: x509.Certificate) -> list[x509.Certificate]:
    """Intermediate CA certificates up to (not including) the root, from the
    Windows CA stores, so validators can build the chain."""
    pool: dict[bytes, list[x509.Certificate]] = {}
    for name, loc in (("CA", _CERT_SYSTEM_STORE_CURRENT_USER),
                      ("CA", _CERT_SYSTEM_STORE_LOCAL_MACHINE),
                      ("ROOT", _CERT_SYSTEM_STORE_LOCAL_MACHINE)):
        for _ctx, der in _iter_store(name, loc):
            try:
                c = x509.load_der_x509_certificate(der)
            except ValueError:
                continue
            pool.setdefault(c.subject.public_bytes(), []).append(c)

    chain = []
    current = cert
    for _ in range(8):
        if current.subject == current.issuer:
            break
        issuer = None
        for cand in pool.get(current.issuer.public_bytes(), []):
            try:
                current.verify_directly_issued_by(cand)
            except Exception:
                continue
            issuer = cand
            break
        if issuer is None or issuer.subject == issuer.issuer:
            break
        chain.append(issuer)
        current = issuer
    return chain


# ---------------------------------------------------------------------------
# smart card readers (for a helpful message when no certificate shows up)


def smartcard_state() -> str:
    """"none" (no reader), "empty" (reader without card) or "card"."""
    try:
        winscard = ctypes.WinDLL("winscard")
    except OSError:
        return "none"
    ctx = ctypes.c_size_t(0)
    if winscard.SCardEstablishContext(2, None, None, ctypes.byref(ctx)) != 0:  # SYSTEM scope
        return "none"
    try:
        size = wintypes.DWORD(0)
        if winscard.SCardListReadersW(ctx, None, None, ctypes.byref(size)) != 0 or size.value < 2:
            return "none"
        buf = ctypes.create_unicode_buffer(size.value)
        winscard.SCardListReadersW(ctx, None, buf, ctypes.byref(size))
        readers = [r for r in buf[:size.value].split("\0") if r]

        class _STATE(ctypes.Structure):
            _fields_ = [("szReader", wintypes.LPCWSTR), ("pvUserData", ctypes.c_void_p),
                        ("dwCurrentState", wintypes.DWORD), ("dwEventState", wintypes.DWORD),
                        ("cbAtr", wintypes.DWORD), ("rgbAtr", ctypes.c_ubyte * 36)]

        states = (_STATE * len(readers))()
        for s, r in zip(states, readers):
            s.szReader = r
        if winscard.SCardGetStatusChangeW(ctx, 0, states, len(readers)) != 0:
            return "empty"
        present = any(s.dwEventState & 0x20 for s in states)  # SCARD_STATE_PRESENT
        return "card" if present else "empty"
    finally:
        winscard.SCardReleaseContext(ctx)


# ---------------------------------------------------------------------------
# signing


def _ncrypt_sign(key, digest: bytes, md: str, ecdsa: bool) -> bytes:
    pad = _PKCS1_PADDING(md.upper())
    padp, flags = (None, 0) if ecdsa else (ctypes.byref(pad), _BCRYPT_PAD_PKCS1)
    size = wintypes.DWORD(0)
    st = _ncrypt.NCryptSignHash(key, padp, digest, len(digest), None, 0, ctypes.byref(size), flags)
    if st:
        _fail("Signing", st)
    out = ctypes.create_string_buffer(size.value)
    st = _ncrypt.NCryptSignHash(key, padp, digest, len(digest), out, size, ctypes.byref(size), flags)
    if st:
        _fail("Signing", st)
    sig = out.raw[:size.value]
    if ecdsa:  # CNG returns r || s; CMS wants DER
        from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

        n = len(sig) // 2
        sig = encode_dss_signature(int.from_bytes(sig[:n], "big"), int.from_bytes(sig[n:], "big"))
    return sig


def _capi_sign(prov, keyspec: int, digest: bytes, md: str) -> bytes:
    # Legacy CryptoAPI key. Its provider may be one that predates SHA-2, so
    # open the same container with the AES provider, which signs any hash.
    hprov = prov
    container = None
    try:
        size = wintypes.DWORD(0)
        get = _advapi32.CryptGetProvParam
        get.argtypes = [ctypes.c_size_t, wintypes.DWORD, ctypes.c_void_p,
                        ctypes.POINTER(wintypes.DWORD), wintypes.DWORD]
        if get(prov, 6, None, ctypes.byref(size), 0):  # PP_CONTAINER
            buf = ctypes.create_string_buffer(size.value)
            if get(prov, 6, buf, ctypes.byref(size), 0):
                container = buf.value.decode("mbcs", "replace")
        if container:
            alt = ctypes.c_size_t(0)
            if _advapi32.CryptAcquireContextW(ctypes.byref(alt), container, _MS_ENH_RSA_AES_PROV,
                                              _PROV_RSA_AES, 0):
                hprov = alt.value
    except Exception:
        hprov = prov
    h = ctypes.c_size_t(0)
    try:
        if not _advapi32.CryptCreateHash(hprov, _CALG[md], 0, 0, ctypes.byref(h)):
            _fail("Preparing the signature", _hresult_from_win32(ctypes.get_last_error()))
        if not _advapi32.CryptSetHashParam(h, _HP_HASHVAL, digest, 0):
            _fail("Preparing the signature", _hresult_from_win32(ctypes.get_last_error()))
        size = wintypes.DWORD(0)
        if not _advapi32.CryptSignHashW(h, keyspec, None, 0, None, ctypes.byref(size)):
            _fail("Signing", _hresult_from_win32(ctypes.get_last_error()))
        out = ctypes.create_string_buffer(size.value)
        if not _advapi32.CryptSignHashW(h, keyspec, None, 0, out, ctypes.byref(size)):
            _fail("Signing", _hresult_from_win32(ctypes.get_last_error()))
        return out.raw[:size.value][::-1]  # CryptoAPI is little-endian
    finally:
        if h.value:
            _advapi32.CryptDestroyHash(h)
        if hprov != prov:
            _advapi32.CryptReleaseContext(hprov, 0)


def sign_digest(thumbprint: str, digest: bytes, md: str, ecdsa: bool, hwnd: int = 0) -> bytes:
    """Sign a precomputed digest with the certificate's private key.

    Windows shows its own PIN prompt for smart cards, owned by `hwnd`.
    """
    ctx = _find_context(thumbprint)
    if not ctx:
        raise certs.CertificateError(
            "This certificate is no longer installed in Windows. If it is on a "
            "smart card, insert the card.")
    try:
        key = ctypes.c_size_t(0)
        spec = wintypes.DWORD(0)
        free = wintypes.BOOL(False)
        # Ask the window to own the PIN dialog. CRYPT_ACQUIRE_WINDOW_HANDLE_FLAG
        # takes the HWND through pvParameters.
        flags = _CRYPT_ACQUIRE_PREFER_NCRYPT_KEY_FLAG | _CRYPT_ACQUIRE_COMPARE_KEY_FLAG
        param = None
        if hwnd:
            flags |= 0x80  # CRYPT_ACQUIRE_WINDOW_HANDLE_FLAG
            param = ctypes.byref(ctypes.c_void_p(hwnd))
        if not _crypt32.CryptAcquireCertificatePrivateKey(
                ctx, flags, param, ctypes.byref(key), ctypes.byref(spec), ctypes.byref(free)):
            _fail("Opening the private key", _hresult_from_win32(ctypes.get_last_error()))
        try:
            if spec.value == _CERT_NCRYPT_KEY_SPEC:
                if hwnd:
                    h = ctypes.c_void_p(hwnd)
                    _ncrypt.NCryptSetProperty(key, "HWND Handle", ctypes.byref(h),
                                              ctypes.sizeof(h), 0)
                return _ncrypt_sign(key.value, digest, md, ecdsa)
            if ecdsa:
                raise certs.CertificateError("This key type isn't supported")
            return _capi_sign(key.value, spec.value, digest, md)
        finally:
            if free.value:
                if spec.value == _CERT_NCRYPT_KEY_SPEC:
                    _ncrypt.NCryptFreeObject(key)
                else:
                    _advapi32.CryptReleaseContext(key, 0)
    finally:
        _crypt32.CertFreeCertificateContext(ctx)


def make_signer(wc: WindowsCertificate):
    """A pyHanko signer whose private-key operation happens in Windows."""
    from asn1crypto import x509 as asn1_x509
    from pyhanko.sign import signers
    from pyhanko.sign.general import SigningError
    from pyhanko_certvalidator.registry import SimpleCertificateStore

    signing_cert = asn1_x509.Certificate.load(wc.der)
    chain = [asn1_x509.Certificate.load(c.public_bytes(Encoding.DER)) for c in _issuer_chain(wc.cert)]
    ecdsa = signing_cert.public_key.algorithm == "ec"
    key_bytes = (signing_cert.public_key.bit_size + 7) // 8

    class WindowsSigner(signers.Signer):
        hwnd = 0

        def __init__(self):
            super().__init__(
                signing_cert=signing_cert,
                cert_registry=SimpleCertificateStore.from_certs([signing_cert, *chain]),
            )

        async def async_sign_raw(self, data: bytes, digest_algorithm: str, dry_run=False) -> bytes:
            md = digest_algorithm.lower().replace("-", "")
            if dry_run:
                return bytes(key_bytes * 2 + 8 if ecdsa else key_bytes)
            digest = hashlib.new(md, data).digest()
            try:
                return sign_digest(wc.thumbprint, digest, md, ecdsa, self.hwnd)
            except Cancelled:
                raise
            except certs.CertificateError as e:
                raise SigningError(str(e)) from e

    return WindowsSigner()


def load(wc: WindowsCertificate) -> certs.Certificate:
    cert = wc.cert
    try:
        not_after = cert.not_valid_after_utc
    except AttributeError:  # cryptography < 42
        from datetime import timezone

        not_after = cert.not_valid_after.replace(tzinfo=timezone.utc)
    return certs.Certificate(
        path=None,
        holder_name=certs.holder_name(cert),
        issuer=certs.issuer_name(cert),
        not_after=not_after,
        fingerprint=cert.fingerprint(hashes.SHA256()).hex(),
        signer=make_signer(wc),
    )
