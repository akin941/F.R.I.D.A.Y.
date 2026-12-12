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

Phase 7b D7 (ADR-027 decision 4) adds the INPUT side: `sanitize_input`
(a whitelist rewrite with a closed grammar that removes metadata from a
PNG or JPEG the owner supplied, without decoding a pixel) and
`inspect_input` (the same walk in verify mode: it refuses wherever the
rewrite would drop or change a byte). PNG and JPEG only; limits
`AI_VISION_MAX_BYTES`, `AI_VISION_MIN_SIDE`..`AI_VISION_MAX_SIDE` and
`AI_VISION_MAX_PIXELS`. The output check `inspect` is unchanged.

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


# --- input images (Phase 7b D7, ADR-027 decision 4) ----------------------
#
# A picture the owner supplies is forwarded to a provider, so it is held to
# a CLOSED grammar: every chunk/segment below is named, anything not named
# is refused or (metadata) dropped -- never silently passed. No pixel is
# decoded: the rewrite is structural, and every kept byte is copied as is
# (PNG CRCs stay valid; JPEG scan data is copied verbatim).

INPUT_CONTENT_TYPES = (PNG, JPEG)


def vision_max_bytes():
    return int(getattr(settings, "AI_VISION_MAX_BYTES", 4 * 1024 * 1024))


def vision_limits():
    """`(min_side, max_side, max_pixels)` for input images."""
    return (
        int(getattr(settings, "AI_VISION_MIN_SIDE", 32)),
        int(getattr(settings, "AI_VISION_MAX_SIDE", 8000)),
        int(getattr(settings, "AI_VISION_MAX_PIXELS", 40_000_000)),
    )


def sanitize_input(data):
    """`(clean_bytes, ImageInfo)`: `data` (PNG or JPEG) rewritten to the
    closed grammar -- metadata dropped, a JFIF `APP0` reduced to its
    16-byte form -- then checked by `inspect_input`. Anything the grammar
    does not name raises `InvalidImage(reason)`. Idempotent:
    `sanitize_input(sanitize_input(x)[0])[0] == sanitize_input(x)[0]`."""
    data = _input_bytes(data)
    kind = sniff(data)
    if kind == PNG:
        clean, _ = _png_input(data, rewrite=True)
    elif kind == JPEG:
        clean, _ = _jpeg_input(data, rewrite=True)
    else:
        raise InvalidImage(UNKNOWN_TYPE)
    return clean, inspect_input(clean)


def inspect_input(data):
    """The checked `ImageInfo` of an input image that is ALREADY clean: the
    same walk as `sanitize_input` in verify mode -- wherever the rewrite
    would drop or change a byte, this refuses (`malformed`), so an accepted
    input image is exactly what the walk keeps. PNG and JPEG only (WebP and
    everything else: `unknown_type`); `AI_VISION_*` limits."""
    data = _input_bytes(data)
    kind = sniff(data)
    if kind == PNG:
        kept, (width, height) = _png_input(data, rewrite=False)
    elif kind == JPEG:
        kept, (width, height) = _jpeg_input(data, rewrite=False)
    else:
        raise InvalidImage(UNKNOWN_TYPE)
    if kept != data:  # belt and braces: verify mode never changes a byte
        raise InvalidImage(MALFORMED)
    low, high, max_pixels = vision_limits()
    if not (low <= width <= high and low <= height <= high) or width * height > max_pixels:
        raise InvalidImage(DIMENSIONS)
    return ImageInfo(content_type=kind, width=width, height=height, size=len(data))


def _input_bytes(data):
    if not isinstance(data, bytes | bytearray | memoryview):
        raise InvalidImage(MALFORMED)
    data = bytes(data)
    if not data:
        raise InvalidImage(EMPTY)
    if len(data) > vision_max_bytes():
        raise InvalidImage(TOO_LARGE)
    return data


# PNG: valid (colour type -> bit depths) pairs (PNG spec, table 11.1).
_PNG_DEPTHS = {0: {1, 2, 4, 8, 16}, 2: {8, 16}, 3: {1, 2, 4, 8}, 4: {8, 16}, 6: {8, 16}}
_PNG_ANIMATION = frozenset({b"acTL", b"fcTL", b"fdAT"})
# Chunks kept byte for byte, each at most once, before the first IDAT.
_PNG_KEPT_ONCE = frozenset({b"PLTE", b"tRNS", b"gAMA", b"cHRM", b"sRGB"})
_PNG_MAX_LENGTH = 0x7FFFFFFF


def _png_input(data, *, rewrite):
    """Walk a PNG to its IEND. Returns `(kept_bytes, (width, height))`."""
    offset = len(_PNG_SIGNATURE)
    out = [_PNG_SIGNATURE]
    header = None
    seen = set()
    idat = 0  # 0: none yet, 1: inside the IDAT run, 2: after it
    has_data = False
    while True:
        if offset + 12 > len(data):
            raise InvalidImage(TRUNCATED)
        (length,) = struct.unpack(">I", data[offset : offset + 4])
        chunk_type = data[offset + 4 : offset + 8]
        if length > _PNG_MAX_LENGTH:
            raise InvalidImage(MALFORMED)
        end = offset + 12 + length
        if end > len(data):
            raise InvalidImage(TRUNCATED)
        if not all(65 <= c <= 90 or 97 <= c <= 122 for c in chunk_type):
            raise InvalidImage(MALFORMED)
        body = data[offset + 8 : offset + 8 + length]
        (crc,) = struct.unpack(">I", data[offset + 8 + length : end])
        if zlib.crc32(chunk_type + body) & 0xFFFFFFFF != crc:
            raise InvalidImage(MALFORMED)
        raw = data[offset:end]
        offset = end
        if header is None:
            header = _png_header(chunk_type, body)
            out.append(raw)
            continue
        if chunk_type in _PNG_ANIMATION:
            raise InvalidImage(ANIMATED)
        if chunk_type == b"IDAT":
            if idat == 2:
                raise InvalidImage(MALFORMED)  # IDAT chunks must be consecutive
            if header["colour_type"] == 3 and b"PLTE" not in seen:
                raise InvalidImage(MALFORMED)  # a palette image needs its PLTE first
            idat = 1
            has_data = has_data or length > 0
            out.append(raw)
            continue
        if idat == 1:
            idat = 2
        if chunk_type == b"IEND":
            if length != 0 or offset != len(data):
                # Bytes after IEND are not an image (a polyglot's payload).
                raise InvalidImage(MALFORMED)
            if not has_data:
                raise InvalidImage(TRUNCATED)
            out.append(raw)
            return b"".join(out), (header["width"], header["height"])
        if chunk_type in _PNG_KEPT_ONCE:
            if chunk_type in seen or idat:
                raise InvalidImage(MALFORMED)
            _png_kept_chunk(chunk_type, body, header, seen)
            seen.add(chunk_type)
            out.append(raw)
            continue
        if 65 <= chunk_type[0] <= 90:
            # Any other CRITICAL chunk (a second IHDR included): refused.
            raise InvalidImage(MALFORMED)
        # Every other ancillary chunk (tEXt, zTXt, iTXt, eXIf, tIME, iCCP,
        # pHYs, sPLT, private chunks, ...) is metadata: dropped.
        if not rewrite:
            raise InvalidImage(MALFORMED)


def _png_header(chunk_type, body):
    if chunk_type != b"IHDR" or len(body) != 13:
        raise InvalidImage(MALFORMED)
    width, height, depth, colour_type, compression, filtering, interlace = struct.unpack(
        ">IIBBBBB", body
    )
    if not (0 < width <= _PNG_MAX_LENGTH and 0 < height <= _PNG_MAX_LENGTH):
        raise InvalidImage(MALFORMED)
    if depth not in _PNG_DEPTHS.get(colour_type, ()):
        raise InvalidImage(MALFORMED)
    if compression != 0 or filtering != 0 or interlace not in (0, 1):
        raise InvalidImage(MALFORMED)
    return {"width": width, "height": height, "depth": depth, "colour_type": colour_type}


def _png_kept_chunk(chunk_type, body, header, seen):
    """Length (and value) rules of each kept chunk."""
    colour_type = header["colour_type"]
    length = len(body)
    if chunk_type == b"PLTE":
        if colour_type in (0, 4) or b"tRNS" in seen:
            raise InvalidImage(MALFORMED)
        if length == 0 or length % 3 or length > 768:
            raise InvalidImage(MALFORMED)
        if colour_type == 3 and length // 3 > (1 << header["depth"]):
            raise InvalidImage(MALFORMED)
        header["palette"] = length // 3
    elif chunk_type == b"tRNS":
        if colour_type == 3:
            if b"PLTE" not in seen or not 0 < length <= min(256, header.get("palette", 0)):
                raise InvalidImage(MALFORMED)
        elif colour_type == 0:
            if length != 2:
                raise InvalidImage(MALFORMED)
        elif colour_type == 2:
            if length != 6:
                raise InvalidImage(MALFORMED)
        else:  # colour types 4 and 6 carry a full alpha channel already
            raise InvalidImage(MALFORMED)
    elif chunk_type == b"gAMA":
        if length != 4:
            raise InvalidImage(MALFORMED)
    elif chunk_type == b"cHRM":
        if length != 32:
            raise InvalidImage(MALFORMED)
    elif chunk_type == b"sRGB":
        if length != 1 or body[0] > 3:
            raise InvalidImage(MALFORMED)


# JPEG markers (ITU T.81 table B.1).
_EOI, _SOS, _DQT, _DHT, _DRI, _COM = 0xD9, 0xDA, 0xDB, 0xC4, 0xDD, 0xFE
_APP0, _APP14 = 0xE0, 0xEE
# Exactly one frame header: baseline, extended or progressive Huffman.
_INPUT_FRAMES = frozenset({0xC0, 0xC1, 0xC2})
# Lossless, hierarchical and arithmetic frames: a JPEG we do not accept.
_UNSUPPORTED_FRAMES = frozenset({0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF})
# APP1..APP13, APP15 (EXIF with GPS and thumbnails, XMP, ICC, Photoshop/IPTC)
# and COM: metadata, always dropped. APP0/APP14 are kept only in their one
# named form (`_jpeg_app`).
_DROPPED_SEGMENTS = frozenset({*range(0xE1, 0xEE), 0xEF, _COM})
_RST = range(0xD0, 0xD8)
_JFIF = b"JFIF\x00"
_ADOBE = b"Adobe"
_ADOBE_LENGTH = 14


def _jpeg_input(data, *, rewrite):
    """Walk a JPEG to its FIRST EOI (any byte after it is refused).
    Returns `(kept_bytes, (width, height))`."""
    size = len(data)
    if data[:2] != b"\xff\xd8":
        raise InvalidImage(UNKNOWN_TYPE)
    out = [b"\xff\xd8"]
    pos = 2
    frame = None
    frame_ids = ()
    scans = 0
    seen = set()
    while True:
        if pos + 1 >= size:
            raise InvalidImage(TRUNCATED)
        if data[pos] != 0xFF:
            raise InvalidImage(MALFORMED)
        marker = data[pos + 1]
        if marker == 0xFF:
            # A fill byte before a marker: dropped by the rewrite.
            if not rewrite:
                raise InvalidImage(MALFORMED)
            pos += 1
            continue
        if marker == _EOI:
            if not scans:
                raise InvalidImage(TRUNCATED)  # EOI before any image data
            if pos + 2 != size:
                # The FIRST EOI ends the image: a second image, a ZIP ...
                raise InvalidImage(MALFORMED)
            out.append(b"\xff\xd9")
            return b"".join(out), frame
        if marker in _UNSUPPORTED_FRAMES:
            raise InvalidImage(UNKNOWN_TYPE)
        if not (
            marker in _INPUT_FRAMES
            or marker in (_SOS, _DQT, _DHT, _DRI, _APP0, _APP14)
            or marker in _DROPPED_SEGMENTS
        ):
            # DNL, DHP, EXP, DAC, JPG, JPGn, TEM, SOI, RSTn outside a scan,
            # reserved markers ...
            raise InvalidImage(MALFORMED)
        if pos + 4 > size:
            raise InvalidImage(TRUNCATED)
        (length,) = struct.unpack(">H", data[pos + 2 : pos + 4])
        if length < 2:
            raise InvalidImage(MALFORMED)
        end = pos + 2 + length
        if end > size:
            raise InvalidImage(TRUNCATED)
        raw = data[pos:end]
        body = data[pos + 4 : end]
        pos = end
        if marker in (_APP0, _APP14) or marker in _DROPPED_SEGMENTS:
            kept = _jpeg_app(marker, body, raw, scans=scans, seen=seen, rewrite=rewrite)
            if kept is not None:
                out.append(kept)
            continue
        if marker == _DQT:
            _jpeg_dqt(body)
        elif marker == _DHT:
            _jpeg_dht(body)
        elif marker == _DRI:
            if length != 4:
                raise InvalidImage(MALFORMED)
        elif marker in _INPUT_FRAMES:
            if frame is not None:
                raise InvalidImage(MALFORMED)  # a second frame header
            frame, frame_ids = _jpeg_frame(marker, body)
        else:  # SOS
            if frame is None:
                raise InvalidImage(MALFORMED)
            _jpeg_scan_header(body, frame_ids)
            scan_end = _jpeg_scan_end(data, pos)
            out.append(raw)
            out.append(data[pos:scan_end])
            scans += 1
            pos = scan_end
            continue
        out.append(raw)


def _jpeg_app(marker, body, raw, *, scans, seen, rewrite):
    """An APPn/COM segment: the bytes to keep, or None (dropped)."""
    if marker == _APP0 and body[:5] == _JFIF and not scans:
        if "jfif" in seen or len(body) < 14:
            raise InvalidImage(MALFORMED)
        seen.add("jfif")
        # Version, units and densities kept; thumbnail 0 x 0, no bytes.
        minimal = b"\xff\xe0\x00\x10" + body[:12] + b"\x00\x00"
        if not rewrite and raw != minimal:
            raise InvalidImage(MALFORMED)
        return minimal
    if marker == _APP14 and body[:5] == _ADOBE and not scans:
        # The colour-transform flag decoders need; an Adobe segment of any
        # other length is malformed, not metadata to drop.
        if "adobe" in seen or len(body) + 2 != _ADOBE_LENGTH:
            raise InvalidImage(MALFORMED)
        seen.add("adobe")
        return raw
    # Everything else (JFXX thumbnails, EXIF, XMP, ICC, IPTC, COM, ...).
    if not rewrite:
        raise InvalidImage(MALFORMED)
    return None


def _jpeg_dqt(body):
    if not body:
        raise InvalidImage(MALFORMED)
    i = 0
    while i < len(body):
        precision, table = body[i] >> 4, body[i] & 0x0F
        if precision > 1 or table > 3:
            raise InvalidImage(MALFORMED)
        i += 1 + 64 * (precision + 1)
        if i > len(body):
            raise InvalidImage(MALFORMED)


def _jpeg_dht(body):
    if not body:
        raise InvalidImage(MALFORMED)
    i = 0
    while i < len(body):
        table_class, table = body[i] >> 4, body[i] & 0x0F
        if table_class > 1 or table > 3 or i + 17 > len(body):
            raise InvalidImage(MALFORMED)
        count = sum(body[i + 1 : i + 17])
        if count > 256:
            raise InvalidImage(MALFORMED)
        i += 17 + count
        if i > len(body):
            raise InvalidImage(MALFORMED)


def _jpeg_frame(marker, body):
    if len(body) < 6:
        raise InvalidImage(MALFORMED)
    precision = body[0]
    height, width = struct.unpack(">HH", body[1:5])
    components = body[5]
    if precision not in ((8,) if marker == 0xC0 else (8, 12)):
        raise InvalidImage(MALFORMED)
    if not 1 <= components <= 4 or len(body) != 6 + 3 * components:
        raise InvalidImage(MALFORMED)
    if not width or not height:
        # Height 0 defers to a DNL marker, which is refused.
        raise InvalidImage(MALFORMED)
    ids = tuple(body[6 + 3 * i] for i in range(components))
    if len(set(ids)) != components:
        raise InvalidImage(MALFORMED)  # two components with one id
    return (width, height), ids


def _jpeg_scan_header(body, frame_ids):
    """An SOS header: 1..4 components, at most the frame's count, each a
    distinct component the frame declared (a scan naming a component the
    frame does not have, or more components than the frame, is refused)."""
    components = body[0] if body else 0
    if not 1 <= components <= 4 or len(body) != 1 + 2 * components + 3:
        raise InvalidImage(MALFORMED)
    if components > len(frame_ids):
        raise InvalidImage(MALFORMED)
    ids = [body[1 + 2 * i] for i in range(components)]
    if len(set(ids)) != components or any(cid not in frame_ids for cid in ids):
        raise InvalidImage(MALFORMED)


def _jpeg_scan_end(data, start):
    """The offset of the marker that ends the entropy-coded data starting at
    `start`. Inside a scan only `FF00` (stuffing), `RSTn` and fill `FF`
    bytes may follow an `FF`; any other `FFxx` ends the scan."""
    size = len(data)
    i = start
    while True:
        i = data.find(b"\xff", i)
        if i < 0 or i + 1 >= size:
            raise InvalidImage(TRUNCATED)
        following = data[i + 1]
        if following == 0x00 or following in _RST:
            i += 2
            continue
        if following == 0xFF:
            i += 1
            continue
        if i == start:
            raise InvalidImage(TRUNCATED)  # a scan header with no data
        return i
