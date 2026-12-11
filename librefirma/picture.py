"""The optional picture in the signature mark: a scanned handwritten
signature, a company logo, a seal...

The chosen file is decoded once, turned upright (phone photos carry an EXIF
orientation), shrunk and kept as a PNG in the data folder, so the mark keeps
working if the original is moved or deleted.
"""

from __future__ import annotations

import os
from pathlib import Path

import gi

gi.require_version("GdkPixbuf", "2.0")
from gi.repository import GdkPixbuf, GLib  # noqa: E402

from .settings import data_dir  # noqa: E402
from .signing import Picture  # noqa: E402

# Longest side kept, in pixels: over 400 dpi across a 3-inch wide mark.
MAX_SIDE = 1200
FILE_NAME = "signature-picture.png"
MIME_TYPES = ["image/png", "image/jpeg", "image/tiff", "image/bmp", "image/gif", "image/webp"]
SUFFIXES = ["png", "jpg", "jpeg", "tif", "tiff", "bmp", "gif", "webp"]


class PictureError(Exception):
    pass


def stored_path() -> Path:
    return data_dir() / FILE_NAME


def import_file(src: str | Path) -> Path:
    """Copy an image into the data folder as the signature picture."""
    src = str(src)
    try:
        fmt, w, h = GdkPixbuf.Pixbuf.get_file_info(src)
        if fmt is None:
            raise PictureError("This file isn't a picture LibreFirma can read.")
        if max(w, h) > MAX_SIDE:  # decode straight to the smaller size
            pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(src, MAX_SIDE, MAX_SIDE, True)
        else:
            pixbuf = GdkPixbuf.Pixbuf.new_from_file(src)
    except GLib.Error as e:
        raise PictureError(e.message) from e
    pixbuf = pixbuf.apply_embedded_orientation() or pixbuf

    dest = stored_path()
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".tmp")
    try:
        pixbuf.savev(str(tmp), "png", [], [])
        os.replace(tmp, dest)
    except (GLib.Error, OSError) as e:
        tmp.unlink(missing_ok=True)
        raise PictureError(getattr(e, "message", None) or str(e)) from e
    return dest


def remove():
    stored_path().unlink(missing_ok=True)


def load(path: str | Path) -> Picture:
    """Decode a picture file into tightly packed 8-bit RGB(A) rows."""
    try:
        pixbuf = GdkPixbuf.Pixbuf.new_from_file(str(path))
    except GLib.Error as e:
        raise PictureError(e.message) from e
    if pixbuf.get_bits_per_sample() != 8:
        raise PictureError("Unsupported picture format")
    w, h = pixbuf.get_width(), pixbuf.get_height()
    n = pixbuf.get_n_channels()
    stride = pixbuf.get_rowstride()
    pixels = pixbuf.get_pixels()
    row = w * n
    if stride == row:
        data = bytes(pixels[: row * h])
    else:  # drop the padding at the end of each row
        data = b"".join(pixels[y * stride: y * stride + row] for y in range(h))
    return Picture(w, h, n, data)
