"""The email adapter (Phase 16 D6, N4, ADR-020): IMAP in, SMTP replies out.

Receive side -- `manage.py run_channels` asks `session_mode(account)`:

- `stream` (Phase 20 D7, ADR-024 decision 6; the default): one session
  thread (`run_session`, under the account's advisory lock) keeps an IMAP
  IDLE (RFC 2177) connection: fetch past the cursor, `IDLE`, wait for an
  untagged `EXISTS`/`RECENT`, `DONE`, fetch again -- re-armed every
  `IDLE_REARM_SECONDS` (25 minutes, under RFC 2177's 29) and fetching at
  least every `IDLE_SAFETY_POLL_SECONDS` (10 minutes). Python 3.12's
  `imaplib` has no IDLE, so it is spoken here on imaplib's documented
  `send()`/`socket()` plus `selectors`; the comment above
  `drain_buffered` says why no timeout is ever put on imaplib's file.
- `poll`: `poll_once(account)` every `poll_interval_seconds` (2 minutes) --
  when the owner set `idle: "off"`, for 24 h after the server's
  `CAPABILITY` lacked `IDLE`, and for 1 h after three sessions in a row
  failed before IDLE was ever confirmed.

Both:

- IMAP over TLS only (`imaplib.IMAP4_SSL` with the default SSL context:
  certificate and hostname checked), one owner-chosen folder, opened
  read-only and fetched with `BODY.PEEK` (nothing is marked read, moved or
  deleted).
- The cursor is `(UIDVALIDITY, last UID)` in `ChannelAccount.state`. The
  first poll, a changed UIDVALIDITY or changed settings only **baseline**
  the cursor at the folder's current end: old mail is never answered. The
  cursor moves past a message only after `accept_envelope` committed it
  (or after it was dropped), so a crash re-reads it and the
  `InboundMessage` dedupe row (keyed on the Message-ID, else on
  `uid:<validity>:<uid>`) drops the copy.
- Dropped before anything is stored (`screen`): no single From address;
  `Auto-Submitted` other than `no`, `Precedence: bulk/list/junk`, any
  `List-Id`, mail from the account's own address (the loop guard); a
  sender that is neither a paired (unrevoked) peer nor an address with a
  pending owner-started pairing request (silence, never a reply); and
  (N4) mail whose provider `Authentication-Results` shows no `dkim=pass`
  or `spf=pass` aligned with the sender's domain. When the header is
  absent the mail is accepted and `state.email_auth_results_absent` is set
  so preflight WARNs.
- The envelope carries the subject and the first 2 000 characters of the
  text/plain part (HTML stripped when there is only HTML; attachments are
  never read). The pipeline puts both into a fenced untrusted-data block;
  the turn's user text is a fixed stub.

Send side -- `send_reply`: SMTP over TLS only (implicit TLS, or STARTTLS
that must be offered and must succeed; never plaintext), to the paired
address only (the envelope recipient is exactly `external_id`; Reply-To,
From and Cc of the inbound mail are never read), with
`Auto-Submitted: auto-replied`, `In-Reply-To`/`References` and a sanitised
`Re:` subject. `send` (a message Friday would start itself) is refused:
that is D7's gated `channel_send`, which calls `send_new` instead (Phase 20
D6, ADR-024 decision 6): a **new** message to the same paired address only,
`Auto-Submitted: auto-generated`, no `In-Reply-To`, no Cc/Bcc/Reply-To,
text/plain, the sanitised single-line subject the owner saw on the card.
Both share the recipient refusal (not a clean single address, or the
account's own address -> `refused`) and the TLS-only `_deliver`.

No address, subject, body, password or provider text reaches a log line,
an exception or an audit row here: failures are closed codes. Tests inject
`imap_factory` / `smtp_factory`; under `CHANNELS_BLOCK_NETWORK` the
defaults refuse to dial.
"""

import imaplib
import logging
import re
import selectors
import smtplib
import socket
import ssl
import time
import unicodedata
from datetime import timedelta
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import formatdate, getaddresses, make_msgid
from html.parser import HTMLParser

from django.db import DatabaseError, transaction
from django.utils import timezone

from channels.adapters.base import ChannelAdapter, ChannelError, SendFailed
from channels.adapters.network import network_blocked
from channels.adapters.vault import vault_secret
from channels.email_config import (
    ENCODED_WORD_MARKER,
    IDLE_OFF,
    NEW_SUBJECT_DEFAULT,
    NEW_SUBJECT_MAX_CHARS,
    SECURITY_SSL,
    SECURITY_STARTTLS,
    STATE_AUTH_ABSENT,
    STATE_IDLE_BACKOFF_UNTIL,
    STATE_IDLE_FAILURES,
    STATE_IDLE_UNSUPPORTED_UNTIL,
    STATE_LAST_UID,
    STATE_UIDVALIDITY,
    account_settings,
    clean_address,
    clean_new_subject,
    connection_settings,
    masked,
    state_instant,
)
from channels.envelope import Envelope
from core.channels import CHANNEL_EMAIL

logger = logging.getLogger(__name__)

POLL_INTERVAL_SECONDS = 120
# A mail that failed to store this many polls in a row is skipped.
MAX_STORE_FAILURES = 5
STATE_FAIL_UID = "email_fail_uid"
STATE_FAIL_COUNT = "email_fail_count"
IO_TIMEOUT_SECONDS = 30
# At most this many new messages per poll (the rest wait for the next one).
MAX_MESSAGES_PER_POLL = 20
# Only the first part of a message is fetched: enough for its headers and
# text part, never a whole attachment.
FETCH_BYTES = 256 * 1024
BODY_MAX_CHARS = 2000
SUBJECT_MAX_CHARS = 255
REPLY_SUBJECT_MAX_CHARS = 200
EMPTY_REPLY = "(empty reply)"

# Phase 20 D7: IMAP IDLE (RFC 2177).
# The selector tick: `session.stop` is checked at least this often.
IDLE_READ_TICK_SECONDS = 30
# IDLE is ended and re-armed this often (RFC 2177: below 29 minutes).
# With the defaults this bound never fires: the safety fetch below ends
# every IDLE after at most 10 minutes first, so the effective re-arm is
# every `IDLE_SAFETY_POLL_SECONDS`. It stays as the RFC's guard should the
# safety interval ever be raised past it.
IDLE_REARM_SECONDS = 1500
# A fetch runs at least this often even without a notification.
IDLE_SAFETY_POLL_SECONDS = 600
# A server line longer than this ends the session.
IDLE_LINE_MAX_BYTES = 8 * 1024
# The server's CAPABILITY lacked IDLE: poll for this long.
IDLE_UNSUPPORTED_SECONDS = 24 * 3600
# This many sessions in a row ended before IDLE was confirmed: poll for
# `IDLE_BACKOFF_SECONDS`.
IDLE_EARLY_FAILURES = 3
IDLE_BACKOFF_SECONDS = 3600
# Session outcomes that switch the account to polling, not failures.
IDLE_FALLBACK_OUTCOMES = frozenset({"idle_unsupported"})
_NOTIFY_RE = re.compile(rb"^\* \d+ (?:EXISTS|RECENT)$", re.IGNORECASE)
_IGNORED_UNTAGGED_RE = re.compile(rb"^\* (?:OK|NO)\b|^\* \d+ (?:EXPUNGE|FETCH)\b", re.IGNORECASE)
_BYE_RE = re.compile(rb"^\* BYE\b", re.IGNORECASE)

_MESSAGE_ID_RE = re.compile(r"^<[\x21-\x3b\x3d\x3f-\x7e]{1,240}>$")  # no <, >, space or CTLs
_UIDVALIDITY_RE = re.compile(rb"\bUIDVALIDITY\s+(\d+)")
_UIDNEXT_RE = re.compile(rb"\bUIDNEXT\s+(\d+)")
_UID_RE = re.compile(rb"\bUID\s+(\d+)")


# --- parsing and screening (pure) ---


def _clean_line(value, limit):
    """Control/format characters dropped, whitespace collapsed, bounded."""
    if not isinstance(value, str):
        return ""
    kept = "".join(
        " " if ch.isspace() else ch
        for ch in value
        if ch.isspace() or not unicodedata.category(ch).startswith("C")
    )
    return " ".join(kept.split())[:limit]


def single_sender(message):
    """The one lowercased From address, or None (none, several, invalid)."""
    values = message.get_all("From") or []
    if len(values) != 1:
        return None
    pairs = getaddresses([str(values[0])])
    addresses = [addr for _name, addr in pairs if addr]
    if len(addresses) != 1:
        return None
    return clean_address(addresses[0])


def is_automated(message):
    """The loop guard: auto-submitted, bulk/list/junk, or list mail."""
    auto = str(message.get("Auto-Submitted", "") or "").split(";", 1)[0].strip().lower()
    if auto and auto != "no":
        return True
    precedence = str(message.get("Precedence", "") or "").strip().lower()
    if precedence in ("bulk", "list", "junk"):
        return True
    return message.get("List-Id") is not None


_COMMENT_RE = re.compile(r"\([^()]*\)")
_METHOD_RE = re.compile(r"^\s*(dkim|spf)\s*=\s*([a-z]+)\b(.*)$", re.IGNORECASE | re.DOTALL)
_PROP_RE = re.compile(r"\b(header\.d|header\.i|smtp\.mailfrom)\s*=\s*([^\s;]+)", re.IGNORECASE)


def _domain_of(value):
    value = value.strip().strip('"').lower().rstrip(".")
    if "@" in value:
        value = value.rsplit("@", 1)[1]
    return value


def aligned(domain, sender_domain):
    """Relaxed alignment: equal, or one a subdomain of the other (never a
    single-label domain)."""
    if not domain or "." not in domain:
        return False
    return (
        domain == sender_domain
        or sender_domain.endswith("." + domain)
        or domain.endswith("." + sender_domain)
    )


def auth_verdict(message, sender_domain, authserv_id=""):
    """N4: `pass`, `fail` or `absent`. Only the receiving provider's header
    counts -- the one whose authserv-id is `authserv_id` when the owner set
    it, else the topmost (the last one added, by the receiving server); a
    sender can forge headers further down."""
    headers = [str(h) for h in (message.get_all("Authentication-Results") or [])]
    if not headers:
        return "absent"
    if authserv_id:
        wanted = authserv_id.strip().lower()
        headers = [h for h in headers if h.split(";", 1)[0].strip().lower().split()[:1] == [wanted]]
        if not headers:
            return "fail"  # the provider always stamps; a missing stamp is suspicious
    else:
        headers = headers[:1]
    text = _COMMENT_RE.sub(" ", " ".join(headers[0].split()))
    for resinfo in text.split(";")[1:]:
        match = _METHOD_RE.match(resinfo)
        if not match or match.group(2).lower() != "pass":
            continue
        method = match.group(1).lower()
        for prop, value in _PROP_RE.findall(match.group(3)):
            prop = prop.lower()
            if method == "dkim" and prop in ("header.d", "header.i"):
                if aligned(_domain_of(value), sender_domain):
                    return "pass"
            if method == "spf" and prop == "smtp.mailfrom":
                if aligned(_domain_of(value), sender_domain):
                    return "pass"
    return "fail"


class _TextExtractor(HTMLParser):
    _SKIP = frozenset({"script", "style", "head", "title"})
    _BREAK = frozenset({"br", "p", "div", "li", "tr", "h1", "h2", "h3", "h4", "blockquote"})

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self._skipping = 0

    def handle_starttag(self, tag, attrs):
        if tag in self._SKIP:
            self._skipping += 1
        elif tag in self._BREAK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self._SKIP and self._skipping:
            self._skipping -= 1

    def handle_data(self, data):
        if not self._skipping:
            self.parts.append(data)


def strip_html(html):
    parser = _TextExtractor()
    try:
        parser.feed(html)
        parser.close()
    except Exception:  # noqa: BLE001 -- a malformed page yields what was read
        pass
    return "".join(parser.parts)


def _normalise_body(text):
    text = "".join(
        ch
        for ch in text.replace("\r\n", "\n").replace("\r", "\n")
        if ch in "\n\t" or not unicodedata.category(ch).startswith("C")
    )
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()[:BODY_MAX_CHARS]


def body_excerpt(message):
    """The first `BODY_MAX_CHARS` of the text/plain part, else of the HTML
    part with its markup stripped; attachments are never read."""
    for preference, convert in (("plain", None), ("html", strip_html)):
        try:
            part = message.get_body(preferencelist=(preference,))
            if part is None:
                continue
            content = part.get_content()
        except (LookupError, ValueError, AttributeError, TypeError):
            continue
        if not isinstance(content, str):
            continue
        return _normalise_body(convert(content) if convert else content)
    return ""


def message_key(message, uidvalidity, uid):
    """The dedupe key: the Message-ID when well formed, else the IMAP id."""
    value = str(message.get("Message-ID", "") or "").strip()
    if _MESSAGE_ID_RE.match(value):
        return value
    return f"uid:{uidvalidity}:{uid}"


def parse(raw):
    return BytesParser(policy=policy.default).parsebytes(raw)


def reply_subject(subject):
    cleaned = _clean_line(subject, REPLY_SUBJECT_MAX_CHARS)
    if not cleaned:
        return "Re: (no subject)"
    if cleaned.lower().startswith("re:"):
        return cleaned
    return f"Re: {cleaned}"[: REPLY_SUBJECT_MAX_CHARS + 4]


# --- network seams ---


class _PinnedIMAP4SSL(imaplib.IMAP4_SSL):
    """IMAP over TLS to a pinned public address; SNI and certificate checks
    stay on the host name (review fix 1: no DNS rebinding)."""

    def __init__(self, host, port, *, address, ssl_context, timeout):
        self._pinned_address = address
        super().__init__(host, port, ssl_context=ssl_context, timeout=timeout)

    def _create_socket(self, timeout):
        sock = socket.create_connection((self._pinned_address, self.port), timeout)
        return self.ssl_context.wrap_socket(sock, server_hostname=self.host)


class _PinnedSMTP(smtplib.SMTP):
    """SMTP (then STARTTLS, verified against `_host`) to a pinned address."""

    def __init__(self, host, port, *, address, timeout):
        self._pinned_address = address
        super().__init__(host, port, timeout=timeout)

    def _get_socket(self, host, port, timeout):
        return socket.create_connection((self._pinned_address, port), timeout, self.source_address)


class _PinnedSMTPSSL(smtplib.SMTP_SSL):
    """SMTP over implicit TLS to a pinned address; SNI on the host name."""

    def __init__(self, host, port, *, address, context, timeout):
        self._pinned_address = address
        super().__init__(host, port, context=context, timeout=timeout)

    def _get_socket(self, host, port, timeout):
        sock = socket.create_connection((self._pinned_address, port), timeout, self.source_address)
        return self.context.wrap_socket(sock, server_hostname=self._host)


def _default_imap(host, port, *, ssl_context, timeout):
    from channels.hosts import public_address

    address = public_address(host)  # resolved now, every answer public
    if network_blocked():
        raise ConnectionRefusedError("network blocked")
    return _PinnedIMAP4SSL(host, port, address=address, ssl_context=ssl_context, timeout=timeout)


def _default_smtp(host, port, *, security, ssl_context, timeout):
    from channels.hosts import public_address

    address = public_address(host)
    if network_blocked():
        raise ConnectionRefusedError("network blocked")
    if security == SECURITY_SSL:
        return _PinnedSMTPSSL(host, port, address=address, context=ssl_context, timeout=timeout)
    return _PinnedSMTP(host, port, address=address, timeout=timeout)


def _io_code(exc):
    """A closed code for a connection-level failure; never its text."""
    if isinstance(exc, ssl.SSLError | ssl.CertificateError):
        return "tls_failed"
    if isinstance(exc, TimeoutError):
        return "timeout"
    if isinstance(exc, OSError):
        return "network"
    return "refused"


def _quote_folder(folder):
    return '"' + folder.replace("\\", "\\\\").replace('"', '\\"') + '"'


# --- IMAP IDLE (Phase 20 D7, RFC 2177) ---
#
# Why no timeout ever goes on imaplib's file object: imaplib reads through
# `sock.makefile("rb")`, and CPython's `socket.SocketIO.readinto` sets
# `_timeout_occurred` on the first `socket.timeout`; every later read then
# raises `OSError("cannot read from timed out object")`. A quiet IDLE tick
# done that way would kill the connection. Instead:
#   1. `drain_buffered` empties what imaplib already buffered, with the
#      socket briefly non-blocking (EAGAIN is swallowed by SocketIO without
#      setting the flag; over TLS `SSLWantReadError` propagates out of
#      `read1()` without poisoning the file).
#   2. While idling, `_IdleReader` reads the raw socket itself: TLS-pending
#      bytes first, then a `selectors` wait of at most one tick, then `recv`.
#      The socket stays blocking with no timeout; the selector is the tick.
#   3. After `DONE` and the tagged OK, untagged bytes left in `_IdleReader`
#      are dropped (the fetch that follows reads the folder anyway), so
#      imaplib's file starts the next command empty; commands go back
#      through imaplib with `IO_TIMEOUT_SECONDS` restored.
#   4. The runner's stop shuts the socket down (`StreamSession`), so a stop
#      never waits for the tick.

_NOTHING_BUFFERED = (BlockingIOError, ssl.SSLWantReadError, ssl.SSLWantWriteError)


def drain_buffered(conn):
    """The bytes imaplib's file already holds or can read without blocking
    (an unsolicited `* n EXISTS`), else b"". Never blocks; leaves the
    socket's timeout as it found it. Over `IDLE_LINE_MAX_BYTES` ends the
    session (`line_too_long`)."""
    sock = conn.socket()
    timeout = sock.gettimeout()
    chunks = []
    total = 0
    sock.setblocking(False)
    try:
        while total <= IDLE_LINE_MAX_BYTES:
            try:
                chunk = conn.file.read1(IDLE_LINE_MAX_BYTES)
            except _NOTHING_BUFFERED:
                break  # TLS: nothing decrypted and nothing on the wire
            if not chunk:
                break  # plain TCP: SocketIO swallowed EAGAIN
            chunks.append(chunk)
            total += len(chunk)
    finally:
        sock.settimeout(timeout)
    if total > IDLE_LINE_MAX_BYTES:
        raise ChannelError("line_too_long")
    return b"".join(chunks)


class _IdleReader:
    """Lines from the raw (blocking, timeout-free) socket while idling."""

    def __init__(self, sock):
        self._sock = sock
        self._buffer = bytearray()
        self._selector = selectors.DefaultSelector()
        self._selector.register(sock, selectors.EVENT_READ)

    def close(self):
        self._selector.close()

    def discard(self):
        """Drop what is buffered; returns whether anything was."""
        dropped = bool(self._buffer)
        self._buffer.clear()
        return dropped

    def read_line(self, wait):
        """One line without its CRLF, or None when no line completed within
        a `wait`-second select. Raises `ChannelError` on EOF or a line over
        `IDLE_LINE_MAX_BYTES`."""
        while True:
            end = self._buffer.find(b"\n")
            if end >= 0:
                line = bytes(self._buffer[: end + 1])
                del self._buffer[: end + 1]
                if len(line) > IDLE_LINE_MAX_BYTES:
                    raise ChannelError("line_too_long")
                return line.rstrip(b"\r\n")
            if len(self._buffer) > IDLE_LINE_MAX_BYTES:
                raise ChannelError("line_too_long")
            pending = getattr(self._sock, "pending", None)
            ready = pending() if pending is not None else 0
            if not ready:
                # Decrypted TLS bytes are invisible to select: only wait
                # when none are pending.
                if not self._selector.select(max(0.0, wait)):
                    return None
                ready = IDLE_LINE_MAX_BYTES
            # This recv alone is non-blocking (it is Friday's own call, not
            # imaplib's file, so nothing can be poisoned): a readable TLS
            # socket may hold only a non-data record (a session ticket, a
            # key update) and a blocking recv would then outlive the tick.
            self._sock.setblocking(False)
            try:
                chunk = self._sock.recv(min(ready, IDLE_LINE_MAX_BYTES))
            except _NOTHING_BUFFERED:
                continue
            finally:
                self._sock.setblocking(True)
            if not chunk:
                raise ChannelError("closed")
            self._buffer += chunk


def _idle_line(line, tag):
    """`continuation`, `notify`, `ignore`, `tagged_ok`, or a closed failure
    code for a line read while idling."""
    if line.startswith(b"+"):
        return "continuation"
    if _NOTIFY_RE.match(line):
        return "notify"
    if _BYE_RE.match(line):
        return "server_bye"
    if _IGNORED_UNTAGGED_RE.match(line):
        return "ignore"
    head = tag.encode("ascii") + b" "
    if line.startswith(head):
        status = line[len(head) :].split(b" ", 1)[0].upper()
        return "tagged_ok" if status == b"OK" else "idle_refused"
    return "unexpected_response"


class EmailAdapter(ChannelAdapter):
    kind = CHANNEL_EMAIL
    pollable = True
    poll_interval_seconds = POLL_INTERVAL_SECONDS
    # Phase 20 D7: outcomes of `run_session` that mean "poll now", not a
    # failure (the runner books them without a backoff).
    fallback_outcomes = IDLE_FALLBACK_OUTCOMES

    def __init__(self, *, imap_factory=None, smtp_factory=None, monotonic=time.monotonic):
        self._imap_factory = imap_factory or _default_imap
        self._smtp_factory = smtp_factory or _default_smtp
        # Schedules the IDLE re-arm and safety fetch (tests: a fake clock);
        # I/O deadlines always use the real clock.
        self._monotonic = monotonic

    # --- receive ---

    def session_mode(self, account):
        """Phase 20 D7: `stream` (an IDLE session) unless the owner set
        `idle: "off"`, the account is not configured, or a fallback window
        (`idle_unsupported`, early-failure backoff) is still open."""
        settings_ = account_settings(account)
        if settings_ is None or settings_["idle"] == IDLE_OFF:
            return "poll"
        now = timezone.now()
        for key in (STATE_IDLE_UNSUPPORTED_UNTIL, STATE_IDLE_BACKOFF_UNTIL):
            until = state_instant(account, key)
            if until is not None and until > now:
                return "poll"
        return "stream"

    def _connect(self, settings_):
        try:
            return self._imap_factory(
                settings_["imap_host"],
                settings_["imap_port"],
                ssl_context=ssl.create_default_context(),
                timeout=IO_TIMEOUT_SECONDS,
            )
        except ChannelError:
            raise
        except Exception as exc:  # noqa: BLE001 -- closed code only
            raise ChannelError(_io_code(exc)) from None

    def poll_once(self, account):
        """Read new mail in the account's folder. Returns the number of
        messages the cursor moved past. Raises `ChannelError`."""
        settings_ = account_settings(account)
        if settings_ is None:
            raise ChannelError("not_configured")
        password = vault_secret(account, "imap_password")
        conn = self._connect(settings_)
        try:
            return self._poll(conn, account, settings_, password)
        except ChannelError:
            raise
        except imaplib.IMAP4.error:
            raise ChannelError("refused") from None
        except Exception as exc:  # noqa: BLE001 -- closed code only
            raise ChannelError(_io_code(exc)) from None
        finally:
            try:
                conn.logout()
            except Exception:  # noqa: BLE001,S110 -- the session is over either way
                pass

    def _poll(self, conn, account, settings_, password):
        folder = self._open(conn, settings_, password)
        return self._fetch_new(conn, account, settings_, folder)

    @staticmethod
    def _open(conn, settings_, password):
        """Log in and select the folder read-only; returns the quoted folder."""
        try:
            conn.login(settings_["username"], password)
        except imaplib.IMAP4.error:
            raise ChannelError("auth_failed") from None
        folder = _quote_folder(settings_["folder"])
        typ, _ = conn.select(folder, readonly=True)
        if typ != "OK":
            raise ChannelError("folder_missing")
        return folder

    def _fetch_new(self, conn, account, settings_, folder):
        """Fetch past the `(UIDVALIDITY, last UID)` cursor on an open
        connection; returns the number of messages the cursor moved past."""
        typ, data = conn.status(folder, "(UIDVALIDITY UIDNEXT)")
        status_line = b" ".join(d for d in (data or []) if isinstance(d, bytes))
        validity = _UIDVALIDITY_RE.search(status_line)
        uid_next = _UIDNEXT_RE.search(status_line)
        if typ != "OK" or validity is None or uid_next is None:
            raise ChannelError("bad_response")
        uidvalidity, uidnext = int(validity.group(1)), int(uid_next.group(1))

        state = account.state or {}
        last_uid = state.get(STATE_LAST_UID)
        if state.get(STATE_UIDVALIDITY) != uidvalidity or not isinstance(last_uid, int):
            # First poll, a renumbered folder or new settings: start at the
            # folder's end -- never answer the backlog.
            baseline = {STATE_UIDVALIDITY: uidvalidity, STATE_LAST_UID: uidnext - 1}
            self._save(account, settings_, baseline)
            return 0

        typ, data = conn.uid("SEARCH", None, f"UID {last_uid + 1}:*")
        if typ != "OK":
            raise ChannelError("bad_response")
        uids = sorted(
            {
                int(token)
                for chunk in (data or [])
                if isinstance(chunk, bytes)
                for token in chunk.split()
                if token.isdigit() and int(token) > last_uid
            }
        )[:MAX_MESSAGES_PER_POLL]
        consumed = 0
        for uid in uids:
            raw = self._fetch(conn, uid)
            cursor = {STATE_LAST_UID: uid, STATE_FAIL_UID: None, STATE_FAIL_COUNT: 0}
            if raw is not None:
                try:
                    self._ingest(account, settings_, raw, uidvalidity, uid)
                except Exception as exc:
                    if not self._give_up(account, settings_, uid, exc):
                        raise  # held: the next poll tries this mail again
            # Moved only after the envelope committed (or was dropped, or
            # given up on after MAX_STORE_FAILURES).
            if not self._save(account, settings_, cursor):
                break  # the owner changed the settings meanwhile
            consumed += 1
        return consumed

    # --- IDLE session (Phase 20 D7) ---

    def run_session(self, account, session):
        """One IMAP IDLE connection, run by the runner's session thread
        under the account's advisory lock until `session.stop`. Returns
        `stopped` or `idle_unsupported`; raises `ChannelError` with a closed
        code. A session that ends before IDLE was ever confirmed counts
        towards the 1 h poll fallback."""
        settings_ = account_settings(account)
        if settings_ is None:
            raise ChannelError("not_configured")
        progress = {"idled": False}
        try:
            return self._idle_session(account, settings_, session, progress)
        except ChannelError:
            if session.stop.is_set():
                return "stopped"  # the runner shut the socket down
            if not progress["idled"]:
                self._idle_failed(account, settings_)
            raise

    def _idle_session(self, account, settings_, session, progress):
        password = vault_secret(account, "imap_password")
        conn = self._connect(settings_)
        attach = getattr(session, "attach_socket", None)
        try:
            if attach is not None:
                attach(conn.socket())
            folder = self._open(conn, settings_, password)
            if not self._offers_idle(conn):
                until = timezone.now() + timedelta(seconds=IDLE_UNSUPPORTED_SECONDS)
                self._save(
                    account,
                    settings_,
                    {STATE_IDLE_UNSUPPORTED_UNTIL: until.isoformat(), STATE_IDLE_FAILURES: 0},
                )
                logger.info("email idle unsupported by the server; polling")
                return "idle_unsupported"
            fetch_due = True
            last_fetch = self._monotonic()
            rounds = 0
            while not session.stop.is_set():
                if fetch_due:
                    self._fetch_new(conn, account, settings_, folder)
                    # imaplib keeps unsolicited untagged answers forever
                    # otherwise; nothing here reads them.
                    untagged = getattr(conn, "untagged_responses", None)
                    if isinstance(untagged, dict):
                        untagged.clear()
                    session.mark_ok()
                    last_fetch = self._monotonic()
                    if session.stop.is_set():
                        break
                    if self._settings_changed(account, settings_):
                        # The owner edited the connection: a new session
                        # (the runner restarts a healthy one at once).
                        return "reconnect"
                if drain_buffered(conn):
                    # Something arrived after the last tagged answer (an
                    # unsolicited EXISTS): fetch first, skip IDLE this round.
                    fetch_due = True
                    continue
                rounds += 1
                reason = self._idle_round(
                    conn, account, settings_, session, f"FIDLE{rounds}", last_fetch, progress
                )
                fetch_due = reason in ("notify", "safety")
            return "stopped"
        except ChannelError:
            raise
        except imaplib.IMAP4.error:
            raise ChannelError("refused") from None
        except Exception as exc:  # noqa: BLE001 -- closed code only
            raise ChannelError(_io_code(exc)) from None
        finally:
            if attach is not None:
                attach(None)
            try:
                if progress.get("in_idle"):
                    # Ended inside IDLE: the server may ignore anything but
                    # DONE, so LOGOUT could wait out its timeout. Close.
                    conn.shutdown()
                else:
                    conn.socket().settimeout(IO_TIMEOUT_SECONDS)
                    conn.logout()
            except Exception:  # noqa: BLE001,S110 -- the session is over either way
                pass

    @staticmethod
    def _settings_changed(account, settings_):
        from channels.models import ChannelAccount

        fresh = ChannelAccount.objects.filter(pk=account.pk).first()
        if fresh is None:
            return True
        return connection_settings(account_settings(fresh)) != connection_settings(settings_)

    @staticmethod
    def _offers_idle(conn):
        typ, data = conn.capability()
        if typ != "OK":
            raise ChannelError("bad_response")
        tokens = b" ".join(d for d in (data or []) if isinstance(d, bytes)).upper().split()
        return b"IDLE" in tokens

    def _idle_round(self, conn, account, settings_, session, tag, last_fetch, progress):
        """`<tag> IDLE`, wait, `DONE`, tagged OK. Returns why it ended:
        `notify` (EXISTS/RECENT), `rearm`, `safety` or `stopped`."""
        sock = conn.socket()
        reader = _IdleReader(sock)
        sock.settimeout(None)  # blocking, no timeout: the selector ticks
        try:
            progress["in_idle"] = True
            conn.send(f"{tag} IDLE\r\n".encode("ascii"))
            reason = None
            deadline = time.monotonic() + IO_TIMEOUT_SECONDS
            while True:
                kind = _idle_line(self._line_before(reader, deadline), tag)
                if kind == "continuation":
                    break
                if kind == "notify":
                    reason = "notify"
                elif kind != "ignore":
                    raise ChannelError(kind if kind != "tagged_ok" else "unexpected_response")
            if not progress["idled"]:
                progress["idled"] = True
                if (account.state or {}).get(STATE_IDLE_FAILURES):
                    self._save(account, settings_, {STATE_IDLE_FAILURES: 0})
            session.mark_ok()
            started = self._monotonic()
            while reason is None:
                if session.stop.is_set():
                    reason = "stopped"
                    break
                now = self._monotonic()
                if now - started >= IDLE_REARM_SECONDS:
                    reason = "rearm"
                    break
                if now - last_fetch >= IDLE_SAFETY_POLL_SECONDS:
                    reason = "safety"
                    break
                line = reader.read_line(IDLE_READ_TICK_SECONDS)
                # A quiet IDLE is a healthy one: stamp `last_ok_at` (at
                # most once a minute, `StreamSession.mark_ok`) so the
                # 10-minute `channels_poll` row never calls it stale
                # between safety fetches.
                session.mark_ok()
                if line is None:
                    continue
                kind = _idle_line(line, tag)
                if kind == "notify":
                    reason = "notify"
                elif kind != "ignore":
                    raise ChannelError(kind if kind != "tagged_ok" else "unexpected_response")
            conn.send(b"DONE\r\n")
            deadline = time.monotonic() + IO_TIMEOUT_SECONDS
            while True:
                kind = _idle_line(self._line_before(reader, deadline), tag)
                if kind == "tagged_ok":
                    break
                if kind == "notify":
                    if reason != "stopped":
                        reason = "notify"
                elif kind != "ignore":
                    raise ChannelError(kind if kind != "continuation" else "unexpected_response")
            progress["in_idle"] = False
            # Anything after the tagged OK is dropped: the next command
            # starts on an empty imaplib file. Dropped bytes may hold an
            # `* n EXISTS` that came in the same read, so they mean "fetch".
            if reader.discard() and reason == "rearm":
                reason = "notify"
            return reason
        finally:
            reader.close()
            try:
                sock.settimeout(IO_TIMEOUT_SECONDS)
            except OSError:
                pass

    @staticmethod
    def _line_before(reader, deadline):
        """The next line before the real-clock `deadline`, else `timeout`."""
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ChannelError("timeout")
            line = reader.read_line(min(IDLE_READ_TICK_SECONDS, remaining))
            if line is not None:
                return line

    def _idle_failed(self, account, settings_):
        """A session ended before IDLE was ever confirmed: the third in a
        row switches the account to polling for `IDLE_BACKOFF_SECONDS`."""
        try:
            failures = (account.state or {}).get(STATE_IDLE_FAILURES, 0)
            failures = (failures if isinstance(failures, int) else 0) + 1
            if failures >= IDLE_EARLY_FAILURES:
                until = timezone.now() + timedelta(seconds=IDLE_BACKOFF_SECONDS)
                changes = {STATE_IDLE_BACKOFF_UNTIL: until.isoformat(), STATE_IDLE_FAILURES: 0}
                logger.warning("email idle failed %d times early; polling for 1 h", failures)
            else:
                changes = {STATE_IDLE_FAILURES: failures}
            self._save(account, settings_, changes)
        except Exception as exc:  # noqa: BLE001 -- the session's own code wins
            logger.warning("email idle fallback not recorded: error=%s", type(exc).__name__)

    def _give_up(self, account, settings_, uid, exc):
        """Review fix 2: one mail that keeps failing to store must not hold
        the cursor forever. Counts consecutive failures on the same UID;
        below `MAX_STORE_FAILURES` the failure holds the cursor (a transient
        error retries), at the limit the mail is skipped -- the error class
        logged, `channel.inbound.skipped` audited, never content."""
        from channels import trail

        state = account.state or {}
        same = state.get(STATE_FAIL_UID) == uid
        failures = (state.get(STATE_FAIL_COUNT, 0) if same else 0) + 1
        if failures < MAX_STORE_FAILURES:
            self._save(account, settings_, {STATE_FAIL_UID: uid, STATE_FAIL_COUNT: failures})
            return False
        logger.error(
            "email message skipped after %d failures: error=%s", failures, type(exc).__name__
        )
        trail.record(
            "channel.inbound.skipped", account=account, reason="store_failed", failures=failures
        )
        return True

    def _fetch(self, conn, uid):
        typ, data = conn.uid("FETCH", str(uid), f"(UID BODY.PEEK[]<0.{FETCH_BYTES}>)")
        if typ != "OK":
            # Review fix 3: a refused FETCH holds the cursor; only an OK
            # answer without the message (expunged meanwhile) skips it.
            raise ChannelError("bad_response")
        for item in data or []:
            if isinstance(item, tuple) and len(item) >= 2 and isinstance(item[1], bytes):
                found = _UID_RE.search(item[0] if isinstance(item[0], bytes) else b"")
                if found is None or int(found.group(1)) == uid:
                    return item[1]
        return None

    def _ingest(self, account, settings_, raw, uidvalidity, uid):
        from channels.ingest import EnvelopeRefused, accept_envelope

        try:
            envelope, reason = self.screen(account, settings_, parse(raw), uidvalidity, uid)
        except DatabaseError:
            raise  # review fix 7: a database failure holds the cursor
        except Exception as exc:  # noqa: BLE001 -- an unreadable mail is skipped
            logger.warning("email message skipped: reason=unparseable error=%s", type(exc).__name__)
            return
        if envelope is None:
            logger.info("email message dropped: reason=%s", reason)
            return
        try:
            accept_envelope(account, envelope)
        except EnvelopeRefused:
            logger.warning("email message refused: kind=%s", self.kind)

    def screen(self, account, settings_, message, uidvalidity, uid):
        """`(Envelope, None)` for a usable message, `(None, reason)` for a
        dropped one. `reason` is a closed code."""
        from channels import trail
        from channels.models import ChannelPeer, PairingRequest

        sender = single_sender(message)
        if sender is None:
            return None, "no_sender"
        if is_automated(message):
            return None, "automated"
        if sender == settings_["address"]:
            return None, "own_address"
        known = (
            ChannelPeer.objects.filter(
                account=account, external_id=sender, revoked_at__isnull=True
            ).exists()
            or PairingRequest.objects.filter(
                account=account,
                external_id=sender,
                status=PairingRequest.Status.PENDING,
                expires_at__gt=timezone.now(),
            ).exists()
        )
        if not known:
            return None, "unknown_sender"
        verdict = auth_verdict(message, sender.split("@", 1)[1], settings_["authserv_id"])
        if verdict == "fail":
            trail.record(
                "channel.email.auth_failed",
                account=account,
                peer=trail.peer_hash(account, sender),
            )
            return None, "auth_failed"
        self._save(account, settings_, {STATE_AUTH_ABSENT: verdict == "absent"})
        return (
            Envelope(
                external_id=sender,
                text=body_excerpt(message),
                message_id=message_key(message, uidvalidity, uid),
                is_direct=True,
                subject=_clean_line(str(message.get("Subject", "") or ""), SUBJECT_MAX_CHARS),
                display=masked(sender),
            ),
            None,
        )

    def _save(self, account, settings_, changes):
        """Merge `changes` into the account's state under a row lock -- only
        while its settings are still the ones this poll used (an owner edit
        resets the cursor and must win). Returns False when they changed.
        Only the connection settings count: an `idle` toggle (Phase 20 D7)
        never resets the cursor."""
        from channels.models import ChannelAccount

        with transaction.atomic():
            locked = ChannelAccount.objects.select_for_update().get(pk=account.pk)
            if connection_settings(account_settings(locked)) != connection_settings(settings_):
                return False
            state = {**(locked.state or {}), **changes}
            if state != (locked.state or {}):
                ChannelAccount.objects.filter(pk=account.pk).update(
                    state=state, updated_at=timezone.now()
                )
        account.state = state
        return True

    # --- send ---

    def send(self, account, external_id, text):
        # Replies go through `send_reply`; a message Friday starts itself
        # only through the gated `channel_send`, which calls `send_new`.
        raise SendFailed("reply_only")

    @staticmethod
    def _recipient(account, external_id):
        """The account's settings and the one envelope recipient: the paired
        address, cleaned, never the account's own (the loop guard)."""
        settings_ = account_settings(account)
        if settings_ is None:
            raise SendFailed("not_configured")
        to = clean_address(external_id)
        if to is None or to == settings_["address"]:
            raise SendFailed("refused")
        return settings_, to

    @staticmethod
    def _headers(settings_, to, *, subject, auto_submitted):
        message = EmailMessage(policy=policy.SMTP)
        message["From"] = settings_["address"]
        message["To"] = to
        message["Subject"] = subject
        message["Auto-Submitted"] = auto_submitted
        message["Date"] = formatdate(usegmt=True)
        message["Message-ID"] = make_msgid(domain=settings_["address"].split("@", 1)[1])
        return message

    def send_reply(self, account, external_id, text, *, in_reply_to="", subject=""):
        settings_, to = self._recipient(account, external_id)
        message = self._headers(
            settings_, to, subject=reply_subject(subject), auto_submitted="auto-replied"
        )
        if isinstance(in_reply_to, str) and _MESSAGE_ID_RE.match(in_reply_to):
            message["In-Reply-To"] = in_reply_to
            message["References"] = in_reply_to
        message.set_content(text or EMPTY_REPLY)
        self._deliver(settings_, self._password(account), message, to)

    def send_new(self, account, external_id, text, *, subject=NEW_SUBJECT_DEFAULT):
        """Phase 20 D6: a **new** message Friday starts itself, only after
        the owner approved the `channel_send` card on the web. Exactly one
        recipient (the paired address), `Auto-Submitted: auto-generated`
        (RFC 3834: not a reply), no In-Reply-To/References, no Cc/Bcc/
        Reply-To, text/plain only. Called once; never retried."""
        settings_, to = self._recipient(account, external_id)
        # The card refuses an encoded-word marker; defence in depth here:
        # "= ?" is never decoded by a mail client.
        subject = clean_new_subject(subject).replace(ENCODED_WORD_MARKER, "= ?")
        subject = subject[:NEW_SUBJECT_MAX_CHARS] or NEW_SUBJECT_DEFAULT
        message = self._headers(settings_, to, subject=subject, auto_submitted="auto-generated")
        message.set_content(text or EMPTY_REPLY)
        self._deliver(settings_, self._password(account), message, to)

    @staticmethod
    def _password(account):
        try:
            return vault_secret(account, "smtp_password")
        except ChannelError as exc:
            raise SendFailed(exc.code) from None

    def _deliver(self, settings_, password, message, to):
        context = ssl.create_default_context()
        try:
            conn = self._smtp_factory(
                settings_["smtp_host"],
                settings_["smtp_port"],
                security=settings_["smtp_security"],
                ssl_context=context,
                timeout=IO_TIMEOUT_SECONDS,
            )
        except ChannelError as exc:
            # The host guard's own closed code (e.g. `private_address`).
            raise SendFailed(exc.code) from None
        except Exception as exc:  # noqa: BLE001 -- closed code only
            raise SendFailed(_io_code(exc)) from None
        try:
            if settings_["smtp_security"] == SECURITY_STARTTLS:
                conn.ehlo()
                if not conn.has_extn("starttls"):
                    raise SendFailed("tls_unavailable")
                conn.starttls(context=context)
                conn.ehlo()
            conn.login(settings_["smtp_username"] or settings_["username"], password)
            # The envelope recipient is exactly the paired address.
            conn.send_message(message, from_addr=settings_["address"], to_addrs=[to])
        except SendFailed:
            raise
        except smtplib.SMTPAuthenticationError:
            raise SendFailed("auth_failed") from None
        except smtplib.SMTPNotSupportedError:
            raise SendFailed("tls_unavailable") from None
        except smtplib.SMTPException:
            raise SendFailed("refused") from None
        except Exception as exc:  # noqa: BLE001 -- closed code only
            raise SendFailed(_io_code(exc)) from None
        finally:
            try:
                conn.quit()
            except Exception:  # noqa: BLE001,S110 -- the send is decided either way
                pass
