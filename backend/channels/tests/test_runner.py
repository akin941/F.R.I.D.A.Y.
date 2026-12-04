"""`manage.py run_channels` (Phase 16 D3): one poller per account through a
Postgres advisory lock, `last_ok_at` / `last_error` written by the loop,
capped backoff on errors, an injectable single iteration. The end-to-end
`run_channels --once` -> `channels_poll` PASS check lives in
ops/tests/test_preflight_channels.py (channels never imports ops)."""

import io
import threading

import pytest
from django.core.management import call_command
from django.db import connections

from channels import runner
from channels.adapters.telegram import TelegramError
from channels.models import ChannelAccount
from channels.runner import (
    BACKOFF_CAP_SECONDS,
    Runner,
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


class ScriptedAdapter:
    """A pollable stand-in: raises the scripted errors in turn, then succeeds."""

    kind = "telegram"
    pollable = True

    def __init__(self, *errors):
        self.errors = list(errors)
        self.polls = 0

    def poll_once(self, account):
        self.polls += 1
        if self.errors:
            raise self.errors.pop(0)
        return 0

    def send(self, account, external_id, text):  # pragma: no cover - unused
        raise AssertionError


@pytest.fixture
def scripted(monkeypatch):
    def install(*errors):
        adapter = ScriptedAdapter(*errors)
        monkeypatch.setattr(runner, "get_adapter", lambda kind: adapter)
        return adapter

    return install


@pytest.fixture
def clock():
    return Clock()


def make_runner(clock):
    return Runner(sleep=clock.sleep, monotonic=clock.monotonic)


def test_a_successful_poll_stamps_last_ok_and_clears_the_error(make_account, scripted, clock):
    account = make_account(last_error="timeout")
    adapter = scripted()
    assert make_runner(clock).run_once() == {account.pk: "ok"}
    account.refresh_from_db()
    assert account.last_ok_at is not None and account.last_error == ""
    assert adapter.polls == 1


def test_a_failed_poll_records_the_code_and_backs_off_capped(make_account, scripted, clock):
    account = make_account()
    adapter = scripted(*(TelegramError("auth_failed") for _ in range(12)))
    loop = make_runner(clock)
    assert loop.run_once() == {account.pk: "auth_failed"}
    account.refresh_from_db()
    assert account.last_error == "auth_failed" and account.last_ok_at is None
    # Backing off: the next iteration does not poll.
    assert loop.run_once() == {account.pk: "backoff"}
    assert adapter.polls == 1
    clock.now += backoff_seconds(1)
    assert loop.run_once() == {account.pk: "auth_failed"}
    assert [backoff_seconds(n) for n in (1, 2, 3)] == [2, 4, 8]
    assert backoff_seconds(50) == BACKOFF_CAP_SECONDS


def test_an_unexpected_crash_is_a_closed_code_and_the_loop_survives(
    make_account, scripted, clock, caplog
):
    account = make_account()
    scripted(RuntimeError("https://api.telegram.org/botSECRET/getUpdates"))
    assert make_runner(clock).run_once() == {account.pk: "internal_error"}
    account.refresh_from_db()
    assert account.last_error == "internal_error"
    assert "SECRET" not in caplog.text


def test_a_disabled_account_is_skipped(make_account, scripted, clock):
    make_account(enabled=False)
    adapter = scripted()
    assert make_runner(clock).run_once() == {}
    assert adapter.polls == 0


def test_a_kind_without_a_poller_is_skipped(make_account, clock, monkeypatch):
    monkeypatch.setattr(runner, "get_adapter", lambda kind: None)
    make_account(kind="email")
    assert make_runner(clock).run_once() == {}


def test_a_timed_poller_is_due_again_only_after_its_interval(make_account, scripted, clock):
    """Email (D6) polls every `poll_interval_seconds`, not back to back."""
    account = make_account(kind="email")
    adapter = scripted()
    adapter.poll_interval_seconds = 120
    loop = make_runner(clock)
    assert loop.run_once() == {account.pk: "ok"}
    assert loop.run_once() == {account.pk: "backoff"}
    clock.now += 119
    assert loop.run_once() == {account.pk: "backoff"}
    clock.now += 1
    assert loop.run_once() == {account.pk: "ok"}
    assert adapter.polls == 2


def test_webhook_mode_does_not_poll_telegram(make_account, settings, clock):
    settings.TELEGRAM_MODE = "webhook"
    make_account()
    assert make_runner(clock).run_once() == {}


def test_only_registered_pollable_adapters_poll(make_account, settings, clock, adapters):
    """The FakeAdapters are not pollable: nothing to do."""
    make_account()
    assert make_runner(clock).run_once() == {}


def test_a_second_process_holding_the_lock_skips_the_account(make_account, scripted, clock):
    account = make_account()
    adapter = scripted()
    held = threading.Event()
    release = threading.Event()

    def other_process():
        # A thread gets its own database connection: another session.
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
    try:
        assert held.wait(10)
        assert make_runner(clock).run_once() == {account.pk: "locked"}
        assert adapter.polls == 0
    finally:
        release.set()
        thread.join(10)
    assert make_runner(clock).run_once() == {account.pk: "ok"}


def test_the_lock_is_released_after_each_poll(make_account):
    account = make_account()
    with account_lock(account.pk) as first:
        assert first is True
    with account_lock(account.pk) as again:
        assert again is True


def test_advisory_keys_are_stable_signed_64_bit():
    key = advisory_key("0b0c7f1e-0000-4000-8000-000000000000")
    assert key == advisory_key("0b0c7f1e-0000-4000-8000-000000000000")
    assert -(2**63) <= key < 2**63
    assert key != advisory_key("0b0c7f1e-0000-4000-8000-000000000001")


def test_run_loops_until_the_iteration_cap_and_idles_without_work(clock):
    loop = make_runner(clock)
    assert loop.run(max_iterations=3) == 3
    assert clock.slept == [runner.IDLE_SLEEP_SECONDS] * 2


def test_stop_ends_the_loop(clock, make_account, scripted):
    make_account()
    scripted()
    loop = make_runner(clock)
    loop.stop()
    assert loop.run() == 0


def test_the_command_once_records_a_missing_token(make_account, settings):
    settings.TELEGRAM_BOT_TOKEN = ""
    account = make_account()
    out = io.StringIO()
    call_command("run_channels", "--once", stdout=out)
    assert "polled 1 account(s)" in out.getvalue()
    account.refresh_from_db()
    assert account.last_error == "credential_missing" and account.last_ok_at is None
    assert ChannelAccount.objects.get(pk=account.pk).enabled


def test_a_dead_connection_at_unlock_closes_it_instead_of_crashing(make_account, monkeypatch):
    """Reviewer minor 4: the unlock's DatabaseError is swallowed and the
    connection closed (a dead session already released its lock)."""
    from unittest import mock

    from django.db import DatabaseError

    account = make_account()
    fake = mock.MagicMock()
    lock_cursor = mock.MagicMock()
    lock_cursor.__enter__.return_value.fetchone.return_value = (True,)
    fake.cursor.side_effect = [lock_cursor, DatabaseError("server closed the connection")]
    monkeypatch.setattr(runner, "connection", fake)
    with account_lock(account.pk) as acquired:
        assert acquired is True
    fake.close.assert_called_once()
