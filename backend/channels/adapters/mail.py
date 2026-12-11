"""The email adapter (Phase 16 D6, N4, ADR-020): IMAP in, SMTP replies out.

Receive side -- `EmailAdapter.poll_once(account)`, run by `manage.py
run_channels` every `poll_interval_seconds` (2 minutes):

- IMAP over TLS only (`imaplib.IMAP4_SSL` with the default SSL context:
  certificate and hostname checked), one owner-chosen folder, opened
  read-only and fetched with `BODY.PEEK` (nothing is marked read, moved or
  deleted). Polling rather than IDLE: Python 3.12's `imaplib` has no IDLE,
  and an IDLE connection would need a streaming session thread (and a
  hand-rolled protocol loop re-armed every <29 minutes) for a channel
  whose replies are not chat-speed anyway.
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
import smtplib
import socket
import ssl
import unicodedata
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
    NEW_SUBJECT_DEFAULT,
    NEW_SUBJECT_MAX_CHARS,
    SECURITY_SSL,
    SECURITY_STARTTLS,
    STATE_AUTH_ABSENT,
    STATE_LAST_UID,
    STATE_UIDVALIDITY,
    account_settings,
    clean_address,
    clean_new_subject,
    masked,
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


class EmailAdapter(ChannelAdapter):
    kind = CHANNEL_EMAIL
    pollable = True
    poll_interval_seconds = POLL_INTERVAL_SECONDS

    def __init__(self, *, imap_factory=None, smtp_factory=None):
        self._imap_factory = imap_factory or _default_imap
        self._smtp_factory = smtp_factory or _default_smtp

    # --- receive ---

    def poll_once(self, account):
        """Read new mail in the account's folder. Returns the number of
        messages the cursor moved past. Raises `ChannelError`."""
        settings_ = account_settings(account)
        if settings_ is None:
            raise ChannelError("not_configured")
        password = vault_secret(account, "imap_password")
        try:
            conn = self._imap_factory(
                settings_["imap_host"],
                settings_["imap_port"],
                ssl_context=ssl.create_default_context(),
                timeout=IO_TIMEOUT_SECONDS,
            )
        except ChannelError:
            raise
        except Exception as exc:  # noqa: BLE001 -- closed code only
            raise ChannelError(_io_code(exc)) from None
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
        try:
            conn.login(settings_["username"], password)
        except imaplib.IMAP4.error:
            raise ChannelError("auth_failed") from None
        folder = _quote_folder(settings_["folder"])
        typ, _ = conn.select(folder, readonly=True)
        if typ != "OK":
            raise ChannelError("folder_missing")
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
        resets the cursor and must win). Returns False when they changed."""
        from channels.models import ChannelAccount

        with transaction.atomic():
            locked = ChannelAccount.objects.select_for_update().get(pk=account.pk)
            if account_settings(locked) != settings_:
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
