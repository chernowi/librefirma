"""Smoke test for an installed LibreFirma: load a PKCS#12, add text to a
PDF, sign it and check the signature. Run by the release workflow against
the .deb (python3 -I packaging/smoke-test.py), the Flatpak
(flatpak run --command=python3 io.github.chernowi.LibreFirma smoke-test.py),
the Windows build (see packaging/windows/build.sh) and the macOS app
(LibreFirma.app/Contents/MacOS/LibreFirma --smoke-test).
"""
import datetime as dt
import os
import sys
import tempfile

# The .deb installs to /usr/lib/librefirma (+ vendor), the Flatpak to /app/lib/librefirma.
for lib in ("/usr/lib/librefirma", "/app/lib/librefirma"):
    if os.path.isdir(lib):
        sys.path[:0] = [lib, os.path.join(lib, "vendor")]
tmp = tempfile.mkdtemp()
import gi
gi.require_version("Gtk", "4.0"); gi.require_version("Adw", "1")
from gi.repository import Adw
if sys.platform in ("win32", "darwin"):
    from librefirma import keyring
    if sys.platform == "win32":
        from librefirma import wincert
        wincert.personal_certificates(); wincert.smartcard_state()
    assert keyring.available
    keyring.store("smoke-test", "LibreFirma smoke test", "pw")
    assert keyring.lookup("smoke-test") == "pw"
    keyring.clear("smoke-test")
    assert keyring.lookup("smoke-test") is None
else:
    gi.require_version("Secret", "1")
    from gi.repository import Secret
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import pkcs12
from cryptography.x509.oid import NameOID
import pypdfium2 as pdfium
from librefirma import certs, document, signing
now = dt.datetime.now(dt.timezone.utc)
key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
name = x509.Name([x509.NameAttribute(NameOID.GIVEN_NAME, "ANA"),
                  x509.NameAttribute(NameOID.SURNAME, "PEÑA"),
                  x509.NameAttribute(NameOID.COMMON_NAME, "PEÑA ANA - 1Z")])
cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
        .public_key(key.public_key()).serial_number(1)
        .not_valid_before(now).not_valid_after(now + dt.timedelta(days=1))
        .sign(key, hashes.SHA256()))
open(os.path.join(tmp, "t.p12"), "wb").write(pkcs12.serialize_key_and_certificates(
    b"t", key, cert, None, serialization.BestAvailableEncryption(b"pw")))
c = certs.load_pkcs12(os.path.join(tmp, "t.p12"), "pw")
assert c.holder_name == "Ana Peña", c.holder_name
doc = pdfium.PdfDocument.new(); doc.new_page(595, 842); doc.save(os.path.join(tmp, "in.pdf"))
data = open(os.path.join(tmp, "in.pdf"), "rb").read()
data = document.apply_edits(data, {}, [document.FreeText(0, (72, 72, 100, 16), "Hola", 11)],
                            [((0, 0, 595, 842), 0)])
out = signing.sign_bytes(data, c.signer, signing.Placement(0, (300, 700, 200, 54)), "Firmado")
sigs = document.analyse(out).signatures
assert sigs and sigs[0].intact, sigs
# A picture in the mark: a JPEG (decoded by GdkPixbuf or GTK) and one of
# LibreFirma's own stored PNGs, imported as the user would.
os.environ["XDG_DATA_HOME"] = os.environ["LOCALAPPDATA"] = tmp
import base64
from librefirma import picture
JPEG = base64.b64decode("""
/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAoHBwgHBgoICAgLCgoLDhgQDg0NDh0VFhEYIx8lJCIfIiEmKzcvJik0KSEi
MEExNDk7Pj4+JS5ESUM8SDc9Pjv/2wBDAQoLCw4NDhwQEBw7KCIoOzs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7
Ozs7Ozs7Ozs7Ozs7Ozs7Ozs7Ozv/wAARCAAQADADASIAAhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcI
CQoL/8QAtRAAAgEDAwIEAwUFBAQAAAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRol
JicoKSo0NTY3ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ip
qrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/8QAHwEAAwEBAQEBAQEBAQAAAAAA
AAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSExBhJBUQdhcRMiMoEIFEKRobHBCSMzUvAVYnLR
ChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZaX
mJmaoqOkpaanqKmqsrO0tba3uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEA
PwBv/C4/EX/Plpn/AH6k/wDi69oorxf/AIRz4pf899T/APBqv/xyvQtSxHw2hbz3MvehvqH/AAuPxF/z5aZ/36k/+Lr2
iivF/wDhHPil/wA99T/8Gq//AByi1LEfDaFvPcPehvqH/C4/EX/Plpn/AH6k/wDi69oorxf/AIRz4pf899T/APBqv/xy
i1LEfDaFvPcPehvqf//Z
""")
open(os.path.join(tmp, "p.jpg"), "wb").write(JPEG)
px = bytes(b for i in range(90 * 30) for b in ((20, 40, 160, 255) if i % 7 else (0, 0, 0, 0)))
open(os.path.join(tmp, "p.png"), "wb").write(picture.encode_png(signing.Picture(90, 30, 4, px)))
for name, size in (("p.jpg", (48, 16)), ("p.png", (90, 30))):
    pic = picture.import_file(os.path.join(tmp, name))
    assert (pic.width, pic.height) == size, (name, pic.width, pic.height)
    stored = picture.load(picture.stored_path())
    assert (stored.width, stored.height, stored.data) == (pic.width, pic.height, pic.data), name
    out = signing.sign_bytes(out, c.signer, signing.Placement(0, (300, 600, 280, 60)),
                             "Firmado" if name == "p.png" else "", picture=pic)
sigs = document.analyse(out).signatures
assert len(sigs) == 3 and all(s.intact for s in sigs), sigs
if sys.platform == "win32":
    import platform
    pretty = f"Windows {platform.version()}"
elif sys.platform == "darwin":
    import platform
    pretty = f"macOS {platform.mac_ver()[0]} {platform.machine()}"
else:
    with open("/etc/os-release") as f:
        pretty = f.read().split("PRETTY_NAME=")[1].split("\n")[0]
print("OK on", pretty, "Python", sys.version.split()[0])