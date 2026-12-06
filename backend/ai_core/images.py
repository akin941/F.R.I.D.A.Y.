"""Generated-image output checks (Phase 19 D7, ADR-023) -- standard library
only (no Pillow, no new dependency).

`inspect(data)` accepts exactly three raster formats, recognised by their
byte signature (never by a provider's declared type): PNG, JPEG and WebP.
SVG, GIF, HTML or anything else is refused -- nothing that can carry script
is ever stored or served. Each format is checked for truncation:

- PNG: the 8-byte signature, `IHDR` as the first chunk (13 bytes), at
  least one non-empty `IDAT` chunk (image data) before the end, every
  chunk's length walked (and its CRC checked) up to an `IEND` chunk that ends
  exactly at the last byte;
- JPEG: `FFD8` start, a `SOFn` frame header before the first scan (`SOS`),
  entropy-coded scan data after the scan header, `FFD9` as the last two
  bytes;
- WebP: `RIFF` with a size field equal to `len - 8`, the `WEBP` form type and
  a `VP8 ` / `VP8L` / `VP8X` first chunk with readable dimensions (an
  animated `VP8X` is refused).

Accepted only within `IMAGE_MAX_BYTES` and with each side within
`IMAGE_MIN_SIDE`..`IMAGE_MAX_SIDE` (providers round sizes, so the requested
size is not matched exactly); the ACTUAL width and height are returned for
the record. Any failure raises `InvalidImage(reason)` with a closed reason
code -- the gateway turns it into an `invalid_output` attempt and the bytes
are dropped.

Pure: no database, no network, no business import.
"""

import struct
import zlib
from dataclasses import dataclass

from django.conf import settings

PNG = "image/png"
JPEG = "image/jpeg"
WEBP = "image/webp"
CONTENT_TYPES = (PNG, JPEG, WEBP)

_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"

# Closed reason codes.
TOO_LARGE = "too_large"
EMPTY = "empty"
UNKNOWN_TYPE = "unknown_type"
TRUNCATED = "truncated"
MALFORMED = "malformed"
DIMENSIONS = "dimensions"
ANIMATED = "animated"
REASONS = frozenset({TOO_LARGE, EMPTY, UNKNOWN_TYPE, TRUNCATED, MALFORMED, DIMENSIONS, ANIMATED})


class InvalidImage(ValueError):
    def __init__(self, reason):
        self.reason = reason
        super().__init__(reason)


@dataclass(frozen=True)
class ImageInfo:
    content_type: str
    width: int
    height: int
    size: int


def max_bytes():
    return int(getattr(settings, "IMAGE_MAX_BYTES", 8 * 1024 * 1024))


def side_limits():
    return (
        int(getattr(settings, "IMAGE_MIN_SIDE", 256)),
        int(getattr(settings, "IMAGE_MAX_SIDE", 2048)),
    )


def sniff(data):
    """The content type the signature names, or "" (no full check)."""
    if data[:8] == _PNG_SIGNATURE:
        return PNG
    if data[:3] == b"\xff\xd8\xff":
        return JPEG
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return WEBP
    return ""


def inspect(data, *, limit=None):
    """The checked `ImageInfo` of `data`, or `InvalidImage(reason)`."""
    if not isinstance(data, bytes | bytearray | memoryview):
        raise InvalidImage(MALFORMED)
    data = bytes(data)
    if not data:
        raise InvalidImage(EMPTY)
    if len(data) > (limit if limit is not None else max_bytes()):
        raise InvalidImage(TOO_LARGE)
    kind = sniff(data)
    if kind == PNG:
        width, height = _png(data)
    elif kind == JPEG:
        width, height = _jpeg(data)
    elif kind == WEBP:
        width, height = _webp(data)
    else:
        raise InvalidImage(UNKNOWN_TYPE)
    low, high = side_limits()
    if not (low <= width <= high and low <= height <= high):
        raise InvalidImage(DIMENSIONS)
    return ImageInfo(content_type=kind, width=width, height=height, size=len(data))


def _png(data):
    offset = len(_PNG_SIGNATURE)
    first = True
    has_data = False
    width = height = 0
    while True:
        if offset + 8 > len(data):
            raise InvalidImage(TRUNCATED)
        (length,) = struct.unpack(">I", data[offset : offset + 4])
        chunk_type = data[offset + 4 : offset + 8]
        end = offset + 8 + length + 4
        if length > 0x7FFFFFFF or end > len(data):
            raise InvalidImage(TRUNCATED)
        body = data[offset + 8 : offset + 8 + length]
        (crc,) = struct.unpack(">I", data[offset + 8 + length : end])
        if zlib.crc32(chunk_type + body) & 0xFFFFFFFF != crc:
            raise InvalidImage(MALFORMED)
        if first:
            if chunk_type != b"IHDR" or length != 13:
                raise InvalidImage(MALFORMED)
            width, height = struct.unpack(">II", body[:8])
            first = False
        if chunk_type == b"IDAT" and length > 0:
            has_data = True
        if chunk_type == b"IEND":
            if length != 0 or end != len(data):
                # Bytes after IEND are not an image (a polyglot's payload).
                raise InvalidImage(MALFORMED)
            if not has_data:
                # Header and end only: no pixels at all.
                raise InvalidImage(TRUNCATED)
            return width, height
        offset = end


# SOF0..SOF15 except DHT (C4), JPG (C8) and DAC (CC).
_SOF_MARKERS = frozenset(range(0xC0, 0xD0)) - {0xC4, 0xC8, 0xCC}
_STANDALONE = frozenset({0x01, *range(0xD0, 0xD8)})


def _jpeg(data):
    if len(data) < 4 or data[-2:] != b"\xff\xd9":
        raise InvalidImage(TRUNCATED)
    offset = 2
    size = None
    while offset < len(data) - 2:
        if data[offset] != 0xFF:
            raise InvalidImage(MALFORMED)
        marker = data[offset + 1]
        if marker == 0xFF:  # fill byte
            offset += 1
            continue
        if marker in _STANDALONE:
            offset += 2
            continue
        if marker == 0xD9:
            raise InvalidImage(TRUNCATED)  # EOI before any scan
        if offset + 4 > len(data):
            raise InvalidImage(TRUNCATED)
        (length,) = struct.unpack(">H", data[offset + 2 : offset + 4])
        if length < 2 or offset + 2 + length > len(data):
            raise InvalidImage(TRUNCATED)
        if marker in _SOF_MARKERS:
            if length < 7:
                raise InvalidImage(MALFORMED)
            height, width = struct.unpack(">HH", data[offset + 5 : offset + 9])
            size = (width, height)
        if marker == 0xDA:  # start of scan: entropy-coded data follows
            if size is None:
                raise InvalidImage(MALFORMED)
            if offset + 2 + length >= len(data) - 2:
                # The scan header runs straight into EOI: no image data.
                raise InvalidImage(TRUNCATED)
            return size
        offset += 2 + length
    raise InvalidImage(TRUNCATED)


def _webp(data):
    if len(data) < 30:
        raise InvalidImage(TRUNCATED)
    (riff_size,) = struct.unpack("<I", data[4:8])
    if riff_size != len(data) - 8:
        raise InvalidImage(TRUNCATED)
    chunk = data[12:16]
    (chunk_size,) = struct.unpack("<I", data[16:20])
    if 20 + chunk_size > len(data):
        raise InvalidImage(TRUNCATED)
    body = data[20 : 20 + chunk_size]
    if chunk == b"VP8 ":
        if len(body) < 10 or body[3:6] != b"\x9d\x01\x2a":
            raise InvalidImage(MALFORMED)
        width, height = struct.unpack("<HH", body[6:10])
        return width & 0x3FFF, height & 0x3FFF
    if chunk == b"VP8L":
        if len(body) < 5 or body[0] != 0x2F:
            raise InvalidImage(MALFORMED)
        (bits,) = struct.unpack("<I", body[1:5])
        return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
    if chunk == b"VP8X":
        if len(body) < 10:
            raise InvalidImage(MALFORMED)
        if body[0] & 0x02:
            raise InvalidImage(ANIMATED)
        width = int.from_bytes(body[4:7], "little") + 1
        height = int.from_bytes(body[7:10], "little") + 1
        return width, height
    raise InvalidImage(MALFORMED)


def parse_size(size):
    """`"1024x1536"` -> (1024, 1536); ValueError when not in `IMAGE_SIZES`."""
    allowed = tuple(getattr(settings, "IMAGE_SIZES", ()) or ())
    if size not in allowed:
        raise ValueError("size is not one of IMAGE_SIZES")
    width, _, height = str(size).partition("x")
    return int(width), int(height)


def make_png(width, height, rgb=(0, 0, 0)):
    """A valid, solid-colour RGB PNG of the given size (stdlib zlib only):
    the fake adapter's deterministic output and the tests' fixture maker."""
    raw = b"".join(b"\x00" + bytes(rgb) * width for _ in range(height))

    def chunk(kind, body):
        return (
            struct.pack(">I", len(body))
            + kind
            + body
            + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)
        )

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        _PNG_SIGNATURE
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(raw, 9))
        + chunk(b"IEND", b"")
    )
