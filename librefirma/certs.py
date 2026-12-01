"""Loading signing certificates and reading the holder's name from them."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import NameOID


class CertificateError(Exception):
    """Raised when a certificate file cannot be used for signing."""


class WrongPassword(CertificateError):
    pass


@dataclass
class Certificate:
    path: Path
    holder_name: str
    issuer: str
    not_after: datetime
    fingerprint: str  # SHA-256 of the certificate, hex
    signer: object  # pyhanko SimpleSigner

    @property
    def expired(self) -> bool:
        return self.not_after < datetime.now(timezone.utc)


def _attr(name: x509.Name, oid) -> str | None:
    values = name.get_attributes_for_oid(oid)
    if not values:
        return None
    value = values[0].value
    return value.strip() if isinstance(value, str) else None


def _nicer_case(text: str) -> str:
    # Many national CAs (FNMT, DNIe, ...) issue names in ALL CAPS.
    # Only touch text that is entirely upper case, so "McAllister" survives.
    if text.isupper():
        return " ".join(part.capitalize() for part in text.split())
    return text


# Trailing tax/ID numbers commonly appended to the CN, e.g.
# "GARCIA LOPEZ JUAN - 12345678Z" or "JUAN GARCIA (AUTENTICACIÓN)".
_CN_SUFFIX = re.compile(r"\s*(-\s*[A-Z0-9]{6,}|\((?:AUTENTICACI[OÓ]N|FIRMA)\))\s*$", re.I)


def holder_name(cert: x509.Certificate) -> str:
    subject = cert.subject
    given = _attr(subject, NameOID.GIVEN_NAME)
    surname = _attr(subject, NameOID.SURNAME)
    if given and surname:
        return _nicer_case(f"{given} {surname}")

    cn = _attr(subject, NameOID.COMMON_NAME)
    if cn:
        cn = _CN_SUFFIX.sub("", cn).strip()
        if cn:
            return _nicer_case(cn)

    org = _attr(subject, NameOID.ORGANIZATION_NAME)
    return org or subject.rfc4514_string()


def issuer_name(cert: x509.Certificate) -> str:
    issuer = cert.issuer
    return (
        _attr(issuer, NameOID.COMMON_NAME)
        or _attr(issuer, NameOID.ORGANIZATION_NAME)
        or issuer.rfc4514_string()
    )


def load_pkcs12(path: str | Path, password: str) -> Certificate:
    """Open a .p12/.pfx file. Raises WrongPassword or CertificateError."""
    path = Path(path)
    try:
        data = path.read_bytes()
    except OSError as e:
        raise CertificateError(f"Could not read {path.name}: {e.strerror}") from e

    pw = password.encode() if password else None
    try:
        key, cert, extra = pkcs12.load_key_and_certificates(data, pw)
    except ValueError as e:
        # cryptography reports a bad password and a corrupt file the same way
        # ("Invalid password or PKCS12 data"), so the message covers both.
        raise WrongPassword("Wrong password, or not a valid certificate file") from e

    if key is None or cert is None:
        raise CertificateError("This file does not contain a private key for signing")

    # Imported here so the UI starts quickly; pyHanko is fairly large.
    from pyhanko.sign import signers

    signer = signers.SimpleSigner.load_pkcs12_data(data, other_certs=[], passphrase=pw)
    if signer is None:
        raise CertificateError("pyHanko could not load this certificate")

    try:
        not_after = cert.not_valid_after_utc
    except AttributeError:  # cryptography < 42
        not_after = cert.not_valid_after.replace(tzinfo=timezone.utc)

    return Certificate(
        path=path,
        holder_name=holder_name(cert),
        issuer=issuer_name(cert),
        not_after=not_after,
        fingerprint=cert.fingerprint(hashes.SHA256()).hex(),
        signer=signer,
    )
