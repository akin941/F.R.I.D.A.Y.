"""Phase 7b branch 3 test helpers: pictures (PNG/JPEG built in the test,
no download) and a shortcut over `references.add_reference`."""

import os
import struct
import zlib

from ai_core import images
from apps.modules.workshop import references
from apps.modules.workshop.preflight import selftest_jpeg, selftest_png
from core.channels import CHANNEL_WEB


def png_chunk(kind, body):
    return (
        struct.pack(">I", len(body))
        + kind
        + body
        + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)
    )


def clean_png(width=64, height=48, rgb=(10, 20, 30)):
    return images.make_png(width, height, rgb)


def png_with_text(text=b"GPS 41.0082N 28.9784E"):
    base = clean_png()
    return base[:-12] + png_chunk(b"tEXt", b"Comment\x00" + text) + base[-12:]


def big_png(size):
    """A structurally valid PNG of about `size` bytes: IDAT holds random
    bytes (the server never decodes pixels, so they need not inflate)."""
    header = struct.pack(">IIBBBBB", 1200, 1000, 8, 2, 0, 0, 0)
    body = os.urandom(size)
    return (
        b"\x89PNG\r\n\x1a\n"
        + png_chunk(b"IHDR", header)
        + png_chunk(b"IDAT", body)
        + png_chunk(b"IEND", b"")
    )


JPEG_WITH_EXIF = selftest_jpeg()
PNG_WITH_TEXT = selftest_png()


def add(owner, workspace, data=None, provider_class="local"):
    return references.add_reference(
        actor=owner,
        workspace=workspace,
        channel=CHANNEL_WEB,
        data=clean_png() if data is None else data,
        provider_class=provider_class,
    )
