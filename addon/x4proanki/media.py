"""Card images for the reader: shrunk to small grayscale PNGs that the
reader's PNG decoder draws (it has no BMP decoder), each with a pixel cache
(.pxc) holding the black and white dots the reader shows, so it draws them as
they are instead of decoding the PNG."""

from __future__ import annotations

import contextlib
import hashlib
import html as htmlmod
import os
import struct

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QBrush, QColor, QFont, QImage, QPainter, QPen, QPolygonF

from . import fontgen

# Images are at most the device's card text width (fmt.DEVICES "width", passed
# to MediaWriter): an image that wide is drawn as is, so its .pxc below is used
# without decoding.
# Leaves room for the question above it on the answer page (a card page of the
# default theme is 586 px high); the user found page-high images awkward (X4ProAnki 1.3.1).
MAX_IMAGE_H = 400
# Grayscale curve for e-ink: near-white paper becomes white, and the faint
# anti-aliased strokes of small screenshot text get darker.
_INK_LUT = bytes(255 if v >= 236 else round(255 * (v / 236) ** 1.6) for v in range(256))
CONVERT_VERSION = 5  # part of the cache key: bump when the conversion changes
BUCKET = 2  # an image is in the subfolder named by this many first characters of its name (256 subfolders)
# How the reader turns gray into the black and white dots of a card page: a 4x4
# ordered dither to 4 levels (firmware lib/Epub/Epub/converters/DitherUtils.h,
# applyBayerDither4Level), then, drawing in black and white, a 2x2 pattern for the
# two middle levels (DirectPixelWriter.h writePixel, ditherBw). Levels 0 and 3
# are drawn as they are, so a .pxc holding only those is what the screen shows.
_BAYER4 = ((0, 8, 2, 10), (12, 4, 14, 6), (3, 11, 1, 9), (15, 7, 13, 5))
_BAYER2 = (0, 2, 3, 1)


def _dot(gray: int, x: int, y: int) -> int:
    """The dot the reader shows for `gray` at (x, y): 0 black, 3 white."""
    v = gray + (_BAYER4[y & 3][x & 3] - 8) * 5
    level = 0 if v < 64 else 1 if v < 128 else 2 if v < 192 else 3
    t = _BAYER2[((y & 1) << 1) | (x & 1)]
    return 0 if level == 0 or (level == 1 and t < 3) or (level == 2 and t < 1) else 3


# For row phase y & 3 and pixel x & 3 (its place in the .pxc byte): gray -> dot
# already shifted into that place, to lay out a row with bytes.translate.
_DOT_TABLES = tuple(tuple(bytes(_dot(g, x, y) << (6 - 2 * x) for g in range(256)) for x in range(4))
                    for y in range(4))
# Image occlusion masks in gray levels the panel keeps apart (Anki's red and
# yellow both turn light gray): (fill, border width in output px).
OCCLUSION_STYLE = {"active": ("#606060", 3), "inactive": ("#d0d0d0", 2), "highlight": (None, 4)}


def source_hash(media_dir: str, name: str) -> str | None:
    """SHA-1 of a media file's content, None when it is missing."""
    h = hashlib.sha1()
    try:
        with open(os.path.join(media_dir, name), "rb") as f:
            for chunk in iter(lambda: f.read(1 << 16), b""):
                h.update(chunk)
    except OSError:
        return None
    return h.hexdigest()


def _gray_bytes(img) -> bytes:
    """The pixels of a Grayscale8 image, rows padded to bytesPerLine()."""
    return bytes(img.constBits().asarray(img.sizeInBytes()))


class MediaWriter:
    def __init__(self, media_dir: str, out_dir: str, max_w: int):
        self.media_dir = media_dir
        self.max_w = max_w
        self.out_dir = out_dir
        self.cache: dict[str, str | None] = {}
        self.bytes_written = 0
        self.missing = 0
        self.occlusions: dict[str, tuple[str, tuple]] = {}
        # Media file -> source_hash() as converted (None: missing), for exporter.export_needed.
        self.sources: dict[str, str | None] = {}
        os.makedirs(out_dir, exist_ok=True)
        fontgen.ensure_app()  # QPainter needs an application object outside Anki

    def occlusion(self, name: str, shapes: tuple) -> str:
        """Placeholder image name for media file `name` with occlusion masks drawn on;
        convert() resolves it. shapes: (role, attrs) pairs, role in OCCLUSION_STYLE."""
        key = "occlusion:" + hashlib.sha1(repr((name, shapes)).encode()).hexdigest()[:16]
        self.occlusions[key] = (name, shapes)
        return key

    def convert(self, name: str, width: int | None = None, height: int | None = None) -> str | None:
        """Media file name (+ the size the card asks for) -> output PNG name ("<2 hex>/<16
        hex>.png", relative to the deck's folder), or None."""
        max_w = min(self.max_w, width) if width else self.max_w
        max_h = min(MAX_IMAGE_H, height) if height else MAX_IMAGE_H
        ck = (name, max_w, max_h)
        if ck in self.cache:
            return self.cache[ck]
        name, shapes = self.occlusions.get(name, (name, ()))
        if not name or "://" in name or name.startswith("data:"):
            return None
        src = os.path.join(self.media_dir, htmlmod.unescape(name))
        out_name = None
        inside = os.path.realpath(src).startswith(os.path.realpath(self.media_dir) + os.sep)
        if inside and htmlmod.unescape(name) not in self.sources:
            self.sources[htmlmod.unescape(name)] = source_hash(self.media_dir, htmlmod.unescape(name))
        if inside and os.path.isfile(src):
            # Named by the file's content: another image saved under the same name (even
            # with the same size and time) is converted anew.
            key = f"{name}|{self.sources[htmlmod.unescape(name)]}|{max_w}x{max_h}|v{CONVERT_VERSION}"
            if shapes:
                key += "|" + repr(shapes)
            # In a subfolder named by the first two characters of its name, so that no folder
            # holds many files: the reader's file system reads a folder from its start to find
            # or make a file (measured on an X4 Pro: 0.07 s to write a small file into an empty
            # folder, 0.96 s into one of 2,936 files).
            stem = hashlib.sha1(key.encode()).hexdigest()[:16]
            out_name = f"{stem[:BUCKET]}/{stem}.png"
            out_path = os.path.join(self.out_dir, stem[:BUCKET], stem + ".png")
            os.makedirs(os.path.dirname(out_path), exist_ok=True)
            pxc_path = out_path[:-4] + ".pxc"
            if os.path.exists(out_path) or self._write_png(src, out_path, max_w, max_h, shapes):
                if not os.path.exists(pxc_path):
                    write_pxc(out_path, pxc_path)  # also for PNGs kept from an earlier export
                self.bytes_written += os.path.getsize(out_path)
                if os.path.exists(pxc_path):
                    self.bytes_written += os.path.getsize(pxc_path)
            else:
                out_name = None
        else:
            self.missing += 1
        self.cache[ck] = out_name
        return out_name

    def prune(self) -> None:
        """Removes converted images (and their .pxc) no card of this export uses."""
        used = {v[:-4] for v in self.cache.values() if v}
        for bucket in os.listdir(self.out_dir):
            folder = os.path.join(self.out_dir, bucket)
            if not os.path.isdir(folder):
                continue
            for f in os.listdir(folder):
                if f.endswith((".png", ".pxc")) and f"{bucket}/{f[:-4]}" not in used:
                    os.remove(os.path.join(folder, f))
            if not os.listdir(folder):
                os.rmdir(folder)

    def _write_png(self, src: str, dst: str, max_w: int, max_h: int, shapes: tuple = ()) -> bool:
        img = QImage(src)
        if img.isNull():
            return False
        natural_w = img.width()
        if img.width() > max_w or img.height() > max_h:
            img = img.scaled(max_w, max_h, Qt.AspectRatioMode.KeepAspectRatio,
                             Qt.TransformationMode.SmoothTransformation)
        if img.hasAlphaChannel():
            # Transparent areas would turn black in grayscale: put the image on white paper.
            flat = QImage(img.size(), QImage.Format.Format_RGB32)
            flat.fill(Qt.GlobalColor.white)
            p = QPainter(flat)
            p.drawImage(0, 0, img)
            p.end()
            img = flat
        if shapes:
            img = img.convertToFormat(QImage.Format.Format_RGB32)
            _draw_occlusion(img, shapes, img.width() / natural_w)
        img = img.convertToFormat(QImage.Format.Format_Grayscale8)
        buf = _gray_bytes(img).translate(_INK_LUT)
        out = QImage(buf, img.width(), img.height(), img.bytesPerLine(), QImage.Format.Format_Grayscale8).copy()
        return bool(out.save(dst, "PNG"))


def write_pxc(png_path: str, pxc_path: str) -> bool:
    """The reader's pixel cache of a PNG at its size: uint16 width, uint16 height
    (little-endian), then rows of 2-bit pixels, 4 per byte, first in the high
    bits. Holds the reader's own black and white dots (levels 0 and 3 only), with
    the dither pattern counted from the image's top-left corner."""
    img = QImage(png_path)
    if img.isNull():
        return False
    img = img.convertToFormat(QImage.Format.Format_Grayscale8)
    w, h, stride = img.width(), img.height(), img.bytesPerLine()
    gray = _gray_bytes(img)
    row_bytes = (w + 3) // 4
    out = bytearray(struct.pack("<HH", w, h))
    for y in range(h):
        row = gray[y * stride:y * stride + w]
        tables = _DOT_TABLES[y & 3]
        packed = 0
        for x in range(4):  # the x-th pixel of every byte, OR-ed together
            part = row[x::4].translate(tables[x]).ljust(row_bytes, b"\0")
            packed |= int.from_bytes(part, "big")
        out += packed.to_bytes(row_bytes, "big")
    tmp = pxc_path + ".tmp"
    try:
        with open(tmp, "wb") as f:
            f.write(out)
        os.replace(tmp, pxc_path)
    except OSError:
        with contextlib.suppress(OSError):
            os.remove(tmp)
        return False  # the reader decodes the PNG instead
    return True


def _num(v, default: float = 0.0) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _draw_occlusion(img, shapes: tuple, shrink: float) -> None:
    """Draws masks as Anki's reviewer does (positions are fractions of the image
    size, rotation about the shape's top-left corner), in OCCLUSION_STYLE grays.
    `shrink` is output width / original width (for the default label size)."""
    w, h = img.width(), img.height()
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    for role, a in shapes:
        a = dict(a)
        kind = a.get("shape")
        left, top = _num(a.get("left")) * w, _num(a.get("top")) * h
        p.save()
        angle = _num(a.get("angle"))
        if angle and kind != "polygon":
            p.translate(left, top)
            p.rotate(angle)
            p.translate(-left, -top)
        if kind == "text":
            scale = _num(a.get("scale"), 1.0) or 1.0
            font = QFont("Arial")
            # fs is a fraction of the image height; without it Anki uses 40 px.
            size = _num(a.get("fs")) * h if a.get("fs") else 40 * shrink
            font.setPixelSize(max(8, round(size * scale)))
            p.setFont(font)
            p.setPen(QColor("black"))
            rect = p.boundingRect(QRectF(left, top, w, h), 0, a.get("text", ""))
            p.fillRect(rect, QColor("white"))
            p.drawText(rect, 0, a.get("text", ""))
            p.restore()
            continue
        fill, width = OCCLUSION_STYLE[role]
        p.setBrush(QBrush(QColor(fill)) if fill else Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor("black"), width))
        if kind == "rect":
            p.drawRect(QRectF(left, top, _num(a.get("width")) * w, _num(a.get("height")) * h))
        elif kind == "ellipse":
            rx = _num(a.get("rx")) * w or _num(a.get("width")) * w / 2
            ry = _num(a.get("ry")) * h or _num(a.get("height")) * h / 2
            p.drawEllipse(QRectF(left, top, 2 * rx, 2 * ry))
        elif kind == "polygon":
            pts = [(_num(x) * w, _num(y) * h) for x, _, y in
                   (pt.partition(",") for pt in a.get("points", "").split())]
            if pts:
                dx, dy = left - min(x for x, _ in pts), top - min(y for _, y in pts)
                p.drawPolygon(QPolygonF([QPointF(x + dx, y + dy) for x, y in pts]))
        p.restore()
    p.end()
