"""Image normalisation for UDF embedding.

The UYAP editor decodes ``imageData`` with ``javax.imageio.ImageIO.read``, which
handles PNG and baseline/progressive RGB or greyscale JPEG. Everything else
(GIF, BMP, TIFF, CMYK JPEG, ...) is re-encoded. Photos stay JPEG to keep the
.udf small; pixel dimensions are capped at 300 dpi of the displayed size.
"""
from __future__ import annotations

import io
from typing import Optional, Tuple

from PIL import Image, ImageOps

Image.MAX_IMAGE_PIXELS = 80_000_000  # refuse decompression bombs

MAX_DPI = 300
JPEG_QUALITY = 90


class ImageError(Exception):
    pass


def prepare_image(
    raw: bytes,
    display_w: float,
    display_h: float,
    crop: Optional[Tuple[float, float, float, float]] = None,
) -> bytes:
    """Return PNG/JPEG bytes ready for ``imageData``.

    ``crop`` is (left, top, right, bottom) as fractions of the source image,
    as given by DrawingML ``a:srcRect``.
    """
    try:
        img = Image.open(io.BytesIO(raw))
        fmt = (img.format or "").upper()
        img.load()
    except Exception as exc:  # unreadable or unsupported (EMF/WMF on non-Windows, ...)
        raise ImageError(str(exc)) from exc

    changed = False
    if fmt == "JPEG" and img.getexif().get(0x0112, 1) != 1:
        img = ImageOps.exif_transpose(img)
        changed = True

    if crop and any(v > 0.0001 for v in crop):
        l, t, r, b = crop
        w, h = img.size
        box = (
            max(0, int(round(w * l))),
            max(0, int(round(h * t))),
            min(w, int(round(w * (1 - r)))),
            min(h, int(round(h * (1 - b)))),
        )
        if box[2] > box[0] and box[3] > box[1]:
            img = img.crop(box)
            changed = True

    max_w = max(1, int(display_w / 72.0 * MAX_DPI)) if display_w > 0 else None
    max_h = max(1, int(display_h / 72.0 * MAX_DPI)) if display_h > 0 else None
    if max_w and max_h:
        scale = min(max_w / img.width, max_h / img.height)
        if scale < 0.95:
            size = (max(1, int(img.width * scale)), max(1, int(img.height * scale)))
            if img.mode in ("P", "1", "LA", "I", "I;16", "F"):
                img = img.convert("RGBA")
            img = img.resize(size, Image.LANCZOS)
            changed = True

    if fmt == "JPEG" and img.mode in ("RGB", "L"):
        if not changed:
            return raw
        return _encode(img, "JPEG")

    if fmt == "JPEG":  # CMYK / YCCK JPEGs cannot be read by ImageIO
        return _encode(img.convert("RGB"), "JPEG")

    if img.mode not in ("RGB", "RGBA", "L", "LA", "P"):
        img = img.convert("RGBA")
    if fmt == "PNG" and not changed:
        return raw
    return _encode(img, "PNG")


def _encode(img: Image.Image, fmt: str) -> bytes:
    out = io.BytesIO()
    if fmt == "JPEG":
        img.save(out, "JPEG", quality=JPEG_QUALITY, optimize=True)
    else:
        img.save(out, "PNG", optimize=True)
    return out.getvalue()


def pixel_size(raw: bytes) -> Optional[Tuple[int, int]]:
    try:
        with Image.open(io.BytesIO(raw)) as img:
            return img.size
    except Exception:
        return None
