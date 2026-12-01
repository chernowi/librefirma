"""Reading what is inside a PDF beyond its pages: existing signatures,
certification (DocMDP), attachments (as in e-Apostilles and portfolios),
XFA forms and AcroForm fields. Also writes filled-in fields and free text.

Everything here works on raw bytes with pyHanko so that changes are appended
as incremental updates, which keeps earlier signatures valid.
"""

from __future__ import annotations

import io
import uuid
from dataclasses import dataclass, field
from datetime import datetime

from . import signing

# AcroForm field flags (PDF 32000-1, 12.7.3.1 and following)
FF_READONLY = 1 << 0
FF_MULTILINE = 1 << 12
FF_PASSWORD = 1 << 13
FF_RADIO = 1 << 15
FF_PUSHBUTTON = 1 << 16
FF_COMBO = 1 << 17
FF_COMB = 1 << 24


class DocumentError(Exception):
    pass


class PasswordRequired(DocumentError):
    pass


@dataclass
class ExistingSignature:
    field_name: str
    signer: str
    issuer: str
    signed_at: datetime | None
    intact: bool | None  # None: could not check
    whole_file: bool
    modified_after: bool  # later revisions changed more than form fields/annotations
    certifying: bool


@dataclass
class Attachment:
    name: str
    description: str
    size: int | None
    data: bytes | None = None


@dataclass
class Widget:
    ref: tuple[int, int]
    page_index: int
    pdf_rect: tuple[float, float, float, float]
    on_state: str | None = None  # checkbox/radio export name, e.g. "/Yes"
    state: str | None = None  # current /AS


@dataclass
class FormField:
    name: str
    kind: str  # text, checkbox, radio, combo, list, signature, button
    flags: int
    value: str  # text value, or a name like "/Yes" / "/Off"
    options: list[tuple[str, str]]  # (export value, display text)
    widgets: list[Widget]
    max_len: int | None = None
    font_size: float = 0  # 0 = auto
    quadding: int = 0
    signed: bool = False

    @property
    def readonly(self) -> bool:
        return bool(self.flags & FF_READONLY)

    @property
    def multiline(self) -> bool:
        return bool(self.flags & FF_MULTILINE)


@dataclass
class DocumentInfo:
    signatures: list[ExistingSignature] = field(default_factory=list)
    attachments: list[Attachment] = field(default_factory=list)
    fields: list[FormField] = field(default_factory=list)
    certification_level: int | None = None  # 1 no changes, 2 forms+signing, 3 + annotations
    is_portfolio: bool = False
    has_xfa: bool = False
    xfa_only: bool = False
    encrypted: bool = False
    error: str | None = None  # pyHanko could not read the file

    @property
    def can_sign(self) -> bool:
        return self.error is None and self.certification_level != 1

    @property
    def can_add_text(self) -> bool:
        return self.can_sign and self.certification_level not in (1, 2)


# ---------------------------------------------------------------------------
# reading


def _reader(data: bytes, password: str | None):
    from pyhanko.pdf_utils.reader import PdfFileReader

    from . import pdfcompat

    pdfcompat.install()
    reader = PdfFileReader(io.BytesIO(data), strict=False)
    if reader.encrypted:
        from pyhanko.pdf_utils.crypt import AuthStatus

        result = reader.decrypt(password or "")
        if result.status == AuthStatus.FAILED:
            raise PasswordRequired("This PDF needs a password")
    return reader


def _get(d, key, default=None):
    """dict.get that also decrypts: in encrypted files pyHanko only decrypts
    values fetched with [] and hands out raw proxies from .get()."""
    try:
        return d[key] if key in d else default
    except (KeyError, TypeError):
        return default


def _text(obj) -> str:
    if obj is None:
        return ""
    try:
        obj = obj.get_object()
    except AttributeError:
        pass
    if isinstance(obj, bytes):
        return obj.decode("latin-1", "replace")
    return str(obj)


def _page_refs(root) -> list:
    pages = []

    def walk(node_ref):
        node = node_ref.get_object()
        if _get(node, "/Type") == "/Pages" or "/Kids" in node:
            for kid in _get(node, "/Kids", []):
                walk(kid)
        else:
            pages.append(node_ref)

    walk(root.raw_get("/Pages"))
    return pages


def _ref_key(ref) -> tuple[int, int]:
    r = getattr(ref, "reference", ref)
    return (r.idnum, r.generation)


def _annot_pages(page_refs) -> dict[tuple[int, int], int]:
    out = {}
    for i, pref in enumerate(page_refs):
        page = pref.get_object()
        annots = _get(page, "/Annots")
        if annots is None:
            continue
        for a in annots.get_object():
            if hasattr(a, "reference") or hasattr(a, "idnum"):
                out[_ref_key(a)] = i
    return out


def _on_state(widget) -> str | None:
    try:
        normal = widget["/AP"]["/N"]
    except KeyError:
        return None
    names = [k for k in normal.keys() if k != "/Off"]
    return names[0] if names else None


def _font_size(da: str) -> float:
    parts = da.split()
    for i, tok in enumerate(parts):
        if tok == "Tf" and i >= 1:
            try:
                return float(parts[i - 1])
            except ValueError:
                return 0
    return 0


def _read_fields(root, annot_pages) -> list[FormField]:
    try:
        acroform = root["/AcroForm"]
        top = acroform["/Fields"]
    except KeyError:
        return []
    default_da = _text(_get(acroform, "/DA"))
    fields: list[FormField] = []
    seen = set()

    def walk(ref, parent_name, inherited, depth=0):
        if depth > 32:
            return
        key = _ref_key(ref)
        if key in seen:
            return
        seen.add(key)
        obj = ref.get_object()
        part = _text(_get(obj, "/T")) if "/T" in obj else ""
        name = f"{parent_name}.{part}" if parent_name and part else (part or parent_name)
        inh = dict(inherited)
        for k in ("/FT", "/Ff", "/V", "/DA", "/Opt", "/MaxLen", "/Q"):
            if k in obj:
                inh[k] = obj[k]
        kids = _get(obj, "/Kids", [])
        field_kids = [k for k in kids if "/T" in k.get_object()]
        if field_kids:
            for k in field_kids:
                walk(k, name, inh, depth + 1)
            return

        widget_refs = list(kids) if kids else [ref]
        widgets = []
        for wref in widget_refs:
            w = wref.get_object()
            if "/Rect" not in w:
                continue
            page = annot_pages.get(_ref_key(wref))
            if page is None:
                continue
            x1, y1, x2, y2 = (float(v) for v in w["/Rect"])
            widgets.append(Widget(
                ref=_ref_key(wref),
                page_index=page,
                pdf_rect=(min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2)),
                on_state=_on_state(w),
                state=str(_get(w, "/AS")) if "/AS" in w else None,
            ))

        ft = str(_get(inh, "/FT", ""))
        ff = int(_get(inh, "/Ff", 0))
        if ft == "/Tx":
            kind = "text"
        elif ft == "/Btn":
            kind = "button" if ff & FF_PUSHBUTTON else ("radio" if ff & FF_RADIO else "checkbox")
        elif ft == "/Ch":
            kind = "combo" if ff & FF_COMBO else "list"
        elif ft == "/Sig":
            kind = "signature"
        else:
            return

        raw_v = _get(inh, "/V")
        signed = kind == "signature" and raw_v is not None
        if kind in ("checkbox", "radio"):
            value = str(raw_v.get_object()) if raw_v is not None else "/Off"
        elif kind == "signature":
            value = ""
        elif raw_v is not None:
            v = raw_v.get_object()
            value = _text(v[0]) if isinstance(v, list) and v else _text(v)
        else:
            value = ""

        options = []
        for opt in _get(inh, "/Opt", []) or []:
            opt = opt.get_object() if hasattr(opt, "get_object") else opt
            if isinstance(opt, list) and len(opt) >= 2:
                options.append((_text(opt[0]), _text(opt[1])))
            else:
                options.append((_text(opt), _text(opt)))

        da = _text(_get(inh, "/DA")) or default_da
        fields.append(FormField(
            name=name,
            kind=kind,
            flags=ff,
            value=value,
            options=options,
            widgets=widgets,
            max_len=int(inh["/MaxLen"]) if "/MaxLen" in inh else None,
            font_size=_font_size(da),
            quadding=int(_get(inh, "/Q", 0)),
            signed=signed,
        ))

    for ref in top:
        walk(ref, "", {})
    return fields


def _read_attachments(root, page_refs) -> list[Attachment]:
    out: list[Attachment] = []

    def from_filespec(spec):
        spec = spec.get_object()
        name = _text(_get(spec, "/UF") or _get(spec, "/F") or "attachment")
        desc = _text(_get(spec, "/Desc"))
        data = None
        try:
            stream = _get(spec["/EF"], "/UF") or spec["/EF"]["/F"]
            data = stream.get_object().data
        except (KeyError, TypeError, AttributeError):
            pass
        except Exception:
            data = None
        out.append(Attachment(name=name, description=desc,
                              size=len(data) if data is not None else None, data=data))

    def walk_names(node, depth=0):
        if depth > 32:
            return
        node = node.get_object()
        names = _get(node, "/Names", [])
        for i in range(1, len(names), 2):
            from_filespec(names[i])
        for kid in _get(node, "/Kids", []):
            walk_names(kid, depth + 1)

    try:
        walk_names(root["/Names"]["/EmbeddedFiles"])
    except KeyError:
        pass

    for pref in page_refs:
        annots = _get(pref.get_object(), "/Annots")
        if annots is None:
            continue
        for a in annots.get_object():
            a = a.get_object()
            if _get(a, "/Subtype") == "/FileAttachment" and "/FS" in a:
                from_filespec(a["/FS"])
    return out


def _read_signatures(reader) -> list[ExistingSignature]:
    from cryptography import x509 as cx509
    from pyhanko.sign.validation import validate_pdf_signature
    from pyhanko_certvalidator import ValidationContext

    from . import certs

    out = []
    for sig in reader.embedded_signatures:
        try:
            cert = cx509.load_der_x509_certificate(sig.signer_cert.dump())
            signer, issuer = certs.holder_name(cert), certs.issuer_name(cert)
        except Exception:
            signer, issuer = "Unknown signer", ""
        intact = None
        whole = False
        modified = False
        try:
            vc = ValidationContext(trust_roots=[], allow_fetching=False)
            status = validate_pdf_signature(sig, vc)
            intact = bool(status.intact and status.valid)
            whole = status.coverage.name == "ENTIRE_FILE"
            level = getattr(status, "modification_level", None)
            modified = level is not None and level.name not in ("NONE", "LTA_UPDATES", "FORM_FILLING", "ANNOTATIONS")
        except Exception:
            pass
        try:
            when = sig.self_reported_timestamp
        except Exception:
            when = None
        try:
            certifying = _get(sig.sig_object, "/Reference") is not None and any(
                _get(r.get_object(), "/TransformMethod") == "/DocMDP"
                for r in sig.sig_object["/Reference"]
            )
        except Exception:
            certifying = False
        out.append(ExistingSignature(
            field_name=sig.field_name or "", signer=signer, issuer=issuer, signed_at=when,
            intact=intact, whole_file=whole, modified_after=modified, certifying=certifying,
        ))
    return out


def _quiet_logs():
    import logging

    for name in ("pyhanko", "pyhanko_certvalidator"):
        logging.getLogger(name).setLevel(logging.CRITICAL)


def analyse(data: bytes, password: str | None = None) -> DocumentInfo:
    """Collect everything LibreFirma needs to know about a PDF. Never raises
    for a malformed file; puts the problem in DocumentInfo.error instead
    (except PasswordRequired)."""
    _quiet_logs()
    info = DocumentInfo()
    try:
        reader = _reader(data, password)
    except PasswordRequired:
        raise
    except Exception as e:
        info.error = f"{e.__class__.__name__}: {e}"
        return info

    info.encrypted = bool(reader.encrypted)
    root = reader.root
    try:
        page_refs = _page_refs(root)
        annot_pages = _annot_pages(page_refs)
    except Exception as e:
        info.error = f"Could not read the page tree: {e}"
        return info

    info.is_portfolio = "/Collection" in root
    try:
        acroform = root["/AcroForm"]
        info.has_xfa = "/XFA" in acroform
        info.xfa_only = info.has_xfa and not _get(acroform, "/Fields")
    except KeyError:
        pass
    if _get(root, "/NeedsRendering"):
        info.xfa_only = True

    for name, fn in (("fields", lambda: _read_fields(root, annot_pages)),
                     ("attachments", lambda: _read_attachments(root, page_refs)),
                     ("signatures", lambda: _read_signatures(reader))):
        try:
            setattr(info, name, fn())
        except Exception:
            pass

    try:
        from pyhanko.sign.validation import read_certification_data

        cert_data = read_certification_data(reader)
        if cert_data is not None:
            info.certification_level = int(cert_data.permission.value)
    except Exception:
        pass
    return info


# ---------------------------------------------------------------------------
# writing


@dataclass
class FreeText:
    page_index: int
    rect: tuple[float, float, float, float]  # display coordinates, points
    text: str
    size: float


def _field_style(font_size: float, quadding: int, multiline: bool):
    from pyhanko.pdf_utils import layout
    from pyhanko.pdf_utils.text import TextBoxStyle

    x_align = {1: layout.AxisAlignment.ALIGN_MID, 2: layout.AxisAlignment.ALIGN_MAX}.get(
        quadding, layout.AxisAlignment.ALIGN_MIN)
    kwargs = {}
    font_path = signing.find_font()
    size = max(4, round(font_size))
    if font_path:
        from pyhanko.pdf_utils.font.opentype import GlyphAccumulatorFactory

        kwargs["font"] = GlyphAccumulatorFactory(font_path, font_size=size)
    return TextBoxStyle(
        font_size=size,
        leading=round(size * 1.2),
        text_color=(0, 0, 0),
        box_layout_rule=layout.SimpleBoxLayoutRule(
            x_align=x_align,
            y_align=layout.AxisAlignment.ALIGN_MAX if multiline else layout.AxisAlignment.ALIGN_MID,
            margins=layout.Margins.uniform(2),
            inner_content_scaling=layout.InnerScaling.SHRINK_TO_FIT,
        ),
        **kwargs,
    )


def _text_appearance(writer, text: str, width: float, height: float,
                     font_size: float, quadding: int = 0, multiline: bool = False,
                     rotation: int = 0):
    from pyhanko.pdf_utils import generic
    from pyhanko.pdf_utils.layout import BoxConstraints
    from pyhanko.pdf_utils.text import TextBox

    if rotation in (90, 270):
        width, height = height, width
    if not font_size:
        font_size = 10 if multiline else min(12, max(6, (height - 4) * 0.72))
    tb = TextBox(_field_style(font_size, quadding, multiline), writer=writer,
                 box=BoxConstraints(width=max(width, 1), height=max(height, 1)))
    tb.content = text
    xobj = tb.as_form_xobject()
    m = {90: (0, 1, -1, 0), 180: (-1, 0, 0, -1), 270: (0, -1, 1, 0)}.get(rotation)
    if m:
        xobj["/Matrix"] = generic.ArrayObject([generic.NumberObject(v) for v in (*m, 0, 0)])
    return writer.add_object(xobj)


def apply_edits(
    data: bytes,
    values: dict[str, str],
    texts: list[FreeText],
    pages: list[tuple[tuple[float, float, float, float], int]],
    password: str | None = None,
) -> bytes:
    """Write field values and free text as one incremental update.

    `pages` gives (cropbox, rotation) per page, as reported by pdfium.
    """
    from pyhanko.pdf_utils import generic
    from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter

    if not values and not texts:
        return data

    from . import pdfcompat

    pdfcompat.install()  # before the reader picks a security handler
    w = IncrementalPdfFileWriter(io.BytesIO(data), strict=False)
    signing.open_encrypted(w, password)
    root = w.root
    page_refs = _page_refs(root)
    annot_pages = _annot_pages(page_refs)
    fields = {f.name: f for f in _read_fields(root, annot_pages)} if values else {}

    def deref(key):
        return generic.Reference(key[0], key[1], w.prev)

    def field_ref_for(field: FormField):
        # The value lives on the terminal field: the widget itself when merged,
        # otherwise the widgets' common parent.
        wref = deref(field.widgets[0].ref)
        widget = wref.get_object()
        if "/T" in widget or "/Parent" not in widget:
            return wref
        return widget.raw_get("/Parent")

    for name, value in values.items():
        f = fields.get(name)
        if f is None or not f.widgets or f.readonly or f.kind in ("signature", "button"):
            continue
        fref = field_ref_for(f)
        fobj = fref.get_object()
        if f.kind in ("checkbox", "radio"):
            fobj["/V"] = generic.NameObject(value)
            w.update_container(fobj)
            for wd in f.widgets:
                wref = deref(wd.ref)
                wobj = wref.get_object()
                wobj["/AS"] = generic.NameObject(value if wd.on_state == value else "/Off")
                w.update_container(wobj)
            continue

        fobj["/V"] = generic.TextStringObject(value)
        w.update_container(fobj)
        shown = value
        if f.kind in ("combo", "list"):
            shown = next((disp for exp, disp in f.options if exp == value), value)
        if f.flags & FF_PASSWORD:
            shown = "•" * len(value)
        for wd in f.widgets:
            wref = deref(wd.ref)
            wobj = wref.get_object()
            x1, y1, x2, y2 = wd.pdf_rect
            rotation = 0
            try:
                rotation = int(_get(wobj["/MK"], "/R", 0)) % 360
            except (KeyError, TypeError, AttributeError):
                pass
            ap = _text_appearance(w, shown, x2 - x1, y2 - y1, f.font_size, f.quadding,
                                  f.multiline, rotation)
            wobj["/AP"] = generic.DictionaryObject({generic.NameObject("/N"): ap})
            w.update_container(wobj)

    for item in texts:
        if not item.text.strip():
            continue
        cropbox, rotation = pages[item.page_index]
        box = signing.to_pdf_box(cropbox, rotation, item.rect)
        u, v, bw, bh = item.rect
        ap = _text_appearance(w, item.text, box[2] - box[0], box[3] - box[1], item.size,
                              multiline="\n" in item.text, rotation=rotation % 360)
        annot = generic.DictionaryObject({
            generic.NameObject("/Type"): generic.NameObject("/Annot"),
            generic.NameObject("/Subtype"): generic.NameObject("/FreeText"),
            generic.NameObject("/Rect"): generic.ArrayObject([generic.FloatObject(c) for c in box]),
            generic.NameObject("/Contents"): generic.TextStringObject(item.text),
            generic.NameObject("/DA"): generic.TextStringObject(f"/Helv {item.size:g} Tf 0 g"),
            generic.NameObject("/F"): generic.NumberObject(4),
            generic.NameObject("/NM"): generic.TextStringObject(f"librefirma-{uuid.uuid4()}"),
            generic.NameObject("/M"): generic.TextStringObject(
                datetime.now().astimezone().strftime("D:%Y%m%d%H%M%S")),
            generic.NameObject("/Border"): generic.ArrayObject(
                [generic.NumberObject(0)] * 3),
            generic.NameObject("/AP"): generic.DictionaryObject({generic.NameObject("/N"): ap}),
            generic.NameObject("/P"): page_refs[item.page_index],
        })
        if rotation % 360:
            annot[generic.NameObject("/Rotate")] = generic.NumberObject(rotation % 360)
        annot_ref = w.add_object(annot)

        page_ref = page_refs[item.page_index]
        page = page_ref.get_object()
        annots = page.raw_get("/Annots") if "/Annots" in page else None
        if isinstance(annots, generic.IndirectObject):
            arr = annots.get_object()
            arr.append(annot_ref)
            w.mark_update(annots)
        elif annots is not None:
            annots.append(annot_ref)
            w.update_container(page)
        else:
            page[generic.NameObject("/Annots")] = generic.ArrayObject([annot_ref])
            w.update_container(page)

    out = io.BytesIO()
    w.write(out)
    return out.getvalue()
