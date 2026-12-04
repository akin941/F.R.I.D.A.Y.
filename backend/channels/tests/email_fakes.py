"""A fake IMAP mailbox and SMTP server for the email adapter (Phase 16 D6).
No socket is opened: the adapter gets these through its injected
`imap_factory` / `smtp_factory`. Return shapes follow `imaplib`."""

import imaplib
import smtplib
from email.message import EmailMessage

import pytest
from cryptography.fernet import Fernet

from channels.adapters.mail import EmailAdapter
from channels.email_config import STATE_SETTINGS

OWN_ADDRESS = "friday@mine.dev"
PEER = "peer@example.com"
IMAP_PASSWORD = "imap-PASSWORD-canary-77"
SMTP_PASSWORD = "smtp-PASSWORD-canary-88"
GOOD_AUTH = (
    "mx.mine.dev; dkim=pass header.d=example.com header.s=s1; "
    "spf=pass smtp.mailfrom=peer@example.com"
)

SETTINGS = {
    "imap_host": "imap.mine.dev",
    "imap_port": 993,
    "username": "friday-user",
    "address": OWN_ADDRESS,
    "folder": "Friday Inbox",
    "smtp_host": "smtp.mine.dev",
    "smtp_port": 465,
    "smtp_security": "ssl",
}


def build_mail(
    *,
    sender=PEER,
    subject="Hello",
    body="Hi Friday",
    message_id="<m1@example.com>",
    auth=GOOD_AUTH,
    headers=(),
    html=None,
    attachment=None,
):
    message = EmailMessage()
    message["From"] = f"Peer Person <{sender}>"
    message["To"] = OWN_ADDRESS
    message["Subject"] = subject
    if message_id:
        message["Message-ID"] = message_id
    if auth:
        message["Authentication-Results"] = auth
    for name, value in headers:
        message[name] = value
    if html is not None:
        message.set_content(html, subtype="html")
    else:
        message.set_content(body)
    if attachment is not None:
        message.add_attachment(attachment, maintype="application", subtype="octet-stream")
    return bytes(message)


class Mailbox:
    """The server side: messages by UID, shared by every connection."""

    def __init__(self, messages=None, uidvalidity=7):
        self.messages = dict(messages or {})
        self.uidvalidity = uidvalidity
        self.login_ok = True
        self.folder_ok = True
        self.fetch_ok = True
        self.connections = []

    def add(self, raw):
        uid = max(self.messages, default=0) + 1
        self.messages[uid] = raw
        return uid

    def factory(self, host, port, *, ssl_context, timeout):
        conn = FakeImap(self, host, port, ssl_context)
        self.connections.append(conn)
        return conn


class FakeImap:
    def __init__(self, box, host, port, ssl_context):
        self.box = box
        self.host = host
        self.port = port
        self.ssl_context = ssl_context
        self.logins = []
        self.selected = None
        self.fetches = []
        self.logged_out = False

    def login(self, user, password):
        self.logins.append((user, password))
        if not self.box.login_ok:
            raise imaplib.IMAP4.error("[AUTHENTICATIONFAILED] provider text")
        return "OK", [b"logged in"]

    def select(self, folder, readonly=False):
        self.selected = (folder, readonly)
        return ("OK", [b"3"]) if self.box.folder_ok else ("NO", [b"no such folder"])

    def status(self, folder, items):
        uidnext = max(self.box.messages, default=0) + 1
        line = f"{folder} (UIDVALIDITY {self.box.uidvalidity} UIDNEXT {uidnext})"
        return "OK", [line.encode()]

    def uid(self, command, *args):
        if command == "SEARCH":
            low = int(args[-1].split()[1].split(":")[0])
            uids = [u for u in sorted(self.box.messages) if u >= low]
            if not uids and self.box.messages:
                uids = [max(self.box.messages)]  # IMAP's `n:*` quirk
            return "OK", [b" ".join(str(u).encode() for u in uids)]
        if command == "FETCH":
            uid = int(args[0])
            self.fetches.append((uid, args[1]))
            if not self.box.fetch_ok:
                return "NO", [b"server busy"]
            raw = self.box.messages.get(uid)
            if raw is None:
                return "OK", [None]
            head = f"{uid} (UID {uid} BODY[]<0> {{{len(raw)}}}".encode()
            return "OK", [(head, raw), b")"]
        raise AssertionError(command)

    def logout(self):
        self.logged_out = True
        return "BYE", [b""]


class SmtpServer:
    def __init__(self, *, starttls_offered=True, auth_ok=True):
        self.starttls_offered = starttls_offered
        self.auth_ok = auth_ok
        self.connections = []

    @property
    def sent(self):
        return [item for conn in self.connections for item in conn.sent]

    def factory(self, host, port, *, security, ssl_context, timeout):
        conn = FakeSmtp(self, host, port, security, ssl_context)
        self.connections.append(conn)
        return conn


class FakeSmtp:
    def __init__(self, server, host, port, security, ssl_context):
        self.server = server
        self.host = host
        self.port = port
        self.security = security
        self.ssl_context = ssl_context
        self.steps = []
        self.sent = []

    def ehlo(self):
        self.steps.append("ehlo")

    def has_extn(self, name):
        return name.lower() == "starttls" and self.server.starttls_offered

    def starttls(self, context=None):
        self.steps.append(("starttls", context))

    def login(self, user, password):
        self.steps.append(("login", user, password))
        if not self.server.auth_ok:
            raise smtplib.SMTPAuthenticationError(535, b"provider text")

    def send_message(self, message, from_addr=None, to_addrs=None):
        self.steps.append("send")
        self.sent.append((message, from_addr, list(to_addrs or [])))

    def quit(self):
        self.steps.append("quit")


@pytest.fixture
def mailbox():
    return Mailbox()


@pytest.fixture
def smtp():
    return SmtpServer()


@pytest.fixture
def email_adapter(mailbox, smtp):
    """The real EmailAdapter on the fakes, registered for the email kind."""
    from channels.adapters import get_adapter, register_adapter, unregister_adapter

    real = get_adapter("email")
    adapter = EmailAdapter(imap_factory=mailbox.factory, smtp_factory=smtp.factory)
    unregister_adapter("email")
    register_adapter(adapter)
    yield adapter
    unregister_adapter("email")
    if real is not None:
        register_adapter(real)


@pytest.fixture
def email_account(make_account, owner, settings):
    from connectors import credentials
    from core.channels import CHANNEL_WEB

    settings.FRIDAY_CREDENTIAL_KEY = Fernet.generate_key().decode()
    account = make_account("email", state={STATE_SETTINGS: dict(SETTINGS)})
    for name, value in (("imap_password", IMAP_PASSWORD), ("smtp_password", SMTP_PASSWORD)):
        credentials.create_credential(
            actor=owner,
            workspace=account.workspace,
            channel=CHANNEL_WEB,
            connector="channel_email",
            name=name,
            kind="api_key",
            value=value,
        )
    return account
