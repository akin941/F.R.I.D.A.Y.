"""Image inputs to the gateway (Phase 7b D5/D6, ADR-027 decision 3) --
standard library only.

An `ImageAttachment` is one ALREADY-CLEAN picture (PNG or JPEG) a caller
hands to `InferenceGateway.complete(..., images=...)` or
`generate_image(..., reference_image=...)`. It is built only by
`attachment_from_bytes`, which runs `ai_core.images.inspect_input`: a
picture with metadata left (or anything else the closed grammar does not
keep) is refused -- callers sanitise first (`images.sanitize_input`); the
gateway never mutates bytes. `describe()` is what a `ModelUsage` row may
carry: type, dimensions, size and sha256 -- never the bytes, never base64.

Pure: no database, no network, no business import.
"""

import base64
import hashlib
from dataclasses import dataclass, field

from django.conf import settings

from ai_core import images


@dataclass(frozen=True)
class ImageAttachment:
    content_type: str
    # Never in a repr (so never in a log line or a traceback's locals dump).
    data: bytes = field(repr=False)
    width: int
    height: int
    size: int
    sha256: str

    def describe(self):
        """The record of this picture on a usage row: no bytes, no base64."""
        return {
            "content_type": self.content_type,
            "width": self.width,
            "height": self.height,
            "size": self.size,
            "sha256": self.sha256,
        }

    def base64(self):
        return base64.b64encode(self.data).decode("ascii")

    def data_url(self):
        """An inline `data:` URL -- never a URL anyone would fetch."""
        return f"data:{self.content_type};base64,{self.base64()}"


def attachment_from_bytes(data):
    """An `ImageAttachment` of `data`, or `images.InvalidImage(reason)`:
    PNG/JPEG only, within the `AI_VISION_*` limits, and exactly what
    `images.sanitize_input` keeps (metadata left -> `malformed`).

    The bytes are copied FIRST and the copy is what is inspected and kept:
    a caller's mutable `bytearray` (or a `memoryview` of one) changing
    between the check and the copy can never smuggle unchecked bytes in."""
    if isinstance(data, bytes | bytearray | memoryview):
        data = bytes(data)
    info = images.inspect_input(data)
    return ImageAttachment(
        content_type=info.content_type,
        data=data,
        width=info.width,
        height=info.height,
        size=info.size,
        sha256=hashlib.sha256(data).hexdigest(),
    )


def recheck(attachment):
    """The gateway's re-check of a caller's attachment: a `ValueError` (a
    programming error -- the caller checks first) unless it is an
    `ImageAttachment` whose bytes still pass `inspect_input` and still match
    its recorded type, size, dimensions and sha256."""
    if not isinstance(attachment, ImageAttachment):
        raise ValueError("image inputs must be ai_core.vision.ImageAttachment")
    try:
        info = images.inspect_input(attachment.data)
    except images.InvalidImage as exc:
        raise ValueError(f"image input refused: {exc.reason}") from exc
    if (
        info.content_type != attachment.content_type
        or info.width != attachment.width
        or info.height != attachment.height
        or info.size != attachment.size
        or hashlib.sha256(attachment.data).hexdigest() != attachment.sha256
    ):
        raise ValueError("image input does not match its recorded fields")
    return attachment


def max_images():
    return int(getattr(settings, "AI_VISION_MAX_IMAGES", 4))


def estimated_tokens(width, height):
    """D5: the input-token ESTIMATE of one picture (not a guaranteed
    ceiling): `min(cap, max(floor, ceil(width x height / 750)))` --
    `AI_VISION_TOKENS_PER_IMAGE` (floor, 1 600) and
    `AI_VISION_TOKENS_PER_IMAGE_MAX` (cap, 8 000)."""
    floor = int(getattr(settings, "AI_VISION_TOKENS_PER_IMAGE", 1600))
    cap = int(getattr(settings, "AI_VISION_TOKENS_PER_IMAGE_MAX", 8000))
    return min(cap, max(floor, -(-int(width) * int(height) // 750)))


def report(attachments):
    """`context_report["vision"]` of a call with these pictures."""
    return {
        "images": [attachment.describe() for attachment in attachments],
        "estimated_image_tokens": sum(estimated_tokens(a.width, a.height) for a in attachments),
    }
