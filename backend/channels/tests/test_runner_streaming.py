"""`manage.py run_channels` streaming sessions (Phase 16 D4): one session
thread per Discord/Slack account holding the account's advisory lock for the
whole connection, `last_ok_at` stamped by the session, `reconnect` restarted
at once, failures backed off (capped, reset by a healthy session), sessions
stopped when the account is disabled or the runner stops."""

import threading

import pytest
from django.db import connections

from channels import runner
from channels.adapters.base import ChannelError
from channels.models import ChannelAccount
from channels.runner import (
    OK_STAMP_SECONDS,
    Runner,
    StreamSession,
    account_lock,
    advisory_key,
    backoff_seconds,
)

pytestmark = pytest.mark.django_db


class Clock:
    def __init__(self):
        self.now = 1000.0
        self.slept = []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds


@pytest.fixture
def clock():
    return Clock()


def _lock_held(account_id):
    key = advisory_key(account_id)
    with connections["default"].cursor() as cursor:
        cursor.execute(
            "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' "
            "AND objsubid = 1 AND ((classid::bigint << 32) | objid::bigint) = %s",
            [key],
        )
        return cursor.fetchone()[0] > 0


class StreamingAdapter:
    """A streaming stand-in: each session plays the next scripted result (an
    outcome string or an exception), marking itself healthy first when asked."""

    kind = "discord"
    streaming = True

    def __init__(self, *results, healthy=False):
        self.results = list(results)
        self.healthy = healthy
        self.sessions = 0
        self.locked_while_running = []

    def run_session(self, account, session):
        self.sessions += 1
        self.locked_while_running.append(_lock_held(account.pk))
        if self.healthy:
            session.mark_ok()
        result = self.results.pop(0) if self.results else "stopped"
        if isinstance(result, Exception):
            raise result
        return result

    def send(self, account, external_id, text):  # pragma: no cover - unused
        raise AssertionError


@pytest.fixture
def streaming_adapter(monkeypatch):
    def install(*results, healthy=False):
        adapter = StreamingAdapter(*results, healthy=healthy)
        monkeypatch.setattr(runner, "get_adapter", lambda kind: adapter)
        return adapter

    return install


def inline(target):
    """`spawn` for tests: the session runs to its end on this thread (and on
    this test's database connection)."""
    target()


def make_runner(clock, spawn=inline):
    return Runner(sleep=clock.sleep, monotonic=clock.monotonic, spawn=spawn)


def test_a_streaming_account_gets_a_session_that_holds_the_lock(
    make_account, streaming_adapter, clock
):
    account = make_account(kind="discord")
    adapter = streaming_adapter("reconnect", healthy=True)
    loop = make_runner(clock)
    assert loop.run_once() == {account.pk: "started"}
    assert adapter.sessions == 1 and adapter.locked_while_running == [True]
    account.refresh_from_db()
    assert account.last_ok_at is not None and account.last_error == ""
    assert not _lock_held(account.pk)  # released when the session ended
    # `reconnect` restarts at once, without a backoff.
    assert loop.run_once() == {account.pk: "started"}
    assert adapter.sessions == 2


def test_a_failed_session_backs_off_and_records_the_code(make_account, streaming_adapter, clock):
    account = make_account(kind="slack")
    adapter = streaming_adapter(*(ChannelError("auth_failed") for _ in range(3)))
    loop = make_runner(clock)
    assert loop.run_once() == {account.pk: "started"}
    # The ended session is booked on the next iteration.
    assert loop.run_once() == {account.pk: "auth_failed"}
    account.refresh_from_db()
    assert account.last_error == "auth_failed" and account.last_ok_at is None
    assert loop.run_once() == {account.pk: "backoff"}
    assert adapter.sessions == 1
    clock.now += backoff_seconds(1)
    assert loop.run_once() == {account.pk: "started"}
    assert loop.run_once() == {account.pk: "auth_failed"}
    assert loop._failures[account.pk] == 2


def test_a_healthy_session_that_drops_restarts_the_backoff_count(
    make_account, streaming_adapter, clock
):
    account = make_account(kind="discord")
    streaming_adapter(ChannelError("network"), healthy=True)
    loop = make_runner(clock)
    loop._failures[account.pk] = 6
    loop.run_once()
    assert loop.run_once() == {account.pk: "network"}
    assert loop._failures[account.pk] == 1


def test_a_crashing_session_is_internal_error_without_its_text(
    make_account, streaming_adapter, clock, caplog
):
    account = make_account(kind="discord")
    streaming_adapter(RuntimeError("wss://x/?ticket=SECRET-CANARY"))
    loop = make_runner(clock)
    loop.run_once()
    assert loop.run_once() == {account.pk: "internal_error"}
    assert "SECRET-CANARY" not in caplog.text


def test_a_running_session_is_not_doubled_and_is_stopped_when_disabled(
    make_account, streaming_adapter, clock
):
    account = make_account(kind="discord")
    streaming_adapter()
    pending = []
    loop = make_runner(clock, spawn=pending.append)
    assert loop.run_once() == {account.pk: "started"}
    assert loop.run_once() == {account.pk: "streaming"}
    assert len(pending) == 1
    session = loop._sessions[account.pk]
    ChannelAccount.objects.filter(pk=account.pk).update(enabled=False)
    assert loop.run_once() == {}
    assert session.stop.is_set()
    pending[0]()  # the thread runs late: re-read under the lock, it ends
    assert session.outcome == "disabled"
    loop.run_once()
    assert account.pk not in loop._sessions


def test_stop_stops_every_session(make_account, streaming_adapter, clock):
    make_account(kind="discord")
    make_account(kind="slack")
    streaming_adapter()
    loop = make_runner(clock, spawn=lambda target: None)
    loop.run_once()
    assert len(loop._sessions) == 2
    loop.stop()
    assert all(s.stop.is_set() for s in loop._sessions.values())


def test_a_session_another_process_holds_is_locked_then_retried(
    make_account, streaming_adapter, clock
):
    account = make_account(kind="slack")
    adapter = streaming_adapter()
    held = threading.Event()
    release = threading.Event()

    def other_process():
        connection = connections["default"]
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_advisory_lock(%s)", [advisory_key(account.pk)])
                held.set()
                release.wait(10)
                cursor.execute("SELECT pg_advisory_unlock(%s)", [advisory_key(account.pk)])
        finally:
            connection.close()

    thread = threading.Thread(target=other_process)
    thread.start()
    loop = make_runner(clock)
    try:
        assert held.wait(10)
        loop.run_once()
        assert loop.run_once() == {account.pk: "locked"}
        assert adapter.sessions == 0
        assert loop.run_once() == {account.pk: "backoff"}
    finally:
        release.set()
        thread.join(10)
    clock.now += runner.IDLE_SLEEP_SECONDS
    assert loop.run_once() == {account.pk: "started"}
    assert adapter.sessions == 1


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
@pytest.mark.parametrize("fails", [False, True])
def test_the_session_thread_closes_its_database_connection(monkeypatch, fails):
    """The thread's own connection (and with it any advisory lock) is
    closed when the session ends, even when the body raised."""
    from unittest import mock

    fake = mock.Mock()
    monkeypatch.setattr(runner, "connection", fake)
    ran = threading.Event()

    def target():
        ran.set()
        if fails:
            raise RuntimeError("boom")

    thread = runner._spawn_thread(target)
    thread.join(5)
    assert ran.is_set() and not thread.is_alive()
    fake.close.assert_called_once()


def test_a_reconnect_storm_before_ready_backs_off(make_account, streaming_adapter, clock):
    """A provider that keeps saying `reconnect` before the session ever
    became healthy is backed off, not redialled in a hot loop."""
    account = make_account(kind="discord")
    adapter = streaming_adapter(*(["reconnect"] * 4), healthy=False)
    loop = make_runner(clock)
    waits = []
    for _ in range(3):
        loop.run_once()  # starts a session
        assert loop.run_once() == {account.pk: "reconnect"}
        waits.append(loop._not_before[account.pk] - clock.now)
        clock.now = loop._not_before[account.pk]
    assert waits == [backoff_seconds(1), backoff_seconds(2), backoff_seconds(3)]
    assert adapter.sessions == 3


def test_a_stopped_session_the_runner_did_not_stop_backs_off(
    make_account, streaming_adapter, clock
):
    account = make_account(kind="slack")
    streaming_adapter("stopped")
    loop = make_runner(clock)
    loop.run_once()
    assert loop.run_once() == {account.pk: "stopped"}
    assert loop._not_before[account.pk] > clock.now


def test_shutdown_shares_one_deadline(monkeypatch):
    """Two hung session threads: `shutdown` waits about `timeout` in all,
    not `timeout` per thread."""
    import time as real_time

    loop = Runner()
    release = threading.Event()
    for account_id in ("a", "b"):
        session = StreamSession(account_id)
        session.thread = threading.Thread(target=release.wait, args=(5,), daemon=True)
        session.thread.start()
        loop._sessions[account_id] = session
    started = real_time.monotonic()
    loop.shutdown(timeout=0.3)
    elapsed = real_time.monotonic() - started
    release.set()
    assert elapsed < 0.55
    assert all(s.stop.is_set() for s in loop._sessions.values())


def test_the_default_connector_is_blocked_under_test_settings(settings):
    from channels.adapters import network
    from channels.adapters.wsclient import WsClosed, connect

    settings.CHANNELS_BLOCK_NETWORK = True
    blocked = network.default_ws_connect()
    assert blocked is not connect
    with pytest.raises(WsClosed) as caught:
        blocked("wss://gateway.discord.gg/?v=10&encoding=json")
    assert caught.value.code == "refused"
    assert network.default_transport() is not None
    settings.CHANNELS_BLOCK_NETWORK = False
    assert network.default_ws_connect() is connect
    assert network.default_transport() is None


def test_a_finished_session_wakes_the_loop():
    woke = threading.Event()
    session = StreamSession("x", on_done=woke.set)
    session.finish("reconnect")
    assert woke.is_set() and session.done.is_set()


def test_mark_ok_stamps_at_most_once_a_minute(make_account, clock):
    account = make_account(kind="discord")
    session = StreamSession(account.pk, monotonic=clock.monotonic)
    session.mark_ok()
    account.refresh_from_db()
    first = account.last_ok_at
    assert first is not None
    session.mark_ok()
    account.refresh_from_db()
    assert account.last_ok_at == first
    clock.now += OK_STAMP_SECONDS
    session.mark_ok()
    account.refresh_from_db()
    assert account.last_ok_at > first and session.healthy


def test_lock_released_after_the_context(make_account):
    account = make_account(kind="discord")
    with account_lock(account.pk) as acquired:
        assert acquired and _lock_held(account.pk)
    assert not _lock_held(account.pk)
