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

Accounts are polled one after the other: Telegram's 25-second long poll is
the only pollable kind so far. `Runner.run_once()` is one iteration (the
tests' seam); `Runner.run()` loops until `stop()`.
"""

import hashlib
import logging
import time
from contextlib import contextmanager

from django.conf import settings
from django.db import DatabaseError, close_old_connections, connection
from django.utils import timezone

from channels.adapters import get_adapter
from channels.adapters.telegram import TelegramError
from channels.models import ChannelAccount
from core.channels import CHANNEL_TELEGRAM

logger = logging.getLogger(__name__)

BACKOFF_BASE_SECONDS = 2
BACKOFF_CAP_SECONDS = 300
# Nothing to poll (no enabled account, every one backing off or locked):
# wait this long before looking again.
IDLE_SLEEP_SECONDS = 15
_LOCK_NAMESPACE = b"friday.channels.poll:"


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


def backoff_seconds(failures):
    if failures <= 0:
        return 0
    return min(BACKOFF_CAP_SECONDS, BACKOFF_BASE_SECONDS * 2 ** (failures - 1))


class Runner:
    def __init__(self, *, sleep=time.sleep, monotonic=time.monotonic):
        self._sleep = sleep
        self._monotonic = monotonic
        self._failures = {}  # account id -> consecutive failures
        self._not_before = {}  # account id -> monotonic time
        self._stopped = False

    def stop(self):
        self._stopped = True

    def _accounts(self):
        return list(
            ChannelAccount.objects.filter(enabled=True)
            .select_related("workspace")
            .order_by("kind", "created_at")
        )

    def run_once(self):
        """Poll every due, enabled, pollable account once. Returns
        `{account id: outcome}` with outcome `ok`, `locked`, `backoff` or
        the closed error code."""
        if not connection.in_atomic_block:
            # A long-running loop drops a broken or expired connection.
            close_old_connections()
        outcomes = {}
        now = self._monotonic()
        for account in self._accounts():
            adapter = pollable(account.kind)
            if adapter is None:
                continue
            if self._not_before.get(account.pk, 0) > now:
                outcomes[account.pk] = "backoff"
                continue
            outcomes[account.pk] = self._poll(adapter, account)
        return outcomes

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
            except TelegramError as exc:
                return self._failed(account, exc.code)
            except Exception as exc:  # noqa: BLE001 -- the loop must survive
                # The class name only: an exception's text could carry a URL
                # (and with it a token) or message text.
                logger.error(
                    "channel poll crashed: kind=%s error=%s", account.kind, type(exc).__name__
                )
                return self._failed(account, "internal_error")
        self._failures.pop(account.pk, None)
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
        while not self._stopped:
            outcomes = self.run_once()
            iterations += 1
            if max_iterations is not None and iterations >= max_iterations:
                break
            if not any(outcome == "ok" for outcome in outcomes.values()):
                # Nothing long-polled this round: do not spin.
                self._sleep(self._idle_wait())
        return iterations

    def _idle_wait(self):
        now = self._monotonic()
        due = [t - now for t in self._not_before.values() if t > now]
        return max(1, min([IDLE_SLEEP_SECONDS, *due]))
