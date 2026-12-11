"""The channels poller (Phase 16 D3): what `manage.py run_channels` runs.

One long-running process loops over the enabled accounts whose kind has a
pollable adapter. Each poll holds a Postgres advisory lock keyed on the
account id (`pg_try_advisory_lock`), so a second process -- a restarted
container overlapping the old one, a second replica -- skips the account
instead of double-polling it (the Bot API would answer 409 anyway). A poll
that succeeds stamps `last_ok_at` and clears `last_error`; one that fails
records the closed error code (never provider text) and the account backs
off exponentially, capped at `BACKOFF_CAP_SECONDS`.

Poison updates: an update whose storing keeps failing (not one that is
merely refused or unusable -- those are skipped and the cursor moves on)
stays at the head of the queue, because the cursor only advances past an
update once it is stored. The account then backs off and `last_error`
shows the code until the cause is fixed; nothing after it is lost, and
nothing is skipped silently.

Accounts are polled one after the other: Telegram's 25-second long poll,
Signal's 10-second `receive` on the local signal-cli daemon (D5), and
email's IMAP check (D6), which is due again only after the adapter's
`poll_interval_seconds` (2 minutes). `Runner.run_once()` is one
iteration (the tests' seam); `Runner.run()` loops until `stop()`.

Streaming kinds (Phase 16 D4: the Discord gateway, Slack Socket Mode) do not
fit a 25-second poll: a websocket stays open for hours. For each enabled
account whose adapter is `streaming`, the loop keeps **one session thread**
(`StreamSession`) alive:

- The thread takes the account's advisory lock on its own database
  connection (Django connections are per thread, so it is its own Postgres
  session) and **holds it for the session's whole life**, then releases it
  and closes the connection. A second `channels` process gets `locked` and
  retries after `IDLE_SLEEP_SECONDS`: one connection per account, ever.
- `adapter.run_session(account, session)` runs the websocket until it ends
  or `session.stop` is set. It stores each message with `accept_envelope`
  (its own committed transaction) *before* it advances its cursor -- the
  Discord resume sequence, the Slack ack -- so the D3 guarantee holds: a
  crash redelivers, the `InboundMessage` dedupe row drops the copy.
- `session.mark_ok()` (a heartbeat ACK, Slack's hello, an acked envelope)
  stamps `last_ok_at` at most once a minute, so `channels_poll` stays
  meaningful for streaming kinds.
- When the thread ends, the loop books the outcome: a `reconnect` the
  provider asked for after the session became healthy, and a `stopped`
  the runner itself asked for, restart at once; anything else -- a
  `reconnect` before READY/hello included, so a disconnect storm cannot
  hot-loop -- is a failure with the same capped backoff as a poll. A session that
  had been healthy restarts the count, so a drop after hours of service
  waits `BACKOFF_BASE_SECONDS`, not the cap.
- An account that is disabled (or whose adapter is gone) has its session
  stopped on the next iteration; `stop()` stops them all and `run()` joins
  them before it returns, so the locks are released.

Per-account mode (Phase 20 D7, ADR-024 decision 6): an adapter may define
`session_mode(account) -> "stream" | "poll"`; the runner asks it every
iteration (email: an IMAP IDLE session unless the owner turned IDLE off or
a fallback window is open). Without the hook the class attributes decide,
so Telegram, Discord, Slack and Signal are unchanged. A session outcome in
the adapter's `fallback_outcomes` (email's `idle_unsupported`) is a mode
switch, not a failure; a session whose account is now polled is stopped.
`stop()` also shuts down a socket the session attached
(`StreamSession.attach_socket`), so a blocked read ends at once.

Memory: one thread, one socket and one database connection per streaming
account inside the single `channels` process (256 MB); no event loop, no
extra process. Tests pass `spawn=` to run a session inline.
"""

import hashlib
import logging
import socket
import threading
import time
from contextlib import contextmanager

from django.conf import settings
from django.db import DatabaseError, close_old_connections, connection
from django.utils import timezone

from channels.adapters import get_adapter
from channels.adapters.base import ChannelError
from channels.models import ChannelAccount
from core.channels import CHANNEL_TELEGRAM

logger = logging.getLogger(__name__)

BACKOFF_BASE_SECONDS = 2
BACKOFF_CAP_SECONDS = 300
# Nothing to poll (no enabled account, every one backing off or locked):
# wait this long before looking again.
IDLE_SLEEP_SECONDS = 15
_LOCK_NAMESPACE = b"friday.channels.poll:"
# A streaming session stamps `last_ok_at` at most this often.
OK_STAMP_SECONDS = 60
# `shutdown()` waits at most this long in total for the session threads.
SESSION_JOIN_SECONDS = 5


def advisory_key(account_id):
    """A stable signed 64-bit Postgres advisory-lock key for one account."""
    digest = hashlib.sha256(_LOCK_NAMESPACE + str(account_id).encode()).digest()
    return int.from_bytes(digest[:8], "big", signed=True)


@contextmanager
def account_lock(account_id):
    """Yields True when this process holds the account's poll lock for the
    block, False when another process does."""
    key = advisory_key(account_id)
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_try_advisory_lock(%s)", [key])
        acquired = bool(cursor.fetchone()[0])
    try:
        yield acquired
    finally:
        if acquired:
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SELECT pg_advisory_unlock(%s)", [key])
            except DatabaseError:
                # A dead connection already released the session lock;
                # drop it so the next iteration reconnects instead of
                # crashing run().
                logger.warning("channel poll lock release failed; reconnecting")
                connection.close()


def pollable(kind):
    """The registered adapter for `kind` when it polls in this deployment;
    Telegram polls only in `TELEGRAM_MODE=poll` (webhook mode is for a
    future VPS, ADR-020)."""
    if kind == CHANNEL_TELEGRAM and settings.TELEGRAM_MODE != "poll":
        return None
    adapter = get_adapter(kind)
    if adapter is None or not getattr(adapter, "pollable", False):
        return None
    return adapter


def streaming(kind):
    """The registered adapter for `kind` when it keeps a websocket session
    (`streaming = True`: Discord, Slack)."""
    adapter = get_adapter(kind)
    if adapter is None or not getattr(adapter, "streaming", False):
        return None
    return adapter


MODE_STREAM = "stream"
MODE_POLL = "poll"


def session_mode(adapter, account):
    """Phase 20 D7: `stream` or `poll` for this account. An adapter with a
    `session_mode(account)` hook decides per account (email: IDLE when the
    server offers it, else polled); every other adapter by its class
    attributes, as before. A hook that fails or answers anything else
    falls back to the class attributes."""
    default = MODE_STREAM if getattr(adapter, "streaming", False) else MODE_POLL
    hook = getattr(adapter, "session_mode", None)
    if not callable(hook):
        return default
    try:
        mode = hook(account)
    except Exception as exc:  # noqa: BLE001 -- the loop must survive
        logger.error("channel mode hook failed: kind=%s error=%s", account.kind, type(exc).__name__)
        return default
    return mode if mode in (MODE_STREAM, MODE_POLL) else default


class StreamSession:
    """One streaming connection of one account, run by a session thread.
    The adapter reads `stop` and calls `mark_ok()`; the runner reads
    `done`, `outcome` and `healthy`. An adapter whose session blocks on a
    socket (email IDLE, D7) registers it with `attach_socket`, so
    `request_stop()` shuts it down and the stop never waits for a tick."""

    def __init__(self, account_id, *, monotonic=time.monotonic, on_done=None):
        self.account_id = account_id
        self.stop = threading.Event()
        self.done = threading.Event()
        self.outcome = None
        self.healthy = False
        self.thread = None
        self._monotonic = monotonic
        self._on_done = on_done
        self._last_stamp = None
        self._socket = None
        self._socket_lock = threading.Lock()

    def attach_socket(self, sock):
        """Register (or, with None, forget) the session's socket. A stop
        requested before it was attached shuts it down at once."""
        with self._socket_lock:
            self._socket = sock
            if sock is not None and self.stop.is_set():
                _shutdown(sock)

    def request_stop(self):
        """Set `stop` and shut the attached socket down (`SHUT_RDWR`): a
        thread blocked reading it wakes at once. Under the lock, so the
        session's `attach_socket(None)` and close cannot interleave with
        it (never a shutdown of a closed, possibly reused descriptor)."""
        with self._socket_lock:
            self.stop.set()
            if self._socket is not None:
                _shutdown(self._socket)

    def mark_ok(self):
        self.healthy = True
        now = self._monotonic()
        if self._last_stamp is not None and now - self._last_stamp < OK_STAMP_SECONDS:
            return
        self._last_stamp = now
        ChannelAccount.objects.filter(pk=self.account_id).update(
            last_ok_at=timezone.now(), last_error="", updated_at=timezone.now()
        )

    def finish(self, outcome):
        self.outcome = outcome
        self.done.set()
        if self._on_done is not None:
            self._on_done()


def _shutdown(sock):
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass  # already closed or never connected


def _spawn_thread(target):
    """Run `target` in a daemon thread that closes its own database
    connection (and with it any advisory lock) when it ends."""

    def body():
        try:
            target()
        finally:
            connection.close()

    thread = threading.Thread(target=body, daemon=True, name="channels-session")
    thread.start()
    return thread


def backoff_seconds(failures):
    if failures <= 0:
        return 0
    return min(BACKOFF_CAP_SECONDS, BACKOFF_BASE_SECONDS * 2 ** (failures - 1))


class Runner:
    def __init__(self, *, sleep=None, monotonic=time.monotonic, spawn=_spawn_thread):
        # A session ending wakes the loop at once (the default sleep waits
        # on this event), so a reconnect does not wait for the idle timer.
        self._wake = threading.Event()
        self._sleep = sleep or self._wait
        self._monotonic = monotonic
        self._spawn = spawn
        self._failures = {}  # account id -> consecutive failures
        self._not_before = {}  # account id -> monotonic time
        self._sessions = {}  # account id -> StreamSession
        self._modes = {}  # account id -> the mode of the last iteration (D7)
        self._stopped = False

    def _wait(self, seconds):
        self._wake.wait(seconds)
        self._wake.clear()

    def stop(self):
        self._stopped = True
        for session in list(self._sessions.values()):
            session.request_stop()
        self._wake.set()

    def shutdown(self, timeout=SESSION_JOIN_SECONDS):
        """Stop every session and wait for the threads (locks released),
        all within one shared `timeout` -- inside compose's 10 s stop grace
        however many accounts there are. A thread still running after it
        is a daemon: the process exit closes its socket and connection."""
        for session in list(self._sessions.values()):
            session.request_stop()
        deadline = time.monotonic() + timeout
        for session in list(self._sessions.values()):
            if session.thread is not None:
                session.thread.join(max(0.0, deadline - time.monotonic()))

    def _accounts(self):
        return list(
            ChannelAccount.objects.filter(enabled=True)
            .select_related("workspace")
            .order_by("kind", "created_at")
        )

    def run_once(self):
        """Poll every due, enabled, pollable account once and supervise the
        streaming accounts' sessions. Returns `{account id: outcome}` with
        outcome `ok`, `locked`, `backoff`, `started`, `streaming`,
        `disabled` or the closed error code."""
        if not connection.in_atomic_block:
            # A long-running loop drops a broken or expired connection.
            close_old_connections()
        outcomes = {}
        live = set()
        now = self._monotonic()
        for account in self._accounts():
            poller = pollable(account.kind)
            adapter = poller or streaming(account.kind)
            if adapter is None:
                continue
            # D7: per account -- an email account streams (IDLE) or polls.
            mode = session_mode(adapter, account)
            if mode == MODE_STREAM and not hasattr(adapter, "run_session"):
                mode = MODE_POLL
            previous = self._modes.get(account.pk)
            self._modes[account.pk] = mode
            if mode == MODE_STREAM and previous == MODE_POLL and not self._failures.get(account.pk):
                # Switched to a session (e.g. IDLE turned back on): the
                # poll interval the last good poll left does not apply; a
                # failure's backoff still does.
                self._not_before.pop(account.pk, None)
            if mode == MODE_STREAM:
                live.add(account.pk)
                outcomes[account.pk] = self._supervise(adapter, account)
                continue
            if poller is None:
                continue
            if self._not_before.get(account.pk, 0) > now:
                outcomes[account.pk] = "backoff"
                continue
            outcomes[account.pk] = self._poll(poller, account)
        for account_id, session in list(self._sessions.items()):
            if account_id not in live:
                # Disabled, deleted, its adapter gone or now polled: end
                # the session.
                session.request_stop()
                if session.done.is_set():
                    del self._sessions[account_id]
        return outcomes

    # --- streaming sessions (Phase 16 D4) ---

    def _supervise(self, adapter, account):
        """Keep one session thread for a streaming account. Returns
        `streaming` (running), `started`, `backoff`, `locked` or the closed
        code the last session ended with."""
        session = self._sessions.get(account.pk)
        if session is not None and not session.done.is_set():
            return "streaming"
        result = None
        if session is not None:
            del self._sessions[account.pk]
            result = self._book(account, session, adapter)
        if self._not_before.get(account.pk, 0) > self._monotonic():
            return result or "backoff"
        session = StreamSession(account.pk, monotonic=self._monotonic, on_done=self._wake.set)
        self._sessions[account.pk] = session
        session.thread = self._spawn(lambda: self._run_session(adapter, account.pk, session))
        return result or "started"

    def _book(self, account, session, adapter=None):
        """Record how a finished session ended; returns the outcome when it
        was a failure, None when it restarts at once."""
        outcome = session.outcome or "internal_error"
        if session.healthy:
            self._failures.pop(account.pk, None)
            self._not_before.pop(account.pk, None)
        if outcome in getattr(adapter, "fallback_outcomes", ()):
            # D7: the account polls from the next iteration (e.g. the
            # server has no IDLE) -- a mode switch, not a failure.
            self._failures.pop(account.pk, None)
            self._not_before.pop(account.pk, None)
            return outcome
        # At once only for a provider-asked reconnect of a session that
        # served (READY/hello seen), or a stop the runner itself asked for.
        # A session that never became healthy is a failure, so a disconnect
        # storm backs off instead of hot-looping.
        if outcome == "reconnect" and session.healthy:
            return None
        if outcome == "stopped" and session.stop.is_set():
            return None
        if outcome == "locked":
            self._not_before[account.pk] = self._monotonic() + IDLE_SLEEP_SECONDS
            return "locked"
        if outcome == "disabled":
            return "disabled"
        return self._failed(account, outcome)

    def _run_session(self, adapter, account_id, session):
        """The session thread's body: the advisory lock for the whole
        connection, then the adapter's `run_session`."""
        outcome = "internal_error"
        try:
            with account_lock(account_id) as acquired:
                if not acquired:
                    outcome = "locked"
                    return
                account = (
                    ChannelAccount.objects.select_related("workspace").filter(pk=account_id).first()
                )
                if account is None or not account.enabled:
                    outcome = "disabled"
                    return
                try:
                    outcome = adapter.run_session(account, session) or "stopped"
                except ChannelError as exc:
                    outcome = exc.code if isinstance(exc.code, str) and exc.code else "failed"
                except Exception as exc:  # noqa: BLE001 -- the thread must end cleanly
                    # The class name only: the text could carry a URL or text.
                    logger.error(
                        "channel session crashed: kind=%s error=%s",
                        account.kind,
                        type(exc).__name__,
                    )
                    outcome = "internal_error"
        except Exception as exc:  # noqa: BLE001 -- e.g. the database is down
            logger.error("channel session failed to start: error=%s", type(exc).__name__)
            outcome = "internal_error"
        finally:
            session.finish(outcome)

    def _poll(self, adapter, account):
        with account_lock(account.pk) as acquired:
            if not acquired:
                return "locked"
            # Re-read under the lock: the cursor another process advanced.
            account.refresh_from_db()
            if not account.enabled:
                return "disabled"
            try:
                adapter.poll_once(account)
            except ChannelError as exc:
                return self._failed(account, exc.code)
            except Exception as exc:  # noqa: BLE001 -- the loop must survive
                # The class name only: an exception's text could carry a URL
                # (and with it a token) or message text.
                logger.error(
                    "channel poll crashed: kind=%s error=%s", account.kind, type(exc).__name__
                )
                return self._failed(account, "internal_error")
        self._failures.pop(account.pk, None)
        # A kind that polls on a timer (email, D6: `poll_interval_seconds`)
        # is not due again until it elapsed; a long poll is due at once.
        interval = getattr(adapter, "poll_interval_seconds", 0) or 0
        if interval:
            self._not_before[account.pk] = self._monotonic() + interval
        else:
            self._not_before.pop(account.pk, None)
        ChannelAccount.objects.filter(pk=account.pk).update(
            last_ok_at=timezone.now(), last_error="", updated_at=timezone.now()
        )
        return "ok"

    def _failed(self, account, code):
        code = code if isinstance(code, str) and code else "failed"
        failures = self._failures.get(account.pk, 0) + 1
        self._failures[account.pk] = failures
        self._not_before[account.pk] = self._monotonic() + backoff_seconds(failures)
        ChannelAccount.objects.filter(pk=account.pk).update(
            last_error=code[:40], updated_at=timezone.now()
        )
        logger.warning(
            "channel poll failed: kind=%s error=%s failures=%d", account.kind, code, failures
        )
        return code

    def run(self, *, max_iterations=None):
        iterations = 0
        try:
            while not self._stopped:
                outcomes = self.run_once()
                iterations += 1
                if max_iterations is not None and iterations >= max_iterations:
                    break
                if not any(outcome == "ok" for outcome in outcomes.values()):
                    # Nothing long-polled this round (streaming sessions run
                    # in their threads): do not spin.
                    self._sleep(self._idle_wait())
        finally:
            self.shutdown()
        return iterations

    def _idle_wait(self):
        now = self._monotonic()
        due = [t - now for t in self._not_before.values() if t > now]
        return max(1, min([IDLE_SLEEP_SECONDS, *due]))
