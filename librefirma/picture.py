"""The optional picture in the signature mark: a scanned handwritten
signature, a company logo, a seal...

The chosen file is decoded once, turned upright (phone photos carry an EXIF
orientation), shrunk and kept as a PNG in the data folder, so the mark keeps
working if the original is moved or deleted.

That stored copy is written and read here, with zlib, not through an image
library: GdkPixbuf hands decoding to glycin's sandboxed loaders on recent
systems, and those can be missing or unable to start (in a Flatpak without
the portal, say). Only importing a new picture needs a real decoder.
"""

from __future__ import annotations

import os
import struct
import zlib
from array import array
from pathlib import Path

import gi

gi.require_version("Gdk", "4.0")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import Gdk, GdkPixbuf, GLib  # noqa: E402

from .settings import data_dir  # noqa: E402
from .signing import Picture  # noqa: E402

# Longest side kept, in pixels: over 400 dpi across a 3-inch wide mark.
MAX_SIDE = 1200
FILE_NAME = "signature-picture.png"
MIME_TYPES = ["image/png", "image/jpeg", "image/tiff", "image/bmp", "image/gif", "image/webp"]
SUFFIXES = ["png", "jpg", "jpeg", "tif", "tiff", "bmp", "gif", "webp"]
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


class PictureError(Exception):
    pass


def stored_path() -> Path:
    return data_dir() / FILE_NAME


def import_file(src: str | Path) -> Picture:
    """Decode an image and keep it in the data folder as the signature picture."""
    pic = _decode(str(src))
    dest = stored_path()
    tmp = dest.with_suffix(".tmp")
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_bytes(encode_png(pic))
        os.replace(tmp, dest)
    except OSError as e:
        tmp.unlink(missing_ok=True)
        raise PictureError(f"Couldn't save the picture: {e.strerror or e}") from e
    return pic


def remove():
    stored_path().unlink(missing_ok=True)


def load(path: str | Path) -> Picture:
    """Read the stored picture (or, failing that, decode any image file)."""
    try:
        pic = decode_png(Path(path).read_bytes())
    except OSError as e:
        raise PictureError(e.strerror or str(e)) from e
    return pic if pic is not None else _decode(str(path))


# ---- our own PNGs: 8-bit RGB/RGBA, unfiltered ------------------------------

def encode_png(pic: Picture) -> bytes:
    row = pic.width * pic.channels
    raw = b"".join(b"\0" + pic.data[y * row:(y + 1) * row] for y in range(pic.height))

    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

    color = 6 if pic.channels == 4 else 2
    ihdr = struct.pack(">IIBBBBB", pic.width, pic.height, 8, color, 0, 0, 0)
    return (_PNG_SIGNATURE + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw, 9))
            + chunk(b"IEND", b""))


def decode_png(blob: bytes) -> Picture | None:
    """Decode a PNG written by encode_png; None for any other kind of file."""
    if not blob.startswith(_PNG_SIGNATURE):
        return None
    pos, ihdr, idat = 8, None, []
    try:
        while pos + 8 <= len(blob):
            (n,) = struct.unpack(">I", blob[pos:pos + 4])
            kind, body = blob[pos + 4:pos + 8], blob[pos + 8:pos + 8 + n]
            pos += 12 + n
            if kind == b"IHDR":
                ihdr = struct.unpack(">IIBBBBB", body)
            elif kind == b"IDAT":
                idat.append(body)
            elif kind == b"IEND":
                break
        if ihdr is None:
            return None
        w, h, depth, color, _, _, interlace = ihdr
        if depth != 8 or color not in (2, 6) or interlace or not w or not h:
            return None
        channels = 4 if color == 6 else 3
        row = w * channels
        raw = zlib.decompress(b"".join(idat))
    except (struct.error, zlib.error):
        return None
    if len(raw) != h * (row + 1) or any(raw[y * (row + 1)] for y in range(h)):
        return None  # filtered rows: not one of ours
    data = b"".join(raw[y * (row + 1) + 1:(y + 1) * (row + 1)] for y in range(h))
    return Picture(w, h, channels, data)


# ---- decoding what the user picks ------------------------------------------

def _decode(path: str) -> Picture:
    try:
        return _decode_pixbuf(path)
    except GLib.Error as e:
        first = e.message
    try:  # GTK's own PNG/JPEG/TIFF loaders, in-process
        return _decode_texture(path)
    except (GLib.Error, AttributeError, TypeError):
        pass
    raise PictureError(first or "This file isn't a picture LibreFirma can read.")


def _decode_pixbuf(path: str) -> Picture:
    fmt, w, h = GdkPixbuf.Pixbuf.get_file_info(path)
    if fmt is not None and max(w, h) > MAX_SIDE:  # decode straight to the smaller size
        pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(path, MAX_SIDE, MAX_SIDE, True)
    else:
        pixbuf = GdkPixbuf.Pixbuf.new_from_file(path)
    pixbuf = pixbuf.apply_embedded_orientation() or pixbuf
    if pixbuf.get_bits_per_sample() != 8 or pixbuf.get_n_channels() not in (3, 4):
        raise GLib.Error("Unsupported picture format")
    w, h, n = pixbuf.get_width(), pixbuf.get_height(), pixbuf.get_n_channels()
    stride, row = pixbuf.get_rowstride(), w * n
    pixels = pixbuf.get_pixels()
    if stride == row:
        data = bytes(pixels[: row * h])
    else:  # drop the padding at the end of each row
        data = b"".join(pixels[y * stride: y * stride + row] for y in range(h))
    return Picture(w, h, n, data)


def _decode_texture(path: str) -> Picture:
    texture = Gdk.Texture.new_from_filename(path)
    w, h = texture.get_width(), texture.get_height()
    downloader = Gdk.TextureDownloader.new(texture)
    downloader.set_format(Gdk.MemoryFormat.R8G8B8A8)
    gbytes, stride = downloader.download_bytes()
    pixels = gbytes.get_data()
    row = w * 4
    data = b"".join(pixels[y * stride: y * stride + row] for y in range(h))
    if max(w, h) > MAX_SIDE:
        w, h, data = _shrink(w, h, data)
    return Picture(w, h, 4, data)


def _shrink(w: int, h: int, data: bytes) -> tuple[int, int, bytes]:
    """Nearest-neighbour downscale of RGBA pixels to MAX_SIDE (fallback path only)."""
    k = MAX_SIDE / max(w, h)
    nw, nh = max(1, round(w * k)), max(1, round(h * k))
    px = array("I")
    px.frombytes(data)
    xs = [min(w - 1, int((x + 0.5) * w / nw)) for x in range(nw)]
    out = array("I")
    for y in range(nh):
        sy = min(h - 1, int((y + 0.5) * h / nh))
        line = px[sy * w:(sy + 1) * w]
        out.extend(line[x] for x in xs)
    return nw, nh, out.tobytes()
