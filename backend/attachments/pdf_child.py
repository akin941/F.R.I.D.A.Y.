"""The PDF text child (Phase 22 D8, ADR-028 decision 7).

`attachments.pdf` runs this file as its own process -- `python -I -B
pdf_child.py <timeout s> <memory MB> <max pages> <max characters>` -- with an
empty environment, the PDF on stdin and one JSON object on stdout. Nothing
else may import `pypdf`.

In this order, before the PDF is read: an alarm that ends the process even if
its parent died; the resource limits, each read back; an audit hook refusing
sockets, new processes and `ctypes` (a barrier against accidents, not a
sandbox). A limit that did not apply stops the child (EXIT_LIMITS), except
the memory limit on macOS, which the kernel there refuses.

The result: `limits_missing`, `status` and, for `ok`, `pages` and `text` (one
character over the limit when there was more). A crash is the exit status: the
parser's error text can quote the file, so it goes nowhere (stderr is
/dev/null). Top-level imports here are stdlib only, because the parent imports
this module for its constants.
"""

import io
import json
import os
import resource
import signal
import sys

EXIT_MEMORY = 3
EXIT_LIMITS = 4

OK = "ok"
ENCRYPTED = "encrypted"
TOO_MANY_PAGES = "too_many_pages"
NO_TEXT = "no_text"
STATUSES = frozenset({OK, ENCRYPTED, TOO_MANY_PAGES, NO_TEXT})

PAGE_SEPARATOR = "\n\n"

# Audit events (by prefix) the parser has no business raising.
REFUSED_EVENTS = (
    "socket.",
    "subprocess.",
    "ctypes.",
    "os.exec",
    "os.fork",  # and os.forkpty
    "os.posix_spawn",
    "os.spawn",
    "os.system",
    "pty.",
)
# Optional parts of pypdf that plain text does not need. `cryptography` is
# installed for the node gateway; here it would only cost memory.
UNUSED_PACKAGES = ("cryptography", "Crypto", "PIL", "brotli", "fontTools")


def tolerated_limits(platform):
    """The limits whose absence does not stop the parse on `platform`."""
    return frozenset({"RLIMIT_AS"}) if platform == "darwin" else frozenset()


def set_alarm(seconds):
    """End this process after `seconds`, whatever the parent left blocked or
    ignored."""
    signals = (signal.SIGALRM, signal.SIGXCPU)
    for number in signals:
        signal.signal(number, signal.SIG_DFL)
    signal.pthread_sigmask(signal.SIG_UNBLOCK, signals)
    signal.alarm(seconds)


def apply_limits(timeout, memory_mb):
    """Set every limit and read it back; the names of those not in force."""
    memory = memory_mb * 1024 * 1024
    wanted = {
        # Below the parent's wall clock, so a spinning parser stops here.
        "RLIMIT_CPU": (timeout - 2, timeout - 1),
        "RLIMIT_AS": (memory, memory),
        "RLIMIT_FSIZE": (0, 0),
        "RLIMIT_NOFILE": (32, 32),
        "RLIMIT_CORE": (0, 0),
    }
    missing = []
    for name, (soft, hard) in wanted.items():
        try:
            kind = getattr(resource, name)
            ceiling = resource.getrlimit(kind)[1]
            if ceiling != resource.RLIM_INFINITY:  # already stricter: keep it
                soft, hard = min(soft, ceiling), min(hard, ceiling)
            resource.setrlimit(kind, (soft, hard))
            applied = resource.getrlimit(kind) == (soft, hard)
        except (AttributeError, OSError, ValueError):
            applied = False
        if not applied:
            missing.append(name)
    return missing


def refuse(event, args):
    """The audit hook."""
    if event.startswith(REFUSED_EVENTS) or (
        event == "import" and str(args[0]).partition(".")[0] in ("ctypes", "_ctypes")
    ):
        raise PermissionError(event)


def storable(text):
    """`text` without what Postgres or UTF-8 refuses: NUL, lone surrogates."""
    return text.replace("\x00", "").encode("utf-8", "replace").decode("utf-8")


def extract(data, max_pages, max_chars):
    """`{status, pages, text}` of the PDF `data`: plain text only, page by
    page until `max_chars`. No outline, form, picture, embedded file, metadata
    or decryption."""
    for name in UNUSED_PACKAGES:
        sys.modules[name] = None  # an import raises ImportError
    from pypdf import PdfReader

    class Encrypted(Exception):
        pass

    class Reader(PdfReader):
        def _handle_encryption(self, password):
            # pypdf would try the empty password here.
            raise Encrypted

    try:
        reader = Reader(io.BytesIO(data), strict=False)
    except Encrypted:
        return {"status": ENCRYPTED}
    if reader.is_encrypted:
        return {"status": ENCRYPTED}
    pages = len(reader.pages)
    if pages > max_pages:
        return {"status": TOO_MANY_PAGES}
    text = ""
    for page in reader.pages:
        page_text = storable(page.extract_text()).strip()
        if page_text:
            text += (PAGE_SEPARATOR if text else "") + page_text
        if len(text) > max_chars:
            break
    if not text:
        return {"status": NO_TEXT}
    return {"status": OK, "pages": pages, "text": text[: max_chars + 1]}


def main(parse=extract):
    """`parse` is replaced only by the tests (a hostile parser)."""
    timeout, memory_mb, max_pages, max_chars = (int(value) for value in sys.argv[1:5])
    set_alarm(timeout + 2)
    os.environ.clear()
    missing = apply_limits(timeout, memory_mb)
    result = {"limits_missing": missing}
    refused = bool(set(missing) - tolerated_limits(sys.platform))
    if not refused:
        sys.addaudithook(refuse)
        try:
            result.update(parse(sys.stdin.buffer.read(), max_pages, max_chars))
        except MemoryError:
            os._exit(EXIT_MEMORY)
    try:
        # UTF-8, not \\u escapes: at most 6 bytes per character.
        sys.stdout.buffer.write(json.dumps(result, ensure_ascii=False).encode("utf-8"))
        sys.stdout.buffer.flush()
    except MemoryError:
        os._exit(EXIT_MEMORY)
    if refused:
        sys.exit(EXIT_LIMITS)


if __name__ == "__main__":
    main()
