"""A body without a Content-Length, against the server the daily stack runs
(`gunicorn config.wsgi -k gthread`, compose.daily.yml) as a real process.

gunicorn accepts `Transfer-Encoding: chunked`, but sets no CONTENT_LENGTH, and
Django's `WSGIRequest` wraps the input in `LimitedStream(input, 0)`: the
application reads nothing, so nothing is spooled or stored and the answer is
a 400. The same process stores the same file when its length is declared."""

import http.client
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import quote

import pytest
from django.db import connection

from accounts.devices import enroll_device, issue_pairing_code, issue_session_tokens
from accounts.models import DevicePairingCode
from attachments import services
from attachments.models import Attachment
from attachments.tests.conftest import BASE, big_png, clean_png

pytestmark = pytest.mark.django_db(transaction=True)

BACKEND_DIR = Path(__file__).resolve().parents[2]
COMPOSE = BACKEND_DIR.parent / "deploy" / "docker" / "compose.daily.yml"
SERVER = ["config.wsgi", "-k", "gthread"]
BOUNDARY = "friday-test"


def _free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@pytest.fixture
def server(tmp_path):
    """`(port, its temporary directory)` of gunicorn on the test database."""
    database = connection.settings_dict
    port, spool = _free_port(), tmp_path / "spool"
    spool.mkdir()
    host = f"{database['HOST']}:{database['PORT'] or 5432}"
    login = f"{quote(database['USER'], safe='')}:{quote(database['PASSWORD'], safe='')}"
    env = {
        **os.environ,
        "DJANGO_SETTINGS_MODULE": "config.settings.test",
        "DATABASE_URL": f"postgres://{login}@{host}/{database['NAME']}",
        "TMPDIR": str(spool),
    }
    log = tmp_path / "server.log"
    with log.open("wb") as output:
        process = subprocess.Popen(  # noqa: S603 - fixed argv
            [sys.executable, "-m", "gunicorn", *SERVER, "--bind", f"127.0.0.1:{port}"],
            cwd=BACKEND_DIR,
            env=env,
            stdout=output,
            stderr=output,
        )
    try:
        deadline = time.monotonic() + 60
        while True:
            try:
                socket.create_connection(("127.0.0.1", port), timeout=1).close()
                break
            except OSError:
                assert process.poll() is None and time.monotonic() < deadline, log.read_text()
                time.sleep(0.1)
        yield port, spool
    finally:
        process.terminate()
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


def send_chunked(port, target, headers, body, *, finish):
    """Send `body` chunked; without `finish` the last chunk never comes, so an
    answer proves that the server did not wait for the body."""
    client = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    try:
        client.putrequest("POST", target, skip_host=True)
        for name, value in {**headers, "Transfer-Encoding": "chunked"}.items():
            client.putheader(name, value)
        client.endheaders()
        try:
            for start in range(0, len(body), 64 * 1024):
                piece = body[start : start + 64 * 1024]
                client.send(b"%x\r\n%s\r\n" % (len(piece), piece))
            if finish:
                client.send(b"0\r\n\r\n")
        except (BrokenPipeError, ConnectionResetError):
            pass  # answered and closed before the whole body was sent
        response = client.getresponse()
        return response.status, json.loads(response.read())
    finally:
        client.close()


def test_the_daily_stack_still_runs_this_server():
    assert f"gunicorn {' '.join(SERVER)}" in COMPOSE.read_text()


def test_a_chunked_body_is_neither_read_nor_spooled_nor_stored(server, headers, workspace):
    port, spool = server
    target = f"{BASE}?workspace={workspace.pk}"
    over_cap = multipart(big_png(services.max_request_bytes() + 1024 * 1024))
    for body, finish in (
        (multipart(clean_png()), True),  # a valid file
        (over_cap[: 64 * 1024], False),  # the start of one, never finished
        (over_cap, True),  # more than any accepted file
    ):
        status, answer = send_chunked(port, target, headers, body, finish=finish)
        assert (status, answer["code"]) == (400, "invalid"), answer
        assert spooled(spool) == []
        assert not Attachment.all_objects.exists()

    # Control: the same process, the same file, a declared length.
    client = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    client.request("POST", target, multipart(clean_png()), headers)
    response = client.getresponse()
    assert response.status == 201, response.read()
    client.close()
    assert Attachment.objects.count() == 1
