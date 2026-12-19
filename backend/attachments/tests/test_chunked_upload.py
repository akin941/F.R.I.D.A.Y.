"""A body without a Content-Length, against the server the daily stack runs
(`gunicorn config.wsgi -k gthread`, compose.daily.yml) as a real process.

gunicorn accepts `Transfer-Encoding: chunked`, but sets no CONTENT_LENGTH, and
Django's `WSGIRequest` wraps the input in `LimitedStream(input, 0)`: the
application reads nothing, so nothing is spooled or stored and the answer is
a 400. The same process stores the same file when its length is declared."""

import http.client
import json
import os
import re
import socket
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import quote

import pytest
from django.db import connection

from accounts.devices import enroll_device, issue_pairing_code, issue_session_tokens
from accounts.models import DevicePairingCode
from attachments.models import Attachment
from attachments.tests.conftest import BASE, big_png, clean_png

pytestmark = pytest.mark.django_db(transaction=True)

BACKEND_DIR = Path(__file__).resolve().parents[2]
COMPOSE = BACKEND_DIR.parent / "deploy" / "docker" / "compose.daily.yml"
SERVER = ["config.wsgi", "-k", "gthread"]
BOUNDARY = "friday-test"


@pytest.fixture
def server(tmp_path):
    """`(port, its temporary directory)` of gunicorn on the test database. It
    inherits a bound socket, so no other process can take the port."""
    database = connection.settings_dict
    spool = tmp_path / "spool"
    spool.mkdir()
    host = f"{database['HOST']}:{database['PORT'] or 5432}"
    login = f"{quote(database['USER'], safe='')}:{quote(database['PASSWORD'], safe='')}"
    env = {
        **os.environ,
        "DJANGO_SETTINGS_MODULE": "config.settings.test",
        "DATABASE_URL": f"postgres://{login}@{host}/{database['NAME']}",
        "TMPDIR": str(spool),
        # One spelling of the backend's path on the child's sys.path: gunicorn
        # prefers PWD, which may go through a symlink (/tmp on macOS), and
        # Django refuses an app package found under two paths.
        "PWD": str(BACKEND_DIR),
        "PYTHONPATH": os.pathsep.join(
            entry
            for entry in os.environ.get("PYTHONPATH", "").split(os.pathsep)
            if entry and Path(entry).resolve() != BACKEND_DIR
        ),
    }
    log = tmp_path / "server.log"
    with socket.create_server(("127.0.0.1", 0)) as listener, log.open("wb") as output:
        port = listener.getsockname()[1]
        process = subprocess.Popen(  # noqa: S603 - fixed argv
            [
                *(sys.executable, "-m", "gunicorn", *SERVER),
                *("--chdir", str(BACKEND_DIR)),
                *("--bind", f"fd://{listener.fileno()}"),
            ],
            cwd=BACKEND_DIR,
            env=env,
            stdout=output,
            stderr=output,
            pass_fds=[listener.fileno()],
        )
    try:
        # The socket accepts from the start; the answer comes when Django is up.
        client = http.client.HTTPConnection("127.0.0.1", port, timeout=90)
        try:
            client.request("GET", BASE, headers={"Host": "localhost"})
            assert client.getresponse().status == 401
        except OSError as exc:
            pytest.fail(f"gunicorn did not answer ({exc!r}):\n{log.read_text()}")
        finally:
            client.close()
        yield port, spool
    finally:
        process.terminate()
        try:
            process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=30)


@pytest.fixture
def headers(owner):
    code, *_ = issue_pairing_code(
        owner=owner,
        kind=DevicePairingCode.Kind.PIN,
        issued_via=DevicePairingCode.IssuedVia.MANAGEMENT_COMMAND,
    )
    device, _ = enroll_device(raw_code=code, device_name="Mac", client_ip="10.0.0.2")
    access = issue_session_tokens(device)["access"]
    return {
        "Authorization": f"Bearer {access}",
        "Content-Type": f"multipart/form-data; boundary={BOUNDARY}",
        "Host": "localhost",
    }


def multipart(data):
    head = (
        f"--{BOUNDARY}\r\nContent-Disposition: form-data; "
        'name="file"; filename="a.png"\r\nContent-Type: image/png\r\n\r\n'
    )
    return head.encode() + data + f"\r\n--{BOUNDARY}--\r\n".encode()


def spooled(folder):
    """Django's upload files (`*.upload*`); gunicorn's heartbeat file is not."""
    return [path for path in folder.rglob("*") if ".upload" in path.name]


def chunk(data):
    return b"%x\r\n%s\r\n" % (len(data), data)


def read_answer(client):
    """`(status, JSON body)`. A reset before the whole answer is a failure."""
    received = b""
    try:
        while b"\r\n\r\n" not in received:
            received += _receive(client)
        head, _, body = received.partition(b"\r\n\r\n")
        length = int(re.search(rb"(?i)\r\ncontent-length: (\d+)", head).group(1))
        while len(body) < length:
            body += _receive(client)
    except OSError as exc:
        pytest.fail(f"no complete answer ({exc!r}); received {received!r}")
    return int(head.split()[1]), json.loads(body)


def _receive(client):
    data = client.recv(65536)
    if not data:
        raise ConnectionError("closed")
    return data


@contextmanager
def chunked_request(port, target, headers):
    """A connection with the head of a chunked POST sent, its body to come."""
    lines = {**headers, "Transfer-Encoding": "chunked"}
    head = f"POST {target} HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in lines.items())
    with socket.create_connection(("127.0.0.1", port), timeout=30) as client:
        client.sendall(head.encode() + b"\r\n")
        yield client


def test_the_daily_stack_still_runs_this_server():
    assert f"gunicorn {' '.join(SERVER)}" in COMPOSE.read_text()


def test_a_chunked_body_is_neither_read_nor_spooled_nor_stored(server, headers, workspace):
    port, spool = server
    target = f"{BASE}?workspace={workspace.pk}"

    def refused(client):
        status, answer = read_answer(client)
        assert (status, answer["code"]) == (400, "invalid"), answer
        assert spooled(spool) == []
        assert not Attachment.all_objects.exists()

    # A complete, valid file.
    with chunked_request(port, target, headers) as client:
        client.sendall(chunk(multipart(clean_png())) + chunk(b""))
        refused(client)

    # An endless one. The answer comes after the first 32 KB: the server did
    # not wait for the rest. (Only then does the test send more: unread bytes
    # on the server's side make it reset the connection, and a reset may
    # overtake an answer nobody has read yet.)
    with chunked_request(port, target, headers) as client:
        client.sendall(chunk(multipart(big_png(64 * 1024))[: 32 * 1024]))
        refused(client)
        # It does not take an unlimited rest either: it cuts the connection.
        deadline = time.monotonic() + 30
        with pytest.raises((BrokenPipeError, ConnectionResetError)):
            while time.monotonic() < deadline:
                client.sendall(chunk(b"x" * 64 * 1024))
        assert spooled(spool) == []
        assert not Attachment.all_objects.exists()

    # Control: the same process, the same file, a declared length.
    client = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    client.request("POST", target, multipart(clean_png()), headers)
    response = client.getresponse()
    assert response.status == 201, response.read()
    client.close()
    assert Attachment.objects.count() == 1
