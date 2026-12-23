"""Phase 19 branch 1b (ADR-023 D4): the reservation alias's PRODUCTION
isolation, on real Postgres, with two connections.

These are the only tests that switch `AI_RESERVATION_DB_ALIAS` back from
the test-settings `default` to the real `ai_reservations` alias (a MIRROR of
`default`: the same test database, its own connection), with
`transaction=True` so each connection commits for real. Covered here and
nowhere else: an attempt row commits independently of the caller's open
atomic block (the fallback is judged on committed spend; the caller's
rollback leaves no row `in_flight`), concurrent calls never end a window
over its limit, no advisory lock is held across the provider call, a
caller's `FOR UPDATE` turns the reserve step into a `budget_unavailable`
skip instead of a hang (with `total_monthly` active: for every purpose),
the alias down fails closed, the alias is recycled by
`close_old_connections`, and a disconnected stream closes its row.

Threads close their own connections (`connections.close_all()` in the
thread): another thread's connection is out of reach of the session
finalizer's `close_all()` (backend/conftest.py `django_db_setup`)."""

import threading
import time
from decimal import Decimal
from unittest import mock

import pytest
from django.conf import settings as django_settings
from django.db import close_old_connections, connections, transaction

from accounts.services import register_user
from ai_core import budgets, reservations
from ai_core.adapters.base import AdapterError, AdapterResult
from ai_core.exceptions import BudgetExceeded, GatewayError
from ai_core.gateway import InferenceGateway
from ai_core.models import AIBudget, ModelProvider, ModelUsage

pytestmark = pytest.mark.django_db(transaction=True, databases=["default", "ai_reservations"])

ALIAS = "ai_reservations"
KEY_ENV = "FRIDAY_TEST_RESERVATION_KEY"
PURPOSE = "test.reserved"
MESSAGES = [{"role": "user", "content": "x" * 40}]  # 10 estimated input tokens


@pytest.fixture(autouse=True)
def real_alias(settings, monkeypatch, transactional_db):
    # A transactional test flushes the tables, so whether the migrated
    # `total_monthly` row exists depends on the test order: each test here
    # starts without it, and the ones about it create it (`total`).
    AIBudget.objects.filter(name=budgets.TOTAL_BUDGET_NAME).delete()
    settings.AI_RESERVATION_DB_ALIAS = ALIAS
    settings.AI_FAKE_PROVIDER = True
    settings.AI_RETRY_BACKOFF_SECONDS = 0
    settings.AI_PURPOSE_TIERS = {}
    monkeypatch.setenv(KEY_ENV, "placeholder-key")


@pytest.fixture
def user():
    return register_user(email="reserve@test.dev", password="Str0ngDevPass!42", name="R")


@pytest.fixture
def workspace(user):
    return user.owned_workspaces.first()


def priced(name, *, priority=1):
    # estimate per attempt: 10*1/1e6 + 1000*2/1e6 = 0.00201
    return ModelProvider.objects.create(
        name=name,
        priority=priority,
        provider_type=ModelProvider.ProviderType.OPENAI_COMPATIBLE,
        model_id=f"{name}-m",
        api_key_env_var=KEY_ENV,
        base_url="https://cloud.example.test/v1",
        locality="cloud",
        input_price_per_mtok=Decimal("1"),
        output_price_per_mtok=Decimal("2"),
        max_output_tokens=1000,
    )


def cap(limit):
    return AIBudget.objects.create(
        name="reservecap", purposes=[PURPOSE], monthly_limit_usd=Decimal(limit)
    )


def total(limit="10"):
    return AIBudget.objects.create(
        name=budgets.TOTAL_BUDGET_NAME,
        purposes=[budgets.ALL_PURPOSES],
        monthly_limit_usd=Decimal(limit),
    )


def ok(text="ok"):
    return AdapterResult(text=text, input_tokens=10, output_tokens=5, finish_reason="stop")


def adapters(mapping):
    return mock.patch("ai_core.gateway.get_adapter", side_effect=lambda p, **kw: mapping[p.name])


def test_the_override_is_switched_off_here():
    assert django_settings.AI_RESERVATION_DB_ALIAS == ALIAS
    assert reservations.alias() == ALIAS
    with connections["default"].cursor() as a, connections[ALIAS].cursor() as b:
        a.execute("SELECT pg_backend_pid(), current_database()")
        b.execute("SELECT pg_backend_pid(), current_database()")
        (pid_a, db_a), (pid_b, db_b) = a.fetchone(), b.fetchone()
    assert pid_a != pid_b  # two connections ...
    assert db_a == db_b  # ... to the one test database (MIRROR)


def test_open_caller_atomic_failed_primary_fitting_fallback_then_rollback(user, workspace):
    """The caller holds an open atomic block on `default`; the metered
    primary fails, its attempt row is COMMITTED on the alias (visible to the
    alias while the caller's block is open), the fallback is checked against
    that committed spend and serves. The caller then rolls back: the attempt
    rows survive and none is left `in_flight`."""
    priced("first", priority=1)
    priced("second", priority=2)
    limit = cap("0.005")
    first, second = mock.Mock(), mock.Mock()
    seen = {}

    def first_call(*args, **kwargs):
        # During the call the reservation is already committed spend.
        seen["during"] = budgets.spent(limit, "monthly", using=ALIAS)
        raise AdapterError("provider_error", retryable=False)

    first.complete.side_effect = first_call
    second.complete.return_value = ok("second")

    class Rollback(Exception):
        pass

    with adapters({"first": first, "second": second}), pytest.raises(Rollback):
        with transaction.atomic():
            result = InferenceGateway().complete(PURPOSE, MESSAGES, actor=user, workspace=workspace)
            assert result.text == "second"
            committed = list(
                ModelUsage.objects.using(ALIAS)
                .filter(call_id=result.usage.call_id)
                .order_by("attempt")
                .values_list("provider__name", "error_type", "is_final")
            )
            assert committed == [("first", "provider_error", False), ("second", "", True)]
            raise Rollback

    assert seen["during"] == Decimal("0.002010")
    rows = ModelUsage.objects.order_by("attempt")
    assert [(r.provider.name, r.error_type) for r in rows] == [
        ("first", "provider_error"),
        ("second", ""),
    ]
    assert not ModelUsage.objects.filter(error_type="in_flight").exists()


def test_concurrent_metered_calls_never_end_a_window_over_its_limit(user, workspace):
    priced("solo")
    limit = cap("0.003")  # one 0.00201 reservation fits, two do not
    outcomes = []
    barrier = threading.Barrier(2)

    def slow_complete(*args, **kwargs):
        time.sleep(0.5)
        return ok()

    adapter = mock.Mock()
    adapter.complete.side_effect = slow_complete

    def worker():
        try:
            barrier.wait()
            InferenceGateway().complete(PURPOSE, MESSAGES, actor=user, workspace=workspace)
            outcomes.append("served")
        except BudgetExceeded:
            outcomes.append("refused")
        except Exception as exc:  # noqa: BLE001 -- recorded for the assertion
            outcomes.append(f"error:{exc!r}")
        finally:
            connections.close_all()

    with adapters({"solo": adapter}):
        threads = [threading.Thread(target=worker) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
    assert sorted(outcomes) == ["refused", "served"]
    assert adapter.complete.call_count == 1
    assert budgets.spent(limit, "monthly") <= limit.monthly_limit_usd


def test_no_advisory_lock_is_held_during_the_provider_call(user, workspace):
    priced("solo")
    cap("1")
    held = {}

    def call(*args, **kwargs):
        with connections["default"].cursor() as cursor:
            cursor.execute(
                "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND database = "
                "(SELECT oid FROM pg_database WHERE datname = current_database())"
            )
            held["advisory"] = cursor.fetchone()[0]
            cursor.execute(
                "SELECT count(*) FROM pg_stat_activity "
                "WHERE datname = current_database() AND state LIKE 'idle in transaction%%'"
            )
            held["idle_in_transaction"] = cursor.fetchone()[0]
        return ok()

    adapter = mock.Mock()
    adapter.complete.side_effect = call
    with adapters({"solo": adapter}):
        InferenceGateway().complete(PURPOSE, MESSAGES, actor=user, workspace=workspace)
    assert held == {"advisory": 0, "idle_in_transaction": 0}


def test_a_caller_holding_for_update_times_the_reserve_step_out(user, workspace):
    """The reserve insert must key-share the workspace row; a caller holding
    `FOR UPDATE` on it makes the alias wait -- `lock_timeout` 2 s turns that
    into a `budget_unavailable` skip, never a hang. No provider call."""
    priced("solo")
    cap("1")  # budgeted: an unbudgeted purpose falls back to `default`
    adapter = mock.Mock()
    started = time.monotonic()
    with adapters({"solo": adapter}), transaction.atomic():
        type(workspace).objects.select_for_update().get(pk=workspace.pk)
        with pytest.raises(GatewayError) as caught:
            InferenceGateway().complete(PURPOSE, MESSAGES, actor=user, workspace=workspace)
    elapsed = time.monotonic() - started
    assert caught.value.error_type == "reservation_unavailable"
    assert 1.5 < elapsed < 10
    adapter.complete.assert_not_called()
    row = ModelUsage.objects.get()
    assert row.error_type == "reservation_unavailable"
    assert row.context_report["attempts"] == [{"provider": "solo", "skipped": "budget_unavailable"}]


def test_the_alias_down_fails_closed_with_no_provider_call(user, workspace):
    priced("solo")
    cap("1")  # budgeted: an unbudgeted purpose falls back to `default`
    adapter = mock.Mock()
    alias = connections[ALIAS]
    alias.close()
    saved = dict(alias.settings_dict)
    alias.settings_dict["PORT"] = "1"  # nothing listens there
    alias.settings_dict["HOST"] = "127.0.0.1"
    try:
        with adapters({"solo": adapter}), pytest.raises(GatewayError) as caught:
            InferenceGateway().complete(PURPOSE, MESSAGES, actor=user, workspace=workspace)
    finally:
        alias.close()
        alias.settings_dict.clear()
        alias.settings_dict.update(saved)
    assert caught.value.error_type == "reservation_unavailable"
    adapter.complete.assert_not_called()
    row = ModelUsage.objects.get()
    assert (row.error_type, row.is_final) == ("reservation_unavailable", True)
    assert row.context_report["attempts"] == [{"provider": "solo", "skipped": "reservation"}]


def test_unbudgeted_purpose_with_the_alias_down_is_reserved_on_default(user, workspace):
    """No budget covers the purpose: there is no cap to protect, so an
    unavailable alias does not skip the attempt -- its row is written on
    `default` (marked `reservation_db`) and closed there."""
    priced("solo")
    adapter = mock.Mock()
    adapter.complete.return_value = ok("served")
    alias = connections[ALIAS]
    alias.close()
    saved = dict(alias.settings_dict)
    alias.settings_dict["PORT"] = "1"
    alias.settings_dict["HOST"] = "127.0.0.1"
    try:
        with adapters({"solo": adapter}):
            result = InferenceGateway().complete(PURPOSE, MESSAGES, actor=user, workspace=workspace)
    finally:
        alias.close()
        alias.settings_dict.clear()
        alias.settings_dict.update(saved)
    assert result.text == "served"
    row = ModelUsage.objects.get()
    assert (row.error_type, row.is_final, row.success) == ("", True, True)
    assert row.context_report["reservation_db"] == "default"
    assert row.context_report["reserved_estimate_usd"] == "0.002010"


def test_unbudgeted_attempt_on_an_uncommitted_workspace_is_not_skipped():
    """The caller's open atomic block created the workspace (and user) the
    attempt row points at: the alias's connection cannot see them, so its
    insert fails -- for an unbudgeted purpose the attempt is reserved on
    `default` instead of being skipped, and it shares the caller's fate."""
    priced("solo")
    adapter = mock.Mock()
    adapter.complete.return_value = ok("served")

    class Rollback(Exception):
        pass

    with adapters({"solo": adapter}), pytest.raises(Rollback):
        with transaction.atomic():
            fresh = register_user(email="fresh@test.dev", password="Str0ngDevPass!42", name="F")
            space = fresh.owned_workspaces.first()
            result = InferenceGateway().complete(PURPOSE, MESSAGES, actor=fresh, workspace=space)
            assert result.text == "served"
            assert result.usage.context_report["reservation_db"] == "default"
            assert ModelUsage.objects.get().workspace_id == space.pk
            raise Rollback
    adapter.complete.assert_called_once()
    assert not ModelUsage.objects.using(ALIAS).filter(error_type="in_flight").exists()


# --- Phase 23 D3: `total_monthly` covers every purpose, so the unbudgeted
# fallback to `default` no longer applies ---


@pytest.mark.parametrize("stream", [False, True])
def test_with_the_total_a_call_on_an_uncommitted_workspace_fails_closed(stream):
    priced("solo")
    total()
    adapter = mock.Mock()

    class Rollback(Exception):
        pass

    with adapters({"solo": adapter}), pytest.raises(Rollback):
        with transaction.atomic():
            fresh = register_user(email="fresh@test.dev", password="Str0ngDevPass!42", name="F")
            with pytest.raises(GatewayError) as caught:
                result = InferenceGateway().complete(
                    PURPOSE,
                    MESSAGES,
                    actor=fresh,
                    workspace=fresh.owned_workspaces.first(),
                    stream=stream,
                )
                list(result)
            raise Rollback
    assert caught.value.error_type == "reservation_unavailable"
    assert adapter.method_calls == []


def test_with_the_total_a_caller_holding_for_update_fails_closed(user, workspace):
    priced("solo")
    total()
    adapter = mock.Mock()
    started = time.monotonic()
    with adapters({"solo": adapter}), transaction.atomic():
        type(workspace).objects.select_for_update().get(pk=workspace.pk)
        with pytest.raises(GatewayError) as caught:
            InferenceGateway().complete(PURPOSE, MESSAGES, actor=user, workspace=workspace)
    assert time.monotonic() - started < 10
    assert caught.value.error_type == "reservation_unavailable"
    assert adapter.method_calls == []


def test_with_the_total_a_committed_workspace_in_an_open_atomic_is_served(user, workspace):
    """The digest's shape (`proactive.runs.compose_digest`): an open atomic
    block that neither created nor locked what the row points at."""
    priced("solo")
    total()
    adapter = mock.Mock()
    adapter.complete.return_value = ok()
    with adapters({"solo": adapter}), transaction.atomic():
        result = InferenceGateway().complete(PURPOSE, MESSAGES, actor=user, workspace=workspace)
    assert result.text == "ok"
    assert "reservation_db" not in result.usage.context_report


def test_concurrent_calls_of_different_purposes_never_pass_the_total(user, workspace):
    priced("solo")
    limit = total("0.003")  # one 0.00201 reservation fits, two do not
    outcomes = []
    barrier = threading.Barrier(2)

    def slow(*args, **kwargs):
        time.sleep(0.5)
        return ok()

    def slow_stream(*args, **kwargs):
        time.sleep(0.5)
        yield "ok"
        return ok()

    adapter = mock.Mock()
    adapter.complete.side_effect = slow
    adapter.stream.side_effect = slow_stream

    def worker(purpose, stream):
        try:
            barrier.wait()
            result = InferenceGateway().complete(
                purpose, MESSAGES, actor=user, workspace=workspace, stream=stream
            )
            if stream:
                list(result)
            outcomes.append("served")
        except BudgetExceeded:
            outcomes.append("refused")
        except Exception as exc:  # noqa: BLE001 -- recorded for the assertion
            outcomes.append(f"error:{exc!r}")
        finally:
            connections.close_all()

    with adapters({"solo": adapter}):
        threads = [
            threading.Thread(target=worker, args=args)
            for args in (("chat", True), ("harness.briefing", False))
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
    assert sorted(outcomes) == ["refused", "served"]
    assert len(adapter.method_calls) == 1
    assert budgets.spent(limit, "monthly") <= limit.monthly_limit_usd


def test_the_alias_is_closed_at_request_end():
    alias = connections[ALIAS]
    with alias.cursor() as cursor:
        cursor.execute("SELECT 1")
    assert alias.connection is not None
    alias.close_at = time.monotonic() - 1  # CONN_MAX_AGE elapsed
    close_old_connections()  # what request_finished / Celery's task hooks call
    assert alias.connection is None


def test_a_disconnected_stream_closes_its_reserved_row(user, workspace):
    priced("solo")

    def stream(*args, **kwargs):
        yield "a"
        yield "b"
        return ok("ab")

    adapter = mock.Mock()
    adapter.stream.side_effect = stream
    with adapters({"solo": adapter}):
        gen = InferenceGateway().complete(
            PURPOSE, MESSAGES, actor=user, workspace=workspace, stream=True
        )
        assert next(gen) == "a"
        assert ModelUsage.objects.using(ALIAS).get().error_type == "in_flight"
        gen.close()
    row = ModelUsage.objects.using(ALIAS).get()
    assert (row.error_type, row.is_final) == ("client_disconnect", True)
