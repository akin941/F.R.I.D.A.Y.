import os

import pytest


@pytest.fixture(autouse=True)
def _celery_eager_for_tests(settings):
    """MVP 2 §4: the whole backend test suite runs Celery in eager mode, so a
    `transaction.on_commit` dispatch (extraction job publish) executes the
    task inline instead of requiring a live broker. `EAGER_PROPAGATES` makes
    an eager task's own exceptions surface in the calling test rather than
    being swallowed, per the brief's negative-test requirement.

    Dev/Compose leave both flags off by default (`config/settings/base.py`)
    so the real worker container keeps processing tasks out-of-process; only
    this test fixture (and the e2e CI job's env) turns eager mode on.
    """
    settings.CELERY_TASK_ALWAYS_EAGER = True
    settings.CELERY_TASK_EAGER_PROPAGATES = True


class NetworkBlocked(ConnectionRefusedError):
    """Raised by the test-suite network guard for a non-loopback connect.
    A `ConnectionRefusedError` (so HTTP clients map it like a refused
    connection), but the guard also fails the test at teardown, so code that
    swallows the error cannot hide a missing mock."""


# Phase 19 (ADR-023 implementation policy): marker -> the env vars naming
# the live sidecar URLs (and tokens) that marker's tests may reach. The
# exemption applies only to a test carrying the marker AND only while every
# listed variable is set; it allows exactly the hosts of the `*_URL` values.
# `srt` needs no entry: the srt suite runs its commands in a subprocess (the
# guard patches this Python process only), and the test process itself
# opens no socket.
LIVE_MARKER_ENV = {
    "browser_live": (
        "BROWSER_LIVE_URL",
        "BROWSER_LIVE_TOKEN",
        "EGRESS_PROXY_LIVE_URL",
        "EGRESS_PROXY_LIVE_TOKEN",
    ),
    "sandbox_live": ("CODE_RUNNER_LIVE_URL", "CODE_RUNNER_LIVE_TOKEN"),
}


def _is_loopback_host(host):
    import ipaddress

    if not isinstance(host, str):
        return False
    name = host.strip("[]").split("%", 1)[0].lower()
    if name == "localhost":
        return True
    try:
        address = ipaddress.ip_address(name)
    except ValueError:
        return False
    mapped = getattr(address, "ipv4_mapped", None)
    return (mapped or address).is_loopback


def _normalise_host(host):
    if isinstance(host, bytes):
        host = host.decode("ascii", "replace")
    if not isinstance(host, str):
        return ""
    return host.strip("[]").split("%", 1)[0].lower()


def _resolve(host, resolver):
    """Every address `host` resolves to (strings), or None when it cannot be
    resolved -- the caller then allows nothing for it (fail closed)."""
    try:
        infos = resolver(host, None)
    except OSError:
        return None
    addresses = {_normalise_host(info[4][0]) for info in infos if info and info[4]}
    addresses.discard("")
    return addresses or None


def live_marker_hosts(node, environ=None, resolver=None):
    """What a test may reach under its live marker: the host names of the
    marker's `*_URL` env values AND every address they resolve to (a
    `socket.connect` made by an HTTP client sees the resolved IP, never the
    name). Resolved once, at fixture setup, with the real `getaddrinfo`
    (or `resolver` in tests); a name that does not resolve is dropped
    entirely (fail closed). Empty for every test in default CI: no marker,
    or a marker whose env values are not all set."""
    import socket
    from urllib.parse import urlsplit

    environ = os.environ if environ is None else environ
    resolver = socket.getaddrinfo if resolver is None else resolver
    allowed = set()
    for marker, names in LIVE_MARKER_ENV.items():
        if node.get_closest_marker(marker) is None:
            continue
        if not all(environ.get(name, "") for name in names):
            continue
        for name in names:
            if not name.endswith("_URL"):
                continue
            host = _normalise_host(urlsplit(environ[name]).hostname or "")
            if not host:
                continue
            addresses = _resolve(host, resolver)
            if addresses is None:
                continue
            allowed.add(host)
            allowed |= addresses
    return frozenset(allowed)


def connect_allowed(address, allowed_hosts=frozenset()):
    """May this process connect to `address`? Unix sockets and loopback
    always; another host or address only when a live marker allows it."""
    if not isinstance(address, tuple) or not address:
        return True  # AF_UNIX path (str/bytes) or another non-IP family
    host = _normalise_host(address[0])
    if _is_loopback_host(host):
        return True
    return bool(host) and host in allowed_hosts


def install_network_guard(monkeypatch, allowed_hosts, *, real_connect=None, real_connect_ex=None):
    """Patch `socket.socket.connect` / `connect_ex` (only those) so that a
    destination `connect_allowed` refuses raises `NetworkBlocked` and is
    recorded in the returned list. `real_connect*` default to the current
    methods; the guard's own tests pass recorders so nothing is sent."""
    import socket

    blocked = []
    real_connect = real_connect or socket.socket.connect
    real_connect_ex = real_connect_ex or socket.socket.connect_ex

    def _check(address):
        if not connect_allowed(address, allowed_hosts):
            blocked.append(repr(address)[:120])
            raise NetworkBlocked(f"test network guard: connect to {address!r} refused")

    def guarded_connect(sock, address):
        _check(address)
        return real_connect(sock, address)

    def guarded_connect_ex(sock, address):
        _check(address)
        return real_connect_ex(sock, address)

    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    monkeypatch.setattr(socket.socket, "connect_ex", guarded_connect_ex)
    return blocked


@pytest.fixture(autouse=True)
def _no_live_network(request, monkeypatch):
    """Phase 19 (ADR-023): the whole suite runs with no route to a provider.

    1. `socket.socket.connect` / `connect_ex` refuse every non-loopback
       destination (`NetworkBlocked`), and a refused attempt fails the test
       at teardown even if the code under test swallowed the error -- a
       missing mock can never reach a provider. Only `connect`/`connect_ex`
       are patched, never `getaddrinfo`, so tests that inject their own
       resolver (the SSRF guards' fake DNS) are untouched. Postgres needs no
       entry: psycopg connects through libpq's C sockets, not Python's.
    2. Every provider key env var `seed_ai_defaults` reads
       (`ai_core.PROVIDER_KEY_ENV_VARS`) is unset; a test that needs one
       sets a fake value with `monkeypatch.setenv`.

    Exemptions by marker only (`LIVE_MARKER_ENV`), never in default CI."""
    from ai_core import PROVIDER_KEY_ENV_VARS

    for name in PROVIDER_KEY_ENV_VARS:
        monkeypatch.delenv(name, raising=False)

    blocked = install_network_guard(monkeypatch, live_marker_hosts(request.node))
    yield blocked
    if blocked:
        pytest.fail(
            "test network guard: non-loopback connect attempted (mock the client): "
            + ", ".join(blocked),
            pytrace=False,
        )


@pytest.fixture(autouse=True)
def _no_live_network(request, monkeypatch):
    """Phase 19 (ADR-023): the whole suite runs with no route to a provider.

    1. `socket.socket.connect` / `connect_ex` refuse every non-loopback
       destination (`NetworkBlocked`), and a refused attempt fails the test
       at teardown even if the code under test swallowed the error -- a
       missing mock can never reach a provider. Only `connect`/`connect_ex`
       are patched, never `getaddrinfo`, so tests that inject their own
       resolver (the SSRF guards' fake DNS) are untouched. Postgres needs no
       entry: psycopg connects through libpq's C sockets, not Python's.
    2. Every provider key env var `seed_ai_defaults` reads
       (`ai_core.PROVIDER_KEY_ENV_VARS`) is unset; a test that needs one
       sets a fake value with `monkeypatch.setenv`.

    Exemptions by marker only (`LIVE_MARKER_ENV`), never in default CI."""
    import socket

    from ai_core import PROVIDER_KEY_ENV_VARS

    for name in PROVIDER_KEY_ENV_VARS:
        monkeypatch.delenv(name, raising=False)

    allowed_hosts = live_marker_hosts(request.node)
    blocked = []
    real_connect = socket.socket.connect
    real_connect_ex = socket.socket.connect_ex

    def _check(address):
        if not connect_allowed(address, allowed_hosts):
            blocked.append(repr(address)[:120])
            raise NetworkBlocked(f"test network guard: connect to {address!r} refused")

    def guarded_connect(sock, address):
        _check(address)
        return real_connect(sock, address)

    def guarded_connect_ex(sock, address):
        _check(address)
        return real_connect_ex(sock, address)

    monkeypatch.setattr(socket.socket, "connect", guarded_connect)
    monkeypatch.setattr(socket.socket, "connect_ex", guarded_connect_ex)
    yield blocked
    if blocked:
        pytest.fail(
            "test network guard: non-loopback connect attempted (mock the client): "
            + ", ".join(blocked),
            pytrace=False,
        )


@pytest.fixture(scope="session")
def django_db_setup(django_db_setup, django_db_blocker):
    """Phase 19 D4 (ADR-023): wraps pytest-django's own `django_db_setup` so
    that, BEFORE its teardown runs `DROP DATABASE`, no session is left on
    the test database. The reservation alias (`ai_reservations`) mirrors
    `default`, i.e. it is a second connection to the same test database;
    Django closes the main thread's connections after every
    `transaction=True` test, but a connection opened in a worker thread
    (the reservation concurrency tests) belongs to that thread and
    `connections.close_all()` here cannot reach it -- a leaked one makes the
    DROP fail ("database is being accessed by other users"; measured in the
    1b spike, docs/prompts/phase-19-providers-media/1b-db-spike.md). So the
    finalizer terminates every OTHER backend on the test database, then
    closes every alias's connection in this thread -- but only after
    checking that the connection really is on a TEST database
    (`is_test_database`): never a development or production one."""
    yield
    from django.db import connections

    with django_db_blocker.unblock():
        try:
            connection = connections["default"]
            with connection.cursor() as cursor:
                cursor.execute("SELECT current_database()")
                current = cursor.fetchone()[0]
                test_name = (connection.settings_dict.get("TEST") or {}).get("NAME")
                if is_test_database(current, test_name):
                    cursor.execute(
                        "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                        "WHERE datname = current_database() AND pid <> pg_backend_pid()"
                    )
        except Exception:  # noqa: BLE001 -- best effort; the DROP reports the rest
            pass
        connections.close_all()


def is_test_database(current, test_name):
    """May the session finalizer terminate other sessions on `current`?
    Only a database named like Django's test databases (`test_` prefix) or
    exactly the configured TEST NAME (`DJANGO_TEST_DATABASE_NAME`)."""
    current = str(current or "")
    if not current:
        return False
    return current.startswith("test_") or (bool(test_name) and current == test_name)


@pytest.fixture(autouse=True)
def _no_telegram_network():
    """Phase 16 D3: the real Telegram adapter is registered at startup. A
    test that reaches it without its own fake transport gets a 503 from a
    mock transport (a closed `refused` code), never api.telegram.org."""
    import httpx

    from channels.adapters import get_adapter

    adapter = get_adapter("telegram")
    if adapter is None or not hasattr(adapter, "_transport"):
        yield
        return
    saved = adapter._transport
    adapter._transport = httpx.MockTransport(lambda request: httpx.Response(503))
    yield
    adapter._transport = saved


@pytest.fixture(autouse=True)
def _clear_cache():
    """Throttle counters (DRF scoped throttles, the Telegram relay limiter)
    live in the default cache (LocMem under config/settings/test.py). The
    anonymous refresh scope keys on REMOTE_ADDR, identical for every
    test client, so without a per-test reset their counts would leak across
    unrelated tests."""
    from django.core.cache import cache

    cache.clear()
    yield
    cache.clear()


@pytest.fixture(autouse=True)
def _kernel_tests_see_no_module_pack_preflight(request, monkeypatch):
    """Phase 7 D13: a kernel test behaves the same with or without a module
    pack installed (the kernel-only CI job runs it with `backend/apps`
    removed), so outside `apps/` the module-pack preflight registry
    (`ops.extensions`) starts empty. A pack's own tests keep its rows."""
    from ops import extensions

    rel = os.path.relpath(str(request.node.path), os.path.dirname(__file__))
    if not rel.startswith("apps" + os.sep):
        monkeypatch.setattr(extensions, "_REGISTRY", {})


@pytest.fixture
def no_total_budget(db):
    """Phase 23 D3: switch the `total_monthly` budget off, for a test about a
    call that no budget covers. With it on (as migrated) every gateway call is
    budgeted, so a metered row without a price or ceiling serves nothing."""
    from ai_core.models import AIBudget

    AIBudget.objects.filter(name="total_monthly").update(is_active=False)


@pytest.fixture
def web_client(db):
    """THE way a test reaches a web-channel view (Phase 4 branch 2): an
    APIClient authenticated as `user` with a `WebSessionPrincipal`, i.e.
    exactly what `DeviceJWTAuthentication` hands a view for a trusted
    device's session. Replaces the per-app `auth_client`/`client_for`
    helpers built on a bare `force_authenticate(user=...)`, which after the
    default-deny flip would silently be CHANNEL_UNKNOWN (low-trust) --
    `core/tests/test_web_client_fixture_guard.py` fails if one comes back.

    Call it as a factory: `web_client(user)`, or `web_client(user,
    device=device)` to bind the session to a real TrustedDevice row (views
    that act on "the current device"). Without `device` the principal names
    a random, row-less device id, so no test pays for a device row it does
    not need. Multi-user role tests keep working: the channel is the
    principal's, while owner-only surfaces still check `is_owner`. The real
    authenticator (device row, `did` claim, owner check) is covered end to
    end by accounts/tests/test_device_auth.py."""
    import uuid

    from rest_framework.test import APIClient

    from core.channels import WebSessionPrincipal

    def make(user, device=None):
        client = APIClient()
        device_id = str(device.pk) if device is not None else str(uuid.uuid4())
        client.force_authenticate(user=user, token=WebSessionPrincipal(device_id=device_id))
        return client

    return make


@pytest.fixture
def frozen_now(monkeypatch):
    """Pin `django.utils.timezone.now` (and so `timezone.localdate()` /
    `localtime()`, which call it) to an aware instant: `frozen_now(at)`.

    Date-boundary regressions use it: `TIME_ZONE` is Europe/Istanbul
    (UTC+3), so from 21:00 UTC on the local calendar day is already the
    next one. A test that mixes a UTC date with a local one only fails in
    that window; freezing the clock at both a midday and a late-evening UTC
    instant makes the window part of every run. Only code that reads the
    clock through the `timezone` module is frozen (Postgres `now()` is
    not), which is every call site in this repo."""
    from django.utils import timezone

    def freeze(at):
        assert timezone.is_aware(at), "freeze at an aware instant"
        monkeypatch.setattr(timezone, "now", lambda: at)
        return at

    return freeze
