"""Applying a visible PAdES signature to a PDF with pyHanko."""

from __future__ import annotations

import io
import logging
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from datetime import datetime
from functools import lru_cache
from pathlib import Path

# Font subsetting reports every table it drops ("MERG NOT subset").
logging.getLogger("fontTools").setLevel(logging.ERROR)

DEFAULT_TEMPLATE = "Digitally signed by {name}\non {date}"

DATE_FORMATS = [
    ("%d/%m/%Y", "30/11/2026"),
    ("%d/%m/%Y %H:%M", "30/11/2026 14:05"),
    ("%Y-%m-%d", "2026-11-30"),
    ("%d %b %Y", "30 Nov 2026"),
]

# Layout constants shared with the on-screen preview so they match.
STAMP_MARGIN = 5.0  # pt, padding between the border and the text
STAMP_BORDER = 0.8  # pt
STAMP_FONT_SIZE = 10
STAMP_LEADING = 1.25  # line height as a multiple of the font size
STAMP_INK = (0.13, 0.15, 0.20)
PICTURE_SHARE = 0.4  # widest the picture may get beside text, of the inner width


class SigningError(Exception):
    pass


@dataclass
class Placement:
    """Where the signature goes, in PDF points.

    `rect` is (x, y, width, height) measured from the top-left corner of the
    page as it is displayed (crop box, rotation applied), which is what the
    viewer works with. `to_pdf_box` converts it to PDF user space.
    """

    page_index: int
    rect: tuple[float, float, float, float]
    field_name: str | None = None  # an existing, empty signature field


@dataclass(frozen=True, eq=False)
class Picture:
    """A decoded picture for the mark: 8-bit rows, RGB or RGBA, no padding."""

    width: int
    height: int
    channels: int  # 3 or 4
    data: bytes

    def split(self) -> tuple[bytes, bytes | None]:
        """RGB samples and, if any pixel is see-through, the alpha samples."""
        if self.channels == 3:
            return bytes(self.data), None
        px = self.data
        rgb = bytearray(self.width * self.height * 3)
        rgb[0::3], rgb[1::3], rgb[2::3] = px[0::4], px[1::4], px[2::4]
        alpha = bytes(px[3::4])
        if alpha.count(255) == len(alpha):
            alpha = None
        return bytes(rgb), alpha


def picture_layout(width: float, height: float, picture: Picture | None, has_text: bool):
    """Where the picture and the text go in a mark of `width` x `height` pt.

    Returns ((x, y, w, h) of the picture from the top-left corner, or None,
    and the left edge of the text). With text the picture sits on the left at
    full inner height, at most PICTURE_SHARE of the width; alone it is
    centred. Shared by the PDF appearance and the on-screen preview.
    """
    m = STAMP_MARGIN
    inner_w, inner_h = width - 2 * m, height - 2 * m
    if picture is None or inner_w <= 0 or inner_h <= 0:
        return None, m
    aspect = picture.width / picture.height
    if has_text:
        area_w, area_h = min(inner_h * aspect, inner_w * PICTURE_SHARE), inner_h
    else:
        area_w, area_h = inner_w, inner_h
    k = min(area_w / picture.width, area_h / picture.height)
    w, h = picture.width * k, picture.height * k
    x = m if has_text else m + (inner_w - w) / 2
    y = m + (inner_h - h) / 2
    return (x, y, w, h), (x + w + m if has_text else m)


def _image_xobject(writer, picture: Picture):
    """The picture as a PDF image (Flate-compressed RGB, alpha as /SMask)."""
    from pyhanko.pdf_utils import generic
    from pyhanko.pdf_utils.generic import pdf_name

    rgb, alpha = picture.split()

    def image(data, colorspace):
        stream = generic.StreamObject(generic.DictionaryObject({
            pdf_name("/Type"): pdf_name("/XObject"),
            pdf_name("/Subtype"): pdf_name("/Image"),
            pdf_name("/Width"): generic.NumberObject(picture.width),
            pdf_name("/Height"): generic.NumberObject(picture.height),
            pdf_name("/ColorSpace"): pdf_name(colorspace),
            pdf_name("/BitsPerComponent"): generic.NumberObject(8),
            pdf_name("/Interpolate"): generic.BooleanObject(True),
        }), stream_data=data)
        stream.compress()
        return stream

    img = image(rgb, "/DeviceRGB")
    if alpha is not None:
        img[pdf_name("/SMask")] = writer.add_object(image(alpha, "/DeviceGray"))
    return writer.add_object(img)


def resolve_text(template: str, name: str, date_format: str, when: datetime | None = None) -> str:
    when = when or datetime.now()
    return template.replace("{name}", name).replace("{date}", when.strftime(date_format))


# Windows: fonts every version since Vista has, best first.
_WINDOWS_FONTS = (("segoeui.ttf", "Segoe UI"), ("arial.ttf", "Arial"), ("tahoma.ttf", "Tahoma"))


# macOS: single-face TrueType files (pyHanko can't embed from .ttc collections).
_MAC_FONTS = (
    ("/System/Library/Fonts/Supplemental/Arial.ttf", "Arial"),
    ("/Library/Fonts/Arial.ttf", "Arial"),
    ("/System/Library/Fonts/Supplemental/Verdana.ttf", "Verdana"),
    ("/System/Library/Fonts/Supplemental/Tahoma.ttf", "Tahoma"),
)


def _windows_font() -> tuple[str, str] | None:
    folder = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")
    for file, family in _WINDOWS_FONTS:
        path = os.path.join(folder, file)
        if os.path.exists(path):
            return path, family
    return None


def _system_font() -> tuple[str, str] | None:
    """Windows and macOS: a known font file and its family name."""
    if sys.platform == "win32":
        return _windows_font()
    for path, family in _MAC_FONTS:
        if os.path.exists(path):
            return path, family
    return None


@lru_cache(maxsize=1)
def find_font() -> str | None:
    """Locate a TrueType sans font with good Latin coverage, via fontconfig."""
    if sys.platform in ("win32", "darwin"):
        found = _system_font()
        return found[0] if found else None
    for family in ("Noto Sans", "DejaVu Sans", "Liberation Sans", "Cantarell", "sans-serif"):
        try:
            out = subprocess.run(
                ["fc-match", "-f", "%{file}", f"{family}:style=Regular"],
                capture_output=True, text=True, timeout=3,
            ).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            return None
        if out.lower().endswith((".ttf", ".otf")) and os.path.exists(out):
            return out
    return None


def font_family() -> str:
    """Family name matching find_font(), for the preview renderer."""
    if sys.platform in ("win32", "darwin"):
        found = _system_font()
        return found[1] if found else "Sans"
    path = find_font() or ""
    for fam in ("Noto Sans", "DejaVu Sans", "Liberation Sans", "Cantarell"):
        if fam.replace(" ", "") in path.replace(" ", ""):
            return fam
    return "Sans"


def from_pdf_box(cropbox, rotation: int, box) -> tuple[float, float, float, float]:
    """Inverse of to_pdf_box: PDF (x1, y1, x2, y2) to displayed (u, v, w, h)."""
    left, bottom, right, top = cropbox
    x1, y1, x2, y2 = box

    def point(x, y):
        r = rotation % 360
        if r == 90:
            return y - bottom, x - left
        if r == 180:
            return right - x, y - bottom
        if r == 270:
            return top - y, right - x
        return x - left, top - y

    (au, av), (bu, bv) = point(x1, y1), point(x2, y2)
    u, v = min(au, bu), min(av, bv)
    return u, v, abs(bu - au), abs(bv - av)


def to_pdf_box(cropbox, rotation: int, rect) -> tuple[float, float, float, float]:
    """Map a displayed-page rectangle to a PDF user-space box (x1, y1, x2, y2)."""
    left, bottom, right, top = cropbox
    u, v, w, h = rect

    def point(pu, pv):
        r = rotation % 360
        if r == 90:
            return left + pv, bottom + pu
        if r == 180:
            return right - pu, bottom + pv
        if r == 270:
            return right - pv, top - pu
        return left + pu, top - pv

    (ax, ay), (bx, by) = point(u, v), point(u + w, v + h)
    return (round(min(ax, bx), 2), round(min(ay, by), 2),
            round(max(ax, bx), 2), round(max(ay, by), 2))


def _rotated_style_class():
    """A TextStampStyle that keeps the text upright on pages with /Rotate.

    The widget rectangle lives in unrotated page space, so on a page shown
    rotated by 90 degrees the stamp would be drawn sideways. We lay the text out
    in the displayed orientation and give the appearance stream a /Matrix that
    turns it back; viewers then fit the rotated BBox into the widget /Rect.

    It also draws the optional picture, left of the text (see picture_layout).
    """
    from dataclasses import dataclass

    from pyhanko.pdf_utils import generic, layout
    from pyhanko.pdf_utils.content import ResourceType
    from pyhanko.pdf_utils.generic import pdf_name
    from pyhanko.pdf_utils.layout import BoxConstraints
    from pyhanko.stamp import TextStampStyle
    from pyhanko.stamp.text import TextStamp

    matrices = {90: (0, 1, -1, 0), 180: (-1, 0, 0, -1), 270: (0, -1, 1, 0)}

    class _RotatedTextStamp(TextStamp):
        def _layout(self):
            return picture_layout(self.box.width, self.box.height,
                                  self.style.picture, self.style.has_text)

        def _inner_content_layout_rule(self):
            rule = super()._inner_content_layout_rule()
            _, left = self._layout()
            m = STAMP_MARGIN
            return layout.SimpleBoxLayoutRule(
                x_align=rule.x_align, y_align=rule.y_align,
                margins=layout.Margins(left=left, right=m, top=m, bottom=m),
                inner_content_scaling=rule.inner_content_scaling,
            )

        def _render_inner_content(self):
            commands = []
            rect, _ = self._layout()
            if rect is not None:
                x, y, w, h = rect
                self.set_resource(category=ResourceType.XOBJECT, name=pdf_name("/LFPicture"),
                                  value=_image_xobject(self.writer, self.style.picture))
                commands.append(b"q %g 0 0 %g %g %g cm /LFPicture Do Q"
                                % (w, h, x, self.box.height - y - h))
            if self.style.has_text:
                commands.extend(super()._render_inner_content())
            return commands

        def as_form_xobject(self):
            xobj = super().as_form_xobject()
            m = matrices.get(self.style.page_rotation)
            if m:
                xobj["/Matrix"] = generic.ArrayObject(
                    [generic.NumberObject(v) for v in (*m, 0, 0)]
                )
            return xobj

    @dataclass(frozen=True)
    class RotationAwareStampStyle(TextStampStyle):
        page_rotation: int = 0
        picture: Picture | None = None
        has_text: bool = True

        def create_stamp(self, writer, box, text_params):
            if self.page_rotation in (90, 270) and box.width_defined and box.height_defined:
                box = BoxConstraints(width=box.height, height=box.width)
            return _RotatedTextStamp(writer=writer, style=self, box=box, text_params=text_params)

    return RotationAwareStampStyle


def _stamp_style(border: bool, rotation: int = 0, picture: Picture | None = None,
                 has_text: bool = True):
    from pyhanko.pdf_utils import layout
    from pyhanko.pdf_utils.text import TextBoxStyle

    TextStampStyle = _rotated_style_class()

    font_path = find_font()
    font_kwargs = {}
    if font_path:
        from pyhanko.pdf_utils.font.opentype import GlyphAccumulatorFactory
        font_kwargs["font"] = GlyphAccumulatorFactory(font_path, font_size=STAMP_FONT_SIZE)

    text_style = TextBoxStyle(
        font_size=STAMP_FONT_SIZE,
        leading=round(STAMP_FONT_SIZE * STAMP_LEADING),
        text_color=STAMP_INK,
        box_layout_rule=layout.SimpleBoxLayoutRule(
            x_align=layout.AxisAlignment.ALIGN_MIN,
            y_align=layout.AxisAlignment.ALIGN_MID,
            margins=layout.Margins.uniform(0),
        ),
        **font_kwargs,
    )
    return TextStampStyle(
        stamp_text="%(text)s",
        text_box_style=text_style,
        border_width=STAMP_BORDER if border else 0,
        border_color=STAMP_INK if border else None,
        background=None,
        inner_content_layout=layout.SimpleBoxLayoutRule(
            x_align=layout.AxisAlignment.ALIGN_MIN,
            y_align=layout.AxisAlignment.ALIGN_MID,
            margins=layout.Margins.uniform(STAMP_MARGIN),
            inner_content_scaling=layout.InnerScaling.STRETCH_TO_FIT,
        ),
        page_rotation=rotation % 360,
        picture=picture,
        has_text=has_text,
    )


def _free_field_name(writer) -> str:
    from pyhanko.sign.fields import enumerate_sig_fields

    try:
        taken = {name for name, _, _ in enumerate_sig_fields(writer)}
    except Exception:
        taken = set()
    n = 1
    while f"Signature{n}" in taken:
        n += 1
    return f"Signature{n}"


def open_encrypted(writer, password: str | None):
    """Prepare an IncrementalPdfFileWriter for an encrypted file.

    Usually an "owner password" PDF that opens without a password. Updates to
    an encrypted file must reuse its encryption, which pyHanko handles, except
    that it expects the /Encrypt dictionary to be an indirect object; some
    tools (MuPDF, for one) write it inline.
    """
    if not writer.prev.encrypted:
        return
    from pyhanko.pdf_utils import generic
    from pyhanko.pdf_utils.crypt import AuthStatus

    if writer.encrypt(password or "").status == AuthStatus.FAILED:
        raise SigningError("This PDF needs a password to be changed")
    if not isinstance(writer._encrypt, generic.IndirectObject):
        writer._encrypt = writer.add_object(writer._encrypt)


def sign_bytes(
    data: bytes,
    signer,
    placement: Placement,
    text: str,
    *,
    border: bool = True,
    reason: str = "",
    location: str = "",
    signer_name: str = "",
    password: str | None = None,
    picture: Picture | None = None,
) -> bytes:
    """Return `data` with a visible PAdES signature appended as a new revision.

    `picture`, if given, is drawn left of the text (or alone if `text` is blank).
    """
    has_text = bool(text.strip())
    if not has_text and picture is None:
        raise SigningError("The signature needs some text or a picture")
    from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter
    from pyhanko.pdf_utils.misc import PdfError
    from pyhanko.sign import fields, signers
    from pyhanko.sign.general import SigningError as PyHankoSigningError
    import pypdfium2 as pdfium

    doc = pdfium.PdfDocument(data, password=password)
    try:
        page = doc[placement.page_index]
        cropbox = page.get_cropbox()
        rotation = page.get_rotation()
    finally:
        doc.close()

    from . import pdfcompat

    pdfcompat.install()  # before the reader picks a security handler
    out = io.BytesIO()
    try:
        writer = IncrementalPdfFileWriter(io.BytesIO(data), strict=False)
        open_encrypted(writer, password)

        if placement.field_name:
            # Sign into an empty signature field the document already has.
            field_name = placement.field_name
            field_spec = None
        else:
            field_name = _free_field_name(writer)
            field_spec = fields.SigFieldSpec(
                field_name, on_page=placement.page_index,
                box=to_pdf_box(cropbox, rotation, placement.rect),
            )
        meta = signers.PdfSignatureMetadata(
            field_name=field_name,
            md_algorithm="sha256",
            subfilter=fields.SigSeedSubFilter.PADES,
            reason=reason or None,
            location=location or None,
            name=signer_name or None,
        )
        pdf_signer = signers.PdfSigner(
            meta,
            signer=signer,
            stamp_style=_stamp_style(border, rotation, picture, has_text),
            new_field_spec=field_spec,
        )
        pdf_signer.sign_pdf(
            writer,
            output=out,
            # Inserted via "%(text)s", so a literal "%" in the text is safe.
            appearance_text_params={"text": text},
        )
    except SigningError:
        raise
    except (PdfError, PyHankoSigningError, ValueError, KeyError) as e:
        raise SigningError(str(e) or e.__class__.__name__) from e
    return out.getvalue()


def write_atomic(dest: str | Path, data: bytes) -> Path:
    """Write through a temporary file so a failure never leaves a broken PDF,
    and so overwriting the document being edited is safe."""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd, tmp = tempfile.mkstemp(prefix=".librefirma-", suffix=".pdf", dir=dest.parent)
    except PermissionError:
        # Inside a sandbox (Flatpak) a file chosen through the document
        # portal may be the only thing visible in its folder, so no sibling
        # temporary file can be made. Write it in place instead.
        dest.write_bytes(data)
        return dest
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        if dest.exists():
            shutil.copymode(dest, tmp)
        else:  # mkstemp creates 0600; use the normal mode for new files
            umask = os.umask(0)
            os.umask(umask)
            os.chmod(tmp, 0o666 & ~umask)
        os.replace(tmp, dest)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    return dest
