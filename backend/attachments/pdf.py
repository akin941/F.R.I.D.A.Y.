"""PDF text through a contained child process (Phase 22 D8, ADR-028
decision 7).

`extract(data)` runs `pdf_child.py` once, one extraction at a time per
install, and returns a `PdfText`. It raises `PdfBusy`, or `PdfRefused` with
one of five reasons. `pypdf` is imported only in the child: a hostile PDF can
hang it or exhaust its memory, so it is always killed and reaped, with
everything in its process group.

The child runs as the same user in the same container: this bounds what a PDF
can consume, it is no sandbox against code execution.

Governance: docs/mcp/dependencies/attachments.md. An upgrade changes the pin in
pyproject.toml, `PYPDF_PIN` and `PYPDF_REVIEWED_ON` together; preflight's
`attachment_pdf` warns on a mismatch or a review older than
`PYPDF_REVIEW_DAYS`.
"""

import contextlib
import hashlib
import json
import logging
import os
import signal
import subprocess
import sys
import threading
from dataclasses import dataclass
from datetime import date
from importlib import metadata

from django.conf import settings
from django.db import Error, connection

from attachments import pdf_child

logger = logging.getLogger(__name__)

PYPDF_PIN = "7.4.2"
# The last look at pypdf's releases and advisories.
PYPDF_REVIEWED_ON = date(2026, 12, 19)
PYPDF_REVIEW_DAYS = 45

# `attachment_invalid` reasons (brief D8).
ENCRYPTED = pdf_child.ENCRYPTED
TOO_MANY_PAGES = pdf_child.TOO_MANY_PAGES
NO_TEXT = pdf_child.NO_TEXT
UNREADABLE = "unreadable"
TOO_COMPLEX = "too_complex"

# How a child that ran out of time or memory ends.
_EXHAUSTED = frozenset(
    {
        pdf_child.EXIT_MEMORY,
        -signal.SIGXCPU,
        -signal.SIGKILL,
        -signal.SIGALRM,
        -signal.SIGSEGV,
    }
)
_CHILD = pdf_child.__file__
_OUTPUT_SLACK_BYTES = 64 * 1024
_READER_JOIN_SECONDS = 5
_LOCK_KEY = int.from_bytes(hashlib.sha256(b"attachments.pdf").digest()[:8], "big", signed=True)

# Preflight's `attachment_pdf` reads this one page through the child.
SAMPLE_TEXT = "Friday PDF check"
SAMPLE_PDF = (
    b"%PDF-1.4\n"
    b"1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
    b"2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n"
    b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 200 200]/Contents 4 0 R"
    b"/Resources<</Font<</F 5 0 R>>>>>>endobj\n"
    b"4 0 obj<</Length 43>>stream\n"
    b"BT/F 12 Tf 20 100 Td(Friday PDF check)Tj ET\n"
    b"endstreamendobj\n"
    b"5 0 obj<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>endobj\n"
    b"xref\n"
    b"0 6\n"
    b"0000000000 65535 f \n"
    b"0000000009 00000 n \n"
    b"0000000052 00000 n \n"
    b"0000000101 00000 n \n"
    b"0000000210 00000 n \n"
    b"0000000298 00000 n \n"
    b"trailer<</Size 6/Root 1 0 R>>\n"
    b"startxref\n"
    b"359\n"
    b"%%EOF\n"
)


class PdfBusy(Exception):
    """Another extraction is running."""


class PdfRefused(Exception):
    """No text from this file. `reason` is a closed token; `limits_missing`
    names the limits whose absence stopped the child."""

    def __init__(self, reason, limits_missing=()):
        self.reason = reason
        self.limits_missing = tuple(limits_missing)
        super().__init__(reason)


@dataclass(frozen=True, repr=False)
class PdfText:
    text: str  # at most ATTACHMENT_TEXT_MAX_CHARS + 1 characters
    page_count: int
    limits_missing: tuple  # ("RLIMIT_AS",) on macOS


def installed_version():
    """The installed pypdf version, without importing it; None if missing."""
    try:
        return metadata.version("pypdf")
    except metadata.PackageNotFoundError:
        return None


def extract(data):
    """The text of the PDF `data` (the caller checked its size)."""
    with _one_at_a_time():
        return _extract(data)


@contextlib.contextmanager
def _one_at_a_time():
    """Hold the install-wide session lock, or raise `PdfBusy`. Postgres drops
    it with the connection if this process dies."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_lock(%s)", [_LOCK_KEY])
        acquired = cursor.fetchone()[0]
    if not acquired:
        raise PdfBusy()
    try:
        yield
    finally:
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_unlock(%s)", [_LOCK_KEY])
        except Error:
            # A dead connection released it already; a live one must not keep
            # it for the next request.
            logger.warning("pdf lock release failed; reconnecting")
            connection.close()


def _extract(data):
    max_pages = int(settings.ATTACHMENT_PDF_MAX_PAGES)
    max_chars = int(settings.ATTACHMENT_TEXT_MAX_CHARS)
    code, output = _run_child(
        data,
        timeout=int(settings.ATTACHMENT_PDF_TIMEOUT_SECONDS),
        memory_mb=int(settings.ATTACHMENT_PDF_MEMORY_MB),
        max_pages=max_pages,
        max_chars=max_chars,
    )
    if output is None:
        raise PdfRefused(UNREADABLE)
    if code in _EXHAUSTED:
        raise PdfRefused(TOO_COMPLEX)
    if code not in (0, pdf_child.EXIT_LIMITS):
        raise PdfRefused(UNREADABLE)
    return _result(output, max_pages=max_pages, max_chars=max_chars)


def _result(output, *, max_pages, max_chars):
    """The child's answer, believed only in the exact shape it should have."""
    try:
        answer = json.loads(output)
    except (ValueError, RecursionError):
        # `from None`: the decode error holds the output.
        raise PdfRefused(UNREADABLE) from None
    missing = answer.get("limits_missing") if isinstance(answer, dict) else None
    if not isinstance(missing, list) or not all(isinstance(name, str) for name in missing):
        raise PdfRefused(UNREADABLE)
    # The child stops by itself then; this does not depend on it.
    if set(missing) - pdf_child.tolerated_limits(sys.platform):
        logger.error("pdf child limits not applied: %s", ", ".join(missing)[:200])
        raise PdfRefused(UNREADABLE, limits_missing=missing)
    status = answer.get("status")
    if status in (ENCRYPTED, TOO_MANY_PAGES, NO_TEXT):
        raise PdfRefused(status)
    pages, text = answer.get("pages"), answer.get("text")
    if (
        status != pdf_child.OK
        or type(pages) is not int
        or not 1 <= pages <= max_pages
        or not isinstance(text, str)
        or len(text) > max_chars + 1
    ):
        raise PdfRefused(UNREADABLE)
    text = pdf_child.storable(text)
    if not text.strip():
        raise PdfRefused(NO_TEXT)
    return PdfText(text=text, page_count=pages, limits_missing=tuple(missing))


def _run_child(data, *, timeout, memory_mb, max_pages, max_chars):
    """`(exit status, stdout)`; stdout is None when it passed its cap. A child
    over `timeout` is killed, which gives -SIGKILL. No process of its group
    is left when this returns."""
    limits = (timeout, memory_mb, max_pages, max_chars)
    process = subprocess.Popen(
        [sys.executable, "-I", "-B", _CHILD, *map(str, limits)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env={},
        cwd="/",
        close_fds=True,
        start_new_session=True,
    )
    # `communicate()` would buffer a flood without limit, so a thread reads
    # stdout up to the cap and `communicate()` gets only stdin and the clock
    # (it treats a broken pipe as a child that ended early).
    stdout, process.stdout = process.stdout, None
    cap = 6 * max_chars + _OUTPUT_SLACK_BYTES
    output = bytearray()
    complete = threading.Event()

    def collect():
        with stdout:
            while chunk := stdout.read1(64 * 1024):
                if len(output) + len(chunk) > cap:
                    _kill_group(process)
                    return
                output.extend(chunk)
        complete.set()

    reader = threading.Thread(target=collect, name="pdf-child-stdout", daemon=True)
    try:
        reader.start()
        with contextlib.suppress(subprocess.TimeoutExpired):
            process.communicate(data, timeout=timeout)
    finally:
        # Always: after a normal end this catches what the child left behind.
        _kill_group(process)
        process.stdin.close()
        process.wait()
    reader.join(_READER_JOIN_SECONDS)
    return process.returncode, bytes(output) if complete.is_set() else None


def _kill_group(process):
    # The child leads its own session, so its pid is the group's id.
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(process.pid, signal.SIGKILL)
