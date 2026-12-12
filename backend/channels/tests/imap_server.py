"""A loopback IMAP server for the IDLE tests (Phase 20 D7). It listens on
127.0.0.1 only (allowed by the test-suite `connect` guard), optionally
speaks TLS with a throwaway certificate made by `make_tls_pair`, and serves
a `channels.tests.email_fakes.Mailbox`. Every response line is a
hand-written fixture:

- greeting, `CAPABILITY`, `LOGIN`, `EXAMINE`, `STATUS`, `UID SEARCH`,
  `UID FETCH`, `NOOP`, `LOGOUT`: RFC 9051 sections 7.1, 7.2.2, 6.2.3,
  6.3.3, 6.3.11, 6.4.4/6.4.5/6.4.9, 6.1.2 and 6.1.3 (the IMAP4rev1 forms
  of RFC 3501 sections 7.1, 7.2.1, 6.2.3, 6.3.2, 6.3.10, 6.4.4/6.4.5/6.4.8,
  6.1.2, 6.1.3);
- `IDLE` / `+ idling` / `DONE` / `<tag> OK IDLE terminated` and the
  untagged `* <n> EXISTS` pushed while idling: RFC 2177 section 3 (its
  example: `A002 IDLE`, `+ idling`, `* 4 EXISTS`, `DONE`, `A002 OK IDLE
  terminated`);
- `* BYE`: RFC 9051 section 7.1.5.

No real mail server is ever contacted; nothing is written outside the
test's `tmp_path`.
"""

import datetime
import ipaddress
import queue
import re
import socket
import ssl
import threading

READ_TICK = 0.02


def make_tls_pair(tmp_path):
    """A throwaway self-signed certificate for `localhost`/127.0.0.1
    (`cryptography`, already pinned for Fernet): returns `(server_context,
    client_context)`, the client trusting only that certificate."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP384R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(hours=1))
        .add_extension(
            x509.SubjectAlternativeName(
                [x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
            ),
            critical=False,
        )
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA384())
    )
    cert_path = tmp_path / "imap-test-cert.pem"
    key_path = tmp_path / "imap-test-key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(cert_path, key_path)
    client = ssl.create_default_context(cafile=str(cert_path))
    return server, client


_SEARCH_RE = re.compile(rb"UID (\d+):\*", re.IGNORECASE)


class LoopbackImapServer:
    """Serves one mailbox to any number of connections, one thread each.

    `log` records `(connection number, command)`; `idles` counts IDLE
    commands, `wait_idle(n)` blocks until the n-th is idling; `push(bytes)`
    sends raw bytes on the connection that is idling (or next reads);
    `after_ok[verb]` is sent once right after that verb's tagged OK (an
    unsolicited response imaplib will not read)."""

    def __init__(self, mailbox, *, tls_context=None, idle=True):
        self.mailbox = mailbox
        self.tls_context = tls_context
        self.idle = idle
        self.idle_reply = None  # e.g. b"NO not now": refuse IDLE
        self.bye_on_idle = False
        # Sent in the same write as the next IDLE's tagged OK (once).
        self.after_idle_ok = b""
        self.after_ok = {}
        self.log = []
        self.idles = 0
        self.dones = 0
        self.errors = []
        self._cond = threading.Condition()
        self._outbox = queue.Queue()
        self._closing = False
        self._clients = []
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.listener.settimeout(READ_TICK)
        self.port = self.listener.getsockname()[1]
        self._accepter = threading.Thread(target=self._accept_loop, daemon=True)
        self._accepter.start()

    # --- test controls ---

    def push(self, data):
        self._outbox.put(data)

    def wait_idle(self, n, timeout=10):
        with self._cond:
            if not self._cond.wait_for(lambda: self.idles >= n, timeout):
                raise AssertionError(f"IDLE #{n} never came (saw {self.idles})")

    def wait_for(self, predicate, timeout=10):
        with self._cond:
            if not self._cond.wait_for(predicate, timeout):
                raise AssertionError("condition never met")

    def commands(self, verb):
        return [entry for entry in self.log if entry[1] == verb]

    @property
    def connection_numbers(self):
        return sorted({number for number, _ in self.log})

    def close(self):
        self._closing = True
        self._accepter.join(2)
        self.listener.close()
        for client in self._clients:
            try:
                client.close()
            except OSError:
                pass

    # --- serving ---

    def _accept_loop(self):
        number = 0
        while not self._closing:
            try:
                sock, _ = self.listener.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            number += 1
            threading.Thread(target=self._serve, args=(sock, number), daemon=True).start()

    def _serve(self, sock, number):
        try:
            if self.tls_context is not None:
                sock.settimeout(5)
                sock = self.tls_context.wrap_socket(sock, server_side=True)
            sock.settimeout(READ_TICK)
            self._clients.append(sock)
            _Conn(self, sock, number).run()
        except Exception as exc:  # noqa: BLE001 -- recorded for the test
            if not self._closing:
                self.errors.append(repr(exc))
        finally:
            try:
                sock.close()
            except OSError:
                pass

    def _record(self, number, verb):
        with self._cond:
            self.log.append((number, verb))
            if verb == "IDLE":
                self.idles += 1
            if verb == "DONE":
                self.dones += 1
            self._cond.notify_all()


class _Conn:
    def __init__(self, server, sock, number):
        self.server = server
        self.sock = sock
        self.number = number
        self.buffer = b""
        # A command's whole answer (and an `after_ok` extra) leaves in one
        # write, so the extra is on the wire when the tagged OK is.
        self.batch = None

    def send(self, data):
        if self.batch is not None:
            self.batch.append(data)
        else:
            self.sock.sendall(data)

    def flush(self):
        batch, self.batch = self.batch, None
        if batch:
            self.sock.sendall(b"".join(batch))

    def flush_outbox(self):
        while True:
            try:
                data = self.server._outbox.get_nowait()
            except queue.Empty:
                return
            self.send(data)

    def readline(self):
        """The next client line (CRLF stripped), or None on EOF/close."""
        while b"\r\n" not in self.buffer:
            if self.server._closing:
                return None
            self.flush_outbox()
            try:
                chunk = self.sock.recv(65536)
            except (TimeoutError, ssl.SSLWantReadError):
                continue
            except OSError:
                return None
            if not chunk:
                return None
            self.buffer += chunk
        line, self.buffer = self.buffer.split(b"\r\n", 1)
        return line

    def run(self):
        self.send(b"* OK IMAP4rev1 loopback test server ready\r\n")
        while True:
            line = self.readline()
            if line is None:
                return
            tag, _, rest = line.partition(b" ")
            words = rest.split(b" ")
            verb = words[0].upper().decode()
            if verb == "UID" and len(words) > 1:
                verb = "UID " + words[1].upper().decode()
            self.server._record(self.number, verb)
            handler = getattr(self, "do_" + verb.replace(" ", "_"), None)
            if handler is None:
                self.send(tag + b" BAD unknown command\r\n")
                continue
            self.batch = []
            closed = handler(tag, rest) == "closed"
            extra = self.server.after_ok.pop(verb, None)
            if extra and not closed:
                self.send(extra)
            self.flush()
            if closed:
                return

    def do_CAPABILITY(self, tag, rest):
        caps = b"IMAP4rev1 IDLE" if self.server.idle else b"IMAP4rev1"
        self.send(b"* CAPABILITY " + caps + b"\r\n" + tag + b" OK CAPABILITY completed\r\n")

    def do_LOGIN(self, tag, rest):
        if self.server.mailbox.login_ok:
            self.send(tag + b" OK LOGIN completed\r\n")
        else:
            self.send(tag + b" NO [AUTHENTICATIONFAILED] invalid credentials\r\n")

    def do_EXAMINE(self, tag, rest):
        box = self.server.mailbox
        if not box.folder_ok:
            self.send(tag + b" NO no such mailbox\r\n")
            return
        exists = f"* {len(box.messages)} EXISTS\r\n"
        validity = f"* OK [UIDVALIDITY {box.uidvalidity}] UIDs valid\r\n"
        self.send((exists + validity).encode() + tag + b" OK [READ-ONLY] EXAMINE completed\r\n")

    def do_STATUS(self, tag, rest):
        box = self.server.mailbox
        folder = rest.split(b" ", 1)[1].rsplit(b" (", 1)[0]
        uidnext = max(box.messages, default=0) + 1
        self.send(
            b"* STATUS "
            + folder
            + f" (UIDVALIDITY {box.uidvalidity} UIDNEXT {uidnext})\r\n".encode()
            + tag
            + b" OK STATUS completed\r\n"
        )

    def do_UID_SEARCH(self, tag, rest):
        box = self.server.mailbox
        low = int(_SEARCH_RE.search(rest).group(1))
        uids = [u for u in sorted(box.messages) if u >= low]
        if not uids and box.messages:
            uids = [max(box.messages)]  # RFC 9051 6.4.4: `n:*` includes the last
        found = b" ".join(str(u).encode() for u in uids)
        self.send(b"* SEARCH " + found + b"\r\n" + tag + b" OK SEARCH completed\r\n")

    def do_UID_FETCH(self, tag, rest):
        box = self.server.mailbox
        uid = int(rest.split(b" ")[2])
        raw = box.messages.get(uid)
        if raw is not None:
            seq = sorted(box.messages).index(uid) + 1
            self.send(
                f"* {seq} FETCH (UID {uid} BODY[]<0> {{{len(raw)}}}\r\n".encode() + raw + b")\r\n"
            )
        self.send(tag + b" OK FETCH completed\r\n")

    def do_NOOP(self, tag, rest):
        self.send(tag + b" OK NOOP completed\r\n")

    def do_LOGOUT(self, tag, rest):
        self.send(b"* BYE logging out\r\n" + tag + b" OK LOGOUT completed\r\n")
        return "closed"

    def do_IDLE(self, tag, rest):
        server = self.server
        if not server.idle:
            self.send(tag + b" BAD unknown command\r\n")
            return None
        if server.idle_reply is not None:
            self.send(tag + b" " + server.idle_reply + b"\r\n")
            return None
        if server.bye_on_idle:
            self.send(b"* BYE server shutting down\r\n")
            return "closed"
        self.batch = None  # interactive from here on
        self.send(b"+ idling\r\n")
        line = self.readline()  # pushes are flushed while it waits
        if line is None:
            return "closed"
        if line.upper() != b"DONE":
            self.send(tag + b" BAD expected DONE\r\n")
            return "closed"
        server._record(self.number, "DONE")
        extra, server.after_idle_ok = server.after_idle_ok, b""
        # One write: the extra reaches the client in the same read.
        self.send(tag + b" OK IDLE terminated\r\n" + extra)
        return None
