"""IMAP IDLE (Phase 20 D7, ADR-024 decision 6) against a loopback IMAP
server (`imap_server.LoopbackImapServer`, 127.0.0.1 only) over real TLS and
plain TCP: a quiet tick never poisons imaplib's file, `EXISTS` fetches and
re-enters IDLE on the same connection, the pre-IDLE drain over TLS and TCP,
a runner stop through `shutdown()`, re-arm and safety fetches on a fake
clock, closed codes, the 24 h / 1 h poll fallbacks, the runner's per-account
`session_mode` hook, the `idle` setting and its permission matrix."""

import imaplib
import ssl
import threading
import time
from datetime import timedelta

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.tests.node_voice_helpers import bearer, make_pat, mint_token, pair_node
from channels import runner
from channels.adapters import mail
from channels.adapters.base import ChannelError
from channels.adapters.mail import EmailAdapter, drain_buffered
from channels.email_config import (
    STATE_IDLE_BACKOFF_UNTIL,
    STATE_IDLE_FAILURES,
    STATE_IDLE_UNSUPPORTED_UNTIL,
    STATE_LAST_UID,
    STATE_SETTINGS,
    STATE_UIDVALIDITY,
    clean_settings,
    state_instant,
)
from channels.models import ChannelAccount, InboundMessage
from channels.runner import Runner, StreamSession, advisory_key
from channels.tests.email_fakes import IMAP_PASSWORD, PEER, SETTINGS, Mailbox, build_mail
from channels.tests.helpers import pair
from channels.tests.imap_server import LoopbackImapServer, make_tls_pair
from workspaces.models import WorkspaceMember

pytestmark = pytest.mark.django_db

TICK = 0.2
BASE = "/api/v1/channels"


class _TestIMAP4SSL(imaplib.IMAP4_SSL):
    """`IMAP4_SSL` to the loopback server, trusting only the test's
    throwaway certificate (the production `ssl_context` is ignored)."""

    def __init__(self, port, *, test_context, timeout):
        super().__init__("127.0.0.1", port, ssl_context=test_context, timeout=timeout)


@pytest.fixture(params=["tls", "tcp"])
def transport(request):
    return request.param


@pytest.fixture
def box():
    mailbox = Mailbox()
    for n in range(4):
        mailbox.add(build_mail(message_id=f"<old{n}@example.com>"))
    return mailbox


@pytest.fixture
def server_and_factory(box, transport, tmp_path):
    if transport == "tls":
        server_ctx, client_ctx = make_tls_pair(tmp_path)
        server = LoopbackImapServer(box, tls_context=server_ctx)

        def factory(host, port, *, ssl_context, timeout):
            assert isinstance(ssl_context, ssl.SSLContext)  # production passes one
            return _TestIMAP4SSL(server.port, test_context=client_ctx, timeout=timeout)

    else:
        server = LoopbackImapServer(box)

        def factory(host, port, *, ssl_context, timeout):
            return imaplib.IMAP4("127.0.0.1", server.port, timeout=timeout)

    yield server, factory
    server.close()


@pytest.fixture
def server(server_and_factory):
    return server_and_factory[0]


@pytest.fixture
def adapter(server_and_factory):
    return EmailAdapter(imap_factory=server_and_factory[1])


@pytest.fixture
def paired(email_account, owner):
    pair(email_account, owner, external_id=PEER)
    return email_account


@pytest.fixture
def fast_tick(monkeypatch):
    monkeypatch.setattr(mail, "IDLE_READ_TICK_SECONDS", TICK)


def _drive(steps, session=None):
    """Run `steps` (the server side of a scenario) on a thread; returns a
    join() that re-raises its failure. A failing driver stops `session`,
    so the test fails instead of hanging."""
    failure = []

    def body():
        try:
            steps()
        except BaseException as exc:  # noqa: BLE001 -- re-raised by join
            failure.append(exc)
            if session is not None:
                session.request_stop()

    thread = threading.Thread(target=body, daemon=True)
    thread.start()

    def join():
        thread.join(15)
        assert not thread.is_alive()
        if failure:
            raise failure[0]

    return join


def _verbs(server):
    return [verb for _, verb in server.log]


# --- the real-socket scenario (TLS and plain TCP) ---


def test_exists_after_a_quiet_tick_fetches_and_reidles_on_the_same_connection(
    adapter, server, box, paired, fast_tick, django_capture_on_commit_callbacks
):
    session = StreamSession(paired.pk)

    def steps():
        server.wait_idle(1)
        time.sleep(TICK * 3)  # longer than one tick: the reader ticks quietly
        uid = box.add(build_mail(message_id="<new@example.com>", body="new mail"))
        assert uid == 5
        server.push(b"* 5 EXISTS\r\n")
        server.wait_idle(2)
        session.request_stop()

    join = _drive(steps, session)
    with django_capture_on_commit_callbacks():
        outcome = adapter.run_session(paired, session)
    join()
    assert outcome == "stopped"
    assert server.errors == []
    assert server.connection_numbers == [1]  # one connection throughout
    verbs = _verbs(server)
    first_idle = verbs.index("IDLE")
    after = verbs[first_idle:]
    assert after[:5] == ["IDLE", "DONE", "STATUS", "UID SEARCH", "UID FETCH"]
    assert after[5] == "IDLE"
    message = InboundMessage.objects.get()
    assert message.message_id == "<new@example.com>"
    paired.refresh_from_db()
    assert paired.state[STATE_LAST_UID] == 5 and paired.state[STATE_UIDVALIDITY] == 7
    assert paired.last_ok_at is not None
    assert session.healthy


def test_a_runner_stop_ends_a_silent_session_at_once_through_shutdown(
    adapter, server, paired, monkeypatch
):
    """The default 30 s tick: only `shutdown()` can end the wait this fast.
    The session holds the account's advisory lock and releases it."""
    assert mail.IDLE_READ_TICK_SECONDS == 30
    held = []

    class Watching(EmailAdapter):
        def _fetch_new(self, conn, account, settings_, folder):
            held.append(_lock_held(account.pk))
            return super()._fetch_new(conn, account, settings_, folder)

    watching = Watching(imap_factory=adapter._imap_factory)
    monkeypatch.setattr(runner, "get_adapter", lambda kind: watching)
    loop = Runner(sleep=lambda s: None, spawn=lambda target: target())

    def steps():
        server.wait_idle(1)
        loop.stop()

    join = _drive(steps)
    started = time.monotonic()
    assert loop.run_once() == {paired.pk: "started"}
    elapsed = time.monotonic() - started
    join()
    assert elapsed < 5, elapsed
    session = loop._sessions[paired.pk]
    assert session.outcome == "stopped"
    assert held == [True]
    assert not _lock_held(paired.pk)
    assert server.dones == 0  # nothing waited on the server


def test_session_stop_is_honoured_within_one_tick(adapter, server, paired, fast_tick):
    """A stop without `shutdown()` is seen at the next tick and ends IDLE
    cleanly (`DONE`, tagged OK)."""
    session = StreamSession(paired.pk)
    stopped_at = []

    def steps():
        server.wait_idle(1)
        stopped_at.append(time.monotonic())
        session.stop.set()

    join = _drive(steps, session)
    assert adapter.run_session(paired, session) == "stopped"
    ended = time.monotonic()
    join()
    assert ended - stopped_at[0] < TICK + 1.5
    assert server.dones == 1
    assert "LOGOUT" in _verbs(server)


# --- the pre-IDLE drain (TLS and plain TCP) ---


class _SpyFile:
    """imaplib's file, recording what each `read1()` met."""

    def __init__(self, inner):
        self._inner = inner
        self.met = []

    def read1(self, *args):
        try:
            data = self._inner.read1(*args)
        except Exception as exc:
            self.met.append(type(exc))
            raise
        self.met.append(data)
        return data

    def __getattr__(self, name):
        return getattr(self._inner, name)


def _logged_in(server_and_factory):
    _, factory = server_and_factory
    conn = factory("imap.mine.dev", 993, ssl_context=ssl.create_default_context(), timeout=30)
    conn.login("friday-user", IMAP_PASSWORD)
    return conn


def test_the_drain_with_nothing_buffered_is_empty_and_never_poisons(server_and_factory, transport):
    conn = _logged_in(server_and_factory)
    try:
        spy = _SpyFile(conn.file)
        conn.file = spy
        started = time.monotonic()
        assert drain_buffered(conn) == b""
        assert time.monotonic() - started < 1
        if transport == "tls":
            # A non-blocking TLS read raises SSLWantReadError: "nothing".
            assert spy.met == [ssl.SSLWantReadError]
        else:
            # SocketIO swallowed EAGAIN without setting its timeout flag.
            assert spy.met in ([b""], [None])
        assert conn.socket().gettimeout() == 30  # restored
        # imaplib's file still reads: a blocking command works.
        assert conn.noop()[0] == "OK"
    finally:
        conn.logout()


def test_the_drain_returns_an_unsolicited_exists_without_blocking(server_and_factory, server):
    conn = _logged_in(server_and_factory)
    try:
        server.after_ok["NOOP"] = b"* 4 EXISTS\r\n"
        assert conn.noop()[0] == "OK"
        found = b""
        deadline = time.monotonic() + 5
        while not found and time.monotonic() < deadline:
            started = time.monotonic()
            found = drain_buffered(conn)
            assert time.monotonic() - started < 1  # never blocks
        assert found == b"* 4 EXISTS\r\n"
        assert drain_buffered(conn) == b""
        assert conn.noop()[0] == "OK"
    finally:
        conn.logout()


def test_a_buffered_exists_fetches_before_idling(adapter, server, box, paired, fast_tick):
    """An unsolicited `* n EXISTS` left after a command: IDLE is skipped
    and the folder fetched first."""
    session = StreamSession(paired.pk)
    box.add(build_mail(message_id="<late@example.com>"))
    paired.state = {**paired.state, STATE_UIDVALIDITY: 7, STATE_LAST_UID: 4}
    paired.save(update_fields=["state"])
    server.after_ok["UID FETCH"] = b"* 5 EXISTS\r\n"

    def steps():
        server.wait_idle(1)
        session.request_stop()

    join = _drive(steps, session)
    adapter.run_session(paired, session)
    join()
    verbs = _verbs(server)
    first_idle = verbs.index("IDLE")
    # Fetch (with the FETCH), drained EXISTS -> fetch again, then IDLE.
    assert verbs[:first_idle].count("STATUS") == 2


# --- protocol outcomes (plain TCP is enough) ---


@pytest.fixture
def tcp_server(box):
    server = LoopbackImapServer(box)
    yield server
    server.close()


@pytest.fixture
def tcp_adapter(tcp_server):
    def factory(host, port, *, ssl_context, timeout):
        return imaplib.IMAP4("127.0.0.1", tcp_server.port, timeout=timeout)

    return EmailAdapter(imap_factory=factory)


def test_no_idle_capability_polls_for_a_day_and_the_runner_switches(
    tcp_adapter, tcp_server, paired, monkeypatch
):
    tcp_server.idle = False
    monkeypatch.setattr(runner, "get_adapter", lambda kind: tcp_adapter)
    loop = Runner(sleep=lambda s: None, spawn=lambda target: target())
    assert tcp_adapter.session_mode(paired) == "stream"
    assert loop.run_once() == {paired.pk: "started"}
    assert loop._sessions[paired.pk].outcome == "idle_unsupported"
    paired.refresh_from_db()
    until = state_instant(paired, STATE_IDLE_UNSUPPORTED_UNTIL)
    expected = timezone.now() + timedelta(hours=24)
    assert abs((until - expected).total_seconds()) < 60
    assert tcp_adapter.session_mode(paired) == "poll"
    assert paired.last_error == ""  # a mode switch, not a failure
    # The next iteration polls (no backoff) and the session is dropped.
    assert loop.run_once() == {paired.pk: "ok"}
    assert paired.pk not in loop._sessions
    assert "IDLE" not in _verbs(tcp_server)


@pytest.mark.parametrize(
    ("setup", "code"),
    [
        (lambda s: setattr(s, "bye_on_idle", True), "server_bye"),
        (lambda s: setattr(s, "idle_reply", b"NO not now"), "idle_refused"),
        (lambda s: setattr(s, "idle_reply", b"BAD no"), "idle_refused"),
    ],
)
def test_early_protocol_failures_are_closed_codes(
    tcp_adapter, tcp_server, paired, setup, code, fast_tick
):
    setup(tcp_server)
    with pytest.raises(ChannelError) as exc:
        tcp_adapter.run_session(paired, StreamSession(paired.pk))
    assert exc.value.code == code
    paired.refresh_from_db()
    assert paired.state[STATE_IDLE_FAILURES] == 1


@pytest.mark.parametrize(
    ("pushed", "code"),
    [
        (b"* OK " + b"x" * 9000 + b"\r\n", "line_too_long"),
        (b"* BYE going away\r\n", "server_bye"),
        (b"A9 OK not yours\r\n", "unexpected_response"),
        (b"FIDLE1 NO stop idling\r\n", "idle_refused"),
    ],
)
def test_lines_while_idling_end_the_session_with_closed_codes(
    tcp_adapter, tcp_server, paired, pushed, code, fast_tick
):
    def steps():
        tcp_server.wait_idle(1)
        tcp_server.push(pushed)

    join = _drive(steps)
    with pytest.raises(ChannelError) as exc:
        tcp_adapter.run_session(paired, StreamSession(paired.pk))
    join()
    assert exc.value.code == code
    # Ended inside IDLE: closed without a LOGOUT the server may ignore.
    assert "LOGOUT" not in _verbs(tcp_server)
    paired.refresh_from_db()
    # IDLE had been confirmed: not an early failure.
    assert not paired.state.get(STATE_IDLE_FAILURES)


def test_keepalives_and_flag_updates_are_ignored(tcp_adapter, tcp_server, paired, fast_tick):
    session = StreamSession(paired.pk)

    def steps():
        tcp_server.wait_idle(1)
        tcp_server.push(b"* OK still here\r\n* 2 FETCH (FLAGS (\\Seen))\r\n* 3 EXPUNGE\r\n")
        time.sleep(TICK * 2)
        session.request_stop()

    join = _drive(steps, session)
    assert tcp_adapter.run_session(paired, session) == "stopped"
    join()
    assert tcp_server.idles == 1


def test_three_early_failures_fall_back_to_polling_for_an_hour(tcp_adapter, tcp_server, paired):
    tcp_server.idle_reply = b"NO not now"
    for expected in (1, 2):
        with pytest.raises(ChannelError):
            tcp_adapter.run_session(paired, StreamSession(paired.pk))
        paired.refresh_from_db()
        assert paired.state[STATE_IDLE_FAILURES] == expected
        assert tcp_adapter.session_mode(paired) == "stream"
    with pytest.raises(ChannelError):
        tcp_adapter.run_session(paired, StreamSession(paired.pk))
    paired.refresh_from_db()
    assert paired.state[STATE_IDLE_FAILURES] == 0
    until = state_instant(paired, STATE_IDLE_BACKOFF_UNTIL)
    assert abs((until - (timezone.now() + timedelta(hours=1))).total_seconds()) < 60
    assert tcp_adapter.session_mode(paired) == "poll"
    # Once the window passed, IDLE is tried again.
    paired.state[STATE_IDLE_BACKOFF_UNTIL] = (timezone.now() - timedelta(seconds=1)).isoformat()
    assert tcp_adapter.session_mode(paired) == "stream"


def test_a_confirmed_idle_resets_the_early_failure_count(
    tcp_adapter, tcp_server, paired, fast_tick
):
    paired.state = {**paired.state, STATE_IDLE_FAILURES: 2}
    paired.save(update_fields=["state"])
    session = StreamSession(paired.pk)

    def steps():
        tcp_server.wait_idle(1)
        time.sleep(TICK)  # the continuation is read first
        session.request_stop()

    join = _drive(steps, session)
    assert tcp_adapter.run_session(paired, session) == "stopped"
    join()
    paired.refresh_from_db()
    assert paired.state[STATE_IDLE_FAILURES] == 0


class StepClock:
    """A fake monotonic clock: every reading is `step` seconds later."""

    def __init__(self, step):
        self.now = 0.0
        self.step = step

    def __call__(self):
        self.now += self.step
        return self.now


def _clocked(tcp_server, step):
    def factory(host, port, *, ssl_context, timeout):
        return imaplib.IMAP4("127.0.0.1", tcp_server.port, timeout=timeout)

    return EmailAdapter(imap_factory=factory, monotonic=StepClock(step))


def test_idle_is_rearmed_at_the_interval_without_a_fetch(tcp_server, paired, monkeypatch):
    monkeypatch.setattr(mail, "IDLE_READ_TICK_SECONDS", 0.01)
    monkeypatch.setattr(mail, "IDLE_SAFETY_POLL_SECONDS", 10**9)
    adapter = _clocked(tcp_server, step=mail.IDLE_REARM_SECONDS / 4)
    session = StreamSession(paired.pk)

    def steps():
        tcp_server.wait_idle(3)
        session.request_stop()

    join = _drive(steps, session)
    assert adapter.run_session(paired, session) == "stopped"
    join()
    assert tcp_server.dones >= 2
    assert _verbs(tcp_server).count("STATUS") == 1  # only the first fetch
    assert tcp_server.connection_numbers == [1]


def test_the_safety_fetch_runs_without_a_notification(tcp_server, paired, monkeypatch):
    monkeypatch.setattr(mail, "IDLE_READ_TICK_SECONDS", 0.01)
    monkeypatch.setattr(mail, "IDLE_REARM_SECONDS", 10**9)
    adapter = _clocked(tcp_server, step=mail.IDLE_SAFETY_POLL_SECONDS / 4)
    session = StreamSession(paired.pk)

    def steps():
        tcp_server.wait_idle(3)
        session.request_stop()

    join = _drive(steps, session)
    assert adapter.run_session(paired, session) == "stopped"
    join()
    verbs = _verbs(tcp_server)
    third = [i for i, v in enumerate(verbs) if v == "IDLE"][2]
    assert verbs[:third].count("STATUS") == 3  # a fetch before each IDLE
    assert verbs[:third].count("DONE") == 2


class ManualClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def test_an_exists_in_the_same_read_as_the_rearm_ok_is_fetched(
    tcp_server, box, paired, monkeypatch, django_capture_on_commit_callbacks
):
    """Review m2: `* 5 EXISTS` arriving in one write with the tagged OK of
    a re-arm is dropped from the reader's buffer -- so it means "fetch"."""
    monkeypatch.setattr(mail, "IDLE_READ_TICK_SECONDS", 0.01)
    monkeypatch.setattr(mail, "IDLE_SAFETY_POLL_SECONDS", 10**9)
    clock = ManualClock()

    def factory(host, port, *, ssl_context, timeout):
        return imaplib.IMAP4("127.0.0.1", tcp_server.port, timeout=timeout)

    adapter = EmailAdapter(imap_factory=factory, monotonic=clock)
    session = StreamSession(paired.pk)

    def steps():
        tcp_server.wait_idle(1)
        time.sleep(0.3)  # the session has read `+` and its start time
        box.add(build_mail(message_id="<same-read@example.com>"))
        tcp_server.after_idle_ok = b"* 5 EXISTS\r\n"
        clock.now += mail.IDLE_REARM_SECONDS  # the re-arm is due
        tcp_server.wait_idle(2)
        session.request_stop()

    join = _drive(steps, session)
    with django_capture_on_commit_callbacks():
        assert adapter.run_session(paired, session) == "stopped"
    join()
    verbs = _verbs(tcp_server)
    second = [i for i, v in enumerate(verbs) if v == "IDLE"][1]
    assert verbs[:second].count("STATUS") == 2  # fetched before re-idling
    assert InboundMessage.objects.get().message_id == "<same-read@example.com>"


class CountingSession(StreamSession):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.oks = 0

    def mark_ok(self):
        self.oks += 1
        super().mark_ok()


def test_a_quiet_idle_keeps_stamping_last_ok(tcp_adapter, tcp_server, paired, fast_tick):
    """Review m1: every tick of a quiet IDLE calls `mark_ok()` (the stamp
    itself stays throttled to once a minute), so `channels_poll` never
    sees a healthy IDLE account as stale between safety fetches."""
    session = CountingSession(paired.pk)
    seen = []

    def steps():
        tcp_server.wait_idle(1)
        time.sleep(TICK / 2)
        seen.append(session.oks)  # the fetch and the continuation
        time.sleep(TICK * 4)
        seen.append(session.oks)
        session.request_stop()

    join = _drive(steps, session)
    assert tcp_adapter.run_session(paired, session) == "stopped"
    join()
    assert seen[1] - seen[0] >= 2, seen
    assert tcp_server.idles == 1  # no fetch or re-arm in between


def test_an_owner_settings_change_reconnects(tcp_adapter, tcp_server, paired, fast_tick):
    session = StreamSession(paired.pk)
    state = dict(paired.state)
    state[STATE_SETTINGS] = {**SETTINGS, "folder": "Other"}
    ChannelAccount.objects.filter(pk=paired.pk).update(state=state)
    assert tcp_adapter.run_session(paired, session) == "reconnect"
    assert tcp_server.idles == 0


def test_a_connect_failure_is_a_closed_code(paired):
    def refuse(host, port, *, ssl_context, timeout):
        raise ConnectionRefusedError("provider text")

    with pytest.raises(ChannelError) as exc:
        EmailAdapter(imap_factory=refuse).run_session(paired, StreamSession(paired.pk))
    assert exc.value.code == "network"


def test_the_existing_fakes_still_poll(email_adapter, email_account, mailbox):
    """`_poll` split into `_open` + `_fetch_new`: the poll path unchanged."""
    mailbox.add(build_mail())
    assert email_adapter.poll_once(email_account) == 0
    email_account.refresh_from_db()
    assert email_account.state[STATE_LAST_UID] == 1


# --- the mode hook and the `idle` setting ---


def test_session_mode_follows_the_setting_and_the_windows(email_account):
    adapter = EmailAdapter()
    assert adapter.session_mode(email_account) == "stream"
    email_account.state[STATE_SETTINGS] = {**SETTINGS, "idle": "off"}
    assert adapter.session_mode(email_account) == "poll"
    email_account.state[STATE_SETTINGS] = dict(SETTINGS)
    soon = (timezone.now() + timedelta(minutes=5)).isoformat()
    email_account.state[STATE_IDLE_UNSUPPORTED_UNTIL] = soon
    assert adapter.session_mode(email_account) == "poll"
    email_account.state[STATE_IDLE_UNSUPPORTED_UNTIL] = "not a time"
    assert adapter.session_mode(email_account) == "stream"
    del email_account.state[STATE_SETTINGS]
    assert adapter.session_mode(email_account) == "poll"


class HookAdapter:
    kind = "email"
    pollable = True
    streaming = False

    def __init__(self, mode):
        self.mode = mode
        self.polls = 0
        self.sessions = 0

    def session_mode(self, account):
        if isinstance(self.mode, Exception):
            raise self.mode
        return self.mode

    def poll_once(self, account):
        self.polls += 1

    def run_session(self, account, session):
        self.sessions += 1
        return "stopped"

    def send(self, account, external_id, text):  # pragma: no cover - unused
        raise AssertionError


@pytest.mark.parametrize(
    ("mode", "polls", "sessions"),
    [("stream", 0, 1), ("poll", 1, 0), ("bogus", 1, 0), (RuntimeError("x"), 1, 0)],
)
def test_the_runner_asks_the_hook_per_account(make_account, monkeypatch, mode, polls, sessions):
    account = make_account(kind="email")
    adapter = HookAdapter(mode)
    monkeypatch.setattr(runner, "get_adapter", lambda kind: adapter)
    Runner(sleep=lambda s: None, spawn=lambda target: target()).run_once()
    assert (adapter.polls, adapter.sessions) == (polls, sessions)
    assert account.pk


def test_a_session_whose_account_switches_to_polling_is_stopped(make_account, monkeypatch):
    account = make_account(kind="email")
    adapter = HookAdapter("stream")
    monkeypatch.setattr(runner, "get_adapter", lambda kind: adapter)
    loop = Runner(sleep=lambda s: None, spawn=lambda target: None)  # never runs
    assert loop.run_once() == {account.pk: "started"}
    session = loop._sessions[account.pk]
    adapter.mode = "poll"
    assert loop.run_once() == {account.pk: "ok"}
    assert session.stop.is_set()


def test_a_switch_to_streaming_skips_the_poll_interval(make_account, monkeypatch):
    """Review m5: IDLE turned back on starts a session on the next
    iteration, not after the 2-minute poll interval the last poll left."""
    account = make_account(kind="email")
    adapter = HookAdapter("poll")
    adapter.poll_interval_seconds = 120
    monkeypatch.setattr(runner, "get_adapter", lambda kind: adapter)
    loop = Runner(sleep=lambda s: None, spawn=lambda target: target())
    assert loop.run_once() == {account.pk: "ok"}
    assert loop.run_once() == {account.pk: "backoff"}  # the interval, polled
    adapter.mode = "stream"
    assert loop.run_once() == {account.pk: "started"}
    assert adapter.sessions == 1


def test_a_switch_to_streaming_keeps_a_failure_backoff(make_account, monkeypatch):
    account = make_account(kind="email")
    adapter = HookAdapter("poll")

    def failing(account):
        raise ChannelError("network")

    adapter.poll_once = failing
    monkeypatch.setattr(runner, "get_adapter", lambda kind: adapter)
    loop = Runner(sleep=lambda s: None, spawn=lambda target: target())
    assert loop.run_once() == {account.pk: "network"}
    adapter.mode = "stream"
    assert loop.run_once() == {account.pk: "backoff"}
    assert adapter.sessions == 0


def test_shutdown_runs_under_the_socket_lock(monkeypatch):
    """Review m4: the shutdown cannot interleave with the session's
    `attach_socket(None)` and close."""
    import socket

    session = StreamSession("x")
    held = []
    monkeypatch.setattr(
        runner, "_shutdown", lambda sock: held.append(session._socket_lock.locked())
    )
    left, right = socket.socketpair()
    try:
        session.attach_socket(left)
        session.request_stop()
        session.attach_socket(left)  # attached after the stop
        assert held == [True, True]
        session.attach_socket(None)
        session.request_stop()
        assert held == [True, True]  # nothing attached: nothing shut
    finally:
        left.close()
        right.close()


def test_request_stop_shuts_an_attached_socket_down():
    import socket

    left, right = socket.socketpair()
    try:
        session = StreamSession("x")
        session.attach_socket(left)
        session.request_stop()
        assert session.stop.is_set()
        assert left.recv(1) == b""  # shut down: EOF at once
        late, other = socket.socketpair()
        session.attach_socket(late)  # attached after the stop: shut at once
        assert late.recv(1) == b""
        late.close()
        other.close()
    finally:
        left.close()
        right.close()


def test_idle_is_a_setting_that_never_resets_the_cursor(email_account, owner, web_client):
    email_account.state = {
        **email_account.state,
        STATE_UIDVALIDITY: 7,
        STATE_LAST_UID: 42,
        STATE_IDLE_BACKOFF_UNTIL: (timezone.now() + timedelta(hours=1)).isoformat(),
    }
    email_account.save(update_fields=["state"])
    client = web_client(owner)
    url = f"{BASE}/accounts/{email_account.pk}"
    off = client.patch(url, {"email": {**SETTINGS, "idle": "off"}}, format="json")
    assert off.status_code == 200, off.content
    assert off.json()["email"]["idle"] == "off"
    email_account.refresh_from_db()
    assert email_account.state[STATE_LAST_UID] == 42
    assert EmailAdapter().session_mode(email_account) == "poll"
    on = client.patch(url, {"email": {**SETTINGS, "idle": "auto"}}, format="json")
    assert on.status_code == 200
    email_account.refresh_from_db()
    assert email_account.state[STATE_LAST_UID] == 42
    assert STATE_IDLE_BACKOFF_UNTIL not in email_account.state  # tried again now
    bad = client.patch(url, {"email": {**SETTINGS, "idle": "always"}}, format="json")
    assert bad.status_code == 400
    # A connection change still resets the cursor and the IDLE windows.
    email_account.state[STATE_IDLE_UNSUPPORTED_UNTIL] = timezone.now().isoformat()
    email_account.save(update_fields=["state"])
    moved = client.patch(url, {"email": {**SETTINGS, "folder": "Elsewhere"}}, format="json")
    assert moved.status_code == 200
    email_account.refresh_from_db()
    assert STATE_LAST_UID not in email_account.state
    assert STATE_IDLE_UNSUPPORTED_UNTIL not in email_account.state


def test_clean_settings_defaults_idle_to_auto():
    assert clean_settings(dict(SETTINGS))["idle"] == "auto"


# --- permission matrix: the email account PATCH with `idle` ---


def _patch(client, account):
    return client.patch(
        f"{BASE}/accounts/{account.pk}", {"email": {**SETTINGS, "idle": "off"}}, format="json"
    )


def _idle_of(account):
    account.refresh_from_db()
    return account.state[STATE_SETTINGS].get("idle", "auto")


def test_idle_patch_owner_web_is_200(email_account, owner, web_client):
    assert _patch(web_client(owner), email_account).status_code == 200
    assert _idle_of(email_account) == "off"


def test_idle_patch_anonymous_is_401(email_account):
    assert _patch(APIClient(), email_account).status_code == 401
    assert _idle_of(email_account) == "auto"


@pytest.mark.parametrize("kind", ["cli", "openai", "hook"])
def test_idle_patch_low_trust_pats_are_refused(email_account, owner, kind):
    raw, _ = make_pat(owner, email_account.workspace, kind)
    response = _patch(bearer(raw, trigger=None), email_account)
    assert response.status_code in (401, 403), response.content
    assert _idle_of(email_account) == "auto"


def test_idle_patch_node_secret_and_voice_token_are_401(email_account, owner):
    _, secret = pair_node(owner)
    assert _patch(bearer(secret, trigger=None), email_account).status_code == 401
    token = mint_token(secret)
    assert _patch(bearer(token), email_account).status_code == 401
    assert _idle_of(email_account) == "auto"


def test_idle_patch_member_is_403_and_stranger_404(email_account, stranger, web_client):
    assert _patch(web_client(stranger), email_account).status_code == 404
    WorkspaceMember.objects.create(
        workspace=email_account.workspace, user=stranger, role=WorkspaceMember.Role.ADMIN
    )
    assert _patch(web_client(stranger), email_account).status_code == 403
    assert _idle_of(email_account) == "auto"


def _lock_held(account_id):
    from django.db import connections

    key = advisory_key(account_id)
    with connections["default"].cursor() as cursor:
        cursor.execute(
            "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' "
            "AND objsubid = 1 AND ((classid::bigint << 32) | objid::bigint) = %s",
            [key],
        )
        return cursor.fetchone()[0] > 0
