"""Phase 18 D5: the `core.events` registry -- contract checks, dispatch
after commit only, handler isolation, workspace scoping, the handler
budget, and the subject callbacks' wrappers. The owning apps' emit points
are tested in each app (`<app>/tests/test_event_kinds.py`)."""

import ast
import logging
import uuid
from pathlib import Path

import pytest
from django.db import connection, transaction

from core import events
from core.events import Event, EventInvalid, EventKind

KIND = "evtest.done"
WS_A = str(uuid.uuid4())
WS_B = str(uuid.uuid4())


def _subjects(workspace, actor):
    return [("s1", "Bir"), ("s2", "İki")]


def _validate(workspace, actor, subject):
    return subject == "s1"


def make_kind(name=KIND, **overrides):
    fields = {
        "name": name,
        "owner_app": name.split(".", 1)[0],
        "subjects": _subjects,
        "validate": _validate,
        "attrs": {"status": frozenset({"ok", "failed"})},
        "conditions": ("status=ok", "status=failed"),
    }
    fields.update(overrides)
    return EventKind(**fields)


@pytest.fixture
def kind():
    spec = make_kind()
    events.register_kind(spec)
    yield spec
    events.unregister_kind(KIND)
    events._SUBSCRIBERS.pop(KIND, None)


@pytest.fixture
def recorder():
    seen = []

    def handler(event):
        seen.append(event)

    handler.seen = seen
    yield handler
    events.unsubscribe(KIND, handler)


# --- module boundary -----------------------------------------------------


def test_core_events_imports_only_stdlib_and_django_transaction():
    """D1: the registry imports the standard library and
    `django.db.transaction` only -- no kernel app, no `django.conf`."""
    tree = ast.parse(Path(events.__file__).read_text())
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            names = [f"{node.module}.{alias.name}" for alias in node.names]
            imported.update(names if node.module == "django.db" else [node.module])
    third_party = {name for name in imported if name.split(".")[0] not in _STDLIB}
    assert third_party == {"django.db.transaction"}


_STDLIB = {
    "logging",
    "re",
    "time",
    "uuid",
    "collections",
    "dataclasses",
    "datetime",
    "types",
    "typing",
}


# --- registration --------------------------------------------------------


@pytest.mark.parametrize(
    "overrides",
    [
        {"name": "Bad.name"},
        {"name": "evtest.done", "owner_app": "other"},
        {"subjects": None},
        {"validate": "nope"},
        {"attrs": {"status": {"ok"}}},  # not a frozenset
        {"attrs": {"status": frozenset({"Has Space"})}},
        {"attrs": {"status": frozenset()}},
        {"conditions": ("status=unknown",)},
        {"conditions": ("other=ok",)},
        {"conditions": ("status",)},
        {"conditions": ("status=ok", "status=ok")},
    ],
)
def test_register_refuses_a_kind_outside_the_contract(overrides):
    with pytest.raises(EventInvalid):
        events.register_kind(make_kind(**overrides))
    assert events.get_kind(KIND) is None


def test_a_name_cannot_be_registered_twice(kind):
    events.register_kind(kind)  # the same object again is a no-op
    with pytest.raises(EventInvalid):
        events.register_kind(make_kind())


def test_the_five_v1_kinds_are_registered_with_callbacks():
    names = {k.name for k in events.list_kinds()}
    assert {
        "tasks.completed",
        "approvals.decided",
        "flows.run_finished",
        "harness.implementation_finished",
        "nodes.came_online",
    } <= names
    for spec in events.list_kinds():
        assert callable(spec.subjects) and callable(spec.validate)
    assert events.get_kind("approvals.decided").conditions == (
        "decision=approved",
        "decision=expired",
        "decision=rejected",
    )
    assert events.is_condition_allowed("flows.run_finished", "status=failed")
    assert events.is_condition_allowed("flows.run_finished", "")
    assert not events.is_condition_allowed("flows.run_finished", "status=boom")
    assert not events.is_condition_allowed("tasks.completed", "status=failed")


# --- emit contract -------------------------------------------------------


@pytest.mark.parametrize(
    "kwargs",
    [
        {"workspace_id": "", "subject": "s1", "attrs": {"status": "ok"}},
        {"workspace_id": "a b", "subject": "s1", "attrs": {"status": "ok"}},
        {"workspace_id": WS_A, "subject": "free text!", "attrs": {"status": "ok"}},
        {"workspace_id": WS_A, "subject": "", "attrs": {"status": "ok"}},
        {"workspace_id": WS_A, "subject": "s1", "attrs": {}},
        {"workspace_id": WS_A, "subject": "s1", "attrs": {"status": "the task text"}},
        {"workspace_id": WS_A, "subject": "s1", "attrs": {"status": "ok", "title": "x"}},
    ],
)
def test_emit_refuses_payloads_outside_the_closed_contract(kind, kwargs):
    with pytest.raises(EventInvalid):
        events.emit(KIND, **kwargs)


def test_emit_of_an_unregistered_kind_raises():
    with pytest.raises(EventInvalid):
        events.emit("evtest.unknown", workspace_id=WS_A, subject="s1")


def test_the_event_is_immutable(kind):
    event = events.build_event(KIND, workspace_id=WS_A, subject="s1", attrs={"status": "ok"})
    with pytest.raises(TypeError):
        event.attrs["status"] = "failed"
    with pytest.raises(AttributeError):
        event.subject = "s2"
    assert event.matches("") and event.matches("status=ok")
    assert not event.matches("status=failed") and not event.matches("other=ok")


# --- dispatch: after commit only ----------------------------------------


@pytest.mark.django_db
def test_dispatch_runs_once_after_commit(kind, recorder, django_capture_on_commit_callbacks):
    events.subscribe(KIND, recorder)
    events.subscribe(KIND, recorder)  # idempotent
    with django_capture_on_commit_callbacks(execute=True) as callbacks:
        with transaction.atomic():
            emitted = events.emit(KIND, workspace_id=WS_A, subject="s1", attrs={"status": "failed"})
            assert recorder.seen == []  # not before commit
    assert len(callbacks) == 1
    assert recorder.seen == [emitted]
    assert isinstance(emitted, Event) and emitted.attrs == {"status": "failed"}


@pytest.mark.django_db
def test_a_rolled_back_emit_dispatches_nothing(kind, recorder, django_capture_on_commit_callbacks):
    events.subscribe(KIND, recorder)
    with django_capture_on_commit_callbacks(execute=True) as callbacks:
        with pytest.raises(RuntimeError):
            with transaction.atomic():
                events.emit(KIND, workspace_id=WS_A, subject="s1", attrs={"status": "ok"})
                raise RuntimeError("roll back")
    assert callbacks == []
    assert recorder.seen == []


# --- isolation -----------------------------------------------------------


@pytest.mark.django_db
def test_a_handler_exception_never_reaches_the_emitter_or_other_handlers(
    kind, recorder, django_capture_on_commit_callbacks, caplog
):
    def broken(event):
        raise ValueError("secret payload text")

    events.subscribe(KIND, broken)
    events.subscribe(KIND, recorder)
    try:
        with caplog.at_level(logging.WARNING, logger="friday.events"):
            with django_capture_on_commit_callbacks(execute=True):
                with transaction.atomic():
                    events.emit(KIND, workspace_id=WS_A, subject="s1", attrs={"status": "ok"})
    finally:
        events.unsubscribe(KIND, broken)
    assert len(recorder.seen) == 1
    messages = " ".join(record.getMessage() for record in caplog.records)
    assert "events.handler_failed" in messages and "ValueError" in messages
    # Logged by class name only: never the exception's text or the subject.
    assert "secret payload text" not in messages
    assert "s1" not in messages


@pytest.mark.django_db
def test_a_failed_handler_write_is_rolled_back_alone(kind, django_capture_on_commit_callbacks):
    """Each handler runs in its own atomic block: a handler that wrote and
    then failed (here: a SQL error) leaves nothing behind and does not
    poison the next handler or the surrounding connection."""
    with connection.cursor() as cursor:
        cursor.execute("CREATE TEMP TABLE evtest_rows (who text)")

    def writes_then_fails(event):
        with connection.cursor() as cursor:
            cursor.execute("INSERT INTO evtest_rows VALUES ('broken')")
            cursor.execute("SELECT 1 / 0")

    def writes(event):
        with connection.cursor() as cursor:
            cursor.execute("INSERT INTO evtest_rows VALUES ('ok')")

    events.subscribe(KIND, writes_then_fails)
    events.subscribe(KIND, writes)
    try:
        with django_capture_on_commit_callbacks(execute=True):
            events.emit(KIND, workspace_id=WS_A, subject="s1", attrs={"status": "ok"})
    finally:
        events.unsubscribe(KIND, writes_then_fails)
        events.unsubscribe(KIND, writes)
    with connection.cursor() as cursor:
        cursor.execute("SELECT who FROM evtest_rows ORDER BY who")
        assert [row[0] for row in cursor.fetchall()] == ["ok"]


@pytest.mark.django_db
def test_dispatch_returns_the_completed_count_and_never_raises(kind, recorder):
    def broken(event):
        raise KeyError("x")

    events.subscribe(KIND, broken)
    events.subscribe(KIND, recorder)
    try:
        event = events.build_event(KIND, workspace_id=WS_A, subject="s1", attrs={"status": "ok"})
        assert events.dispatch(event) == 1
    finally:
        events.unsubscribe(KIND, broken)


# --- workspace scoping ---------------------------------------------------


@pytest.mark.django_db
def test_a_workspace_subscription_only_sees_its_workspace(kind):
    seen_a, seen_all = [], []

    def only_a(event):
        seen_a.append(event.workspace_id)

    def everything(event):
        seen_all.append(event.workspace_id)

    events.subscribe(KIND, only_a, workspace_id=WS_A)
    events.subscribe(KIND, everything)
    try:
        for workspace_id in (WS_A, WS_B):
            event = events.build_event(
                KIND, workspace_id=workspace_id, subject="s1", attrs={"status": "ok"}
            )
            events.dispatch(event)
    finally:
        events.unsubscribe(KIND, only_a)
        events.unsubscribe(KIND, everything)
    assert seen_a == [WS_A]
    assert seen_all == [WS_A, WS_B]


def test_subscribe_validates_its_arguments():
    with pytest.raises(EventInvalid):
        events.subscribe("Not A Kind", lambda e: None)
    with pytest.raises(EventInvalid):
        events.subscribe(KIND, "not callable")
    with pytest.raises(EventInvalid):
        events.subscribe(KIND, lambda e: None, workspace_id="has space")


# --- the handler budget --------------------------------------------------


@pytest.mark.django_db
def test_each_handler_runs_under_the_statement_timeout(kind):
    seen = []

    def probe(event):
        with connection.cursor() as cursor:
            cursor.execute("SHOW statement_timeout")
            seen.append(cursor.fetchone()[0])

    with connection.cursor() as cursor:
        cursor.execute("SHOW statement_timeout")
        before = cursor.fetchone()[0]
    saved = events.handler_timeout_ms()
    events.configure(handler_timeout_ms=1234)
    events.subscribe(KIND, probe)
    try:
        events.dispatch(
            events.build_event(KIND, workspace_id=WS_A, subject="s1", attrs={"status": "ok"})
        )
    finally:
        events.unsubscribe(KIND, probe)
        events.configure(handler_timeout_ms=saved)
    assert seen == ["1234ms"]
    with connection.cursor() as cursor:
        cursor.execute("SHOW statement_timeout")
        assert cursor.fetchone()[0] == before


@pytest.mark.django_db
def test_a_statement_over_budget_is_cancelled_and_isolated(kind, recorder):
    def slow(event):
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_sleep(1)")

    saved = events.handler_timeout_ms()
    events.configure(handler_timeout_ms=50)
    events.subscribe(KIND, slow)
    events.subscribe(KIND, recorder)
    try:
        completed = events.dispatch(
            events.build_event(KIND, workspace_id=WS_A, subject="s1", attrs={"status": "ok"})
        )
    finally:
        events.unsubscribe(KIND, slow)
        events.configure(handler_timeout_ms=saved)
    assert completed == 1 and len(recorder.seen) == 1


@pytest.mark.django_db
def test_a_slow_handler_is_logged(kind, recorder, monkeypatch, caplog):
    ticks = iter([0.0, 10.0])
    monkeypatch.setattr(events.time, "monotonic", lambda: next(ticks))
    events.subscribe(KIND, recorder)
    with caplog.at_level(logging.WARNING, logger="friday.events"):
        events.dispatch(
            events.build_event(KIND, workspace_id=WS_A, subject="s1", attrs={"status": "ok"})
        )
    assert any("events.handler_slow" in r.getMessage() for r in caplog.records)


def test_configure_refuses_a_non_positive_budget():
    with pytest.raises(ValueError):
        events.configure(handler_timeout_ms=0)


def test_the_budget_comes_from_settings(settings):
    assert events.handler_timeout_ms() == settings.EVENTS_HANDLER_TIMEOUT_MS


# --- subject callbacks ---------------------------------------------------


def test_list_subjects_drops_entries_outside_the_contract():
    def messy(workspace, actor):
        return [
            ("ok-1", "Görev"),
            ("ok-1", "Duplicate"),
            ("bad id", "Space in id"),
            ("ok-2", "<b>markup</b>"),
            ("ok-3", "see https://example.com"),
            ("ok-4", ""),
            ("ok-5", "x" * 121),
            "not a tuple",
            ("ok-6", "Fine"),
        ]

    events.register_kind(make_kind(subjects=messy))
    try:
        assert events.list_subjects(KIND, None, None) == [("ok-1", "Görev"), ("ok-6", "Fine")]
    finally:
        events.unregister_kind(KIND)


def test_list_subjects_is_bounded():
    events.register_kind(
        make_kind(subjects=lambda w, a: [(f"id-{i}", f"L {i}") for i in range(200)])
    )
    try:
        assert len(events.list_subjects(KIND, None, None)) == events.MAX_SUBJECTS
    finally:
        events.unregister_kind(KIND)


def test_a_broken_subjects_callback_lists_nothing():
    def boom(workspace, actor):
        raise RuntimeError("db down")

    events.register_kind(make_kind(subjects=boom))
    try:
        assert events.list_subjects(KIND, None, None) == []
        assert events.list_subjects("evtest.unknown", None, None) == []
    finally:
        events.unregister_kind(KIND)


def test_validate_subject_fails_closed(kind):
    assert events.validate_subject(KIND, None, None, "s1") is True
    assert events.validate_subject(KIND, None, None, "s2") is False
    assert events.validate_subject(KIND, None, None, "bad id") is False
    assert events.validate_subject(KIND, None, None, None) is False
    assert events.validate_subject("evtest.unknown", None, None, "s1") is False


def test_validate_subject_requires_a_literal_true():
    def truthy(workspace, actor, subject):
        return "yes"

    def boom(workspace, actor, subject):
        raise RuntimeError("x")

    events.register_kind(make_kind(validate=truthy))
    try:
        assert events.validate_subject(KIND, None, None, "s1") is False
    finally:
        events.unregister_kind(KIND)
    events.register_kind(make_kind(validate=boom))
    try:
        assert events.validate_subject(KIND, None, None, "s1") is False
    finally:
        events.unregister_kind(KIND)


# --- emit context (Phase 20 D3, ADR-024 decision 3) ------------------------


@pytest.fixture
def provider():
    state = {"value": None}

    def provide():
        return {} if state["value"] is None else {"evtest_depth": state["value"]}

    provide.state = state
    events.register_emit_context(provide)
    events.register_emit_context(provide)  # idempotent
    yield provide
    events.unregister_emit_context(provide)


@pytest.mark.django_db
def test_the_emit_context_is_captured_at_emit_not_at_dispatch(
    kind, recorder, provider, django_capture_on_commit_callbacks
):
    events.subscribe(KIND, recorder)
    with django_capture_on_commit_callbacks(execute=True):
        with transaction.atomic():
            provider.state["value"] = "2"
            emitted = events.emit(KIND, workspace_id=WS_A, subject="s1", attrs={"status": "ok"})
            provider.state["value"] = None  # changed before the commit
    assert recorder.seen == [emitted]
    assert dict(emitted.context) == {"evtest_depth": "2"}
    with pytest.raises(TypeError):
        emitted.context["evtest_depth"] = "0"
    plain = events.emit(KIND, workspace_id=WS_A, subject="s1", attrs={"status": "ok"})
    assert dict(plain.context) == {}


@pytest.mark.parametrize(
    "value",
    [
        ["not", "a", "mapping"],
        {"Bad-Key": "1"},
        {"evtest_depth": "has space"},
        {"evtest_depth": 2},
        {"evtest_depth": "x" * 33},
    ],
)
def test_a_provider_outside_the_contract_raises_at_the_emit_site(kind, value):
    def bad():
        return value

    events.register_emit_context(bad)
    try:
        with pytest.raises(EventInvalid):
            events.emit(KIND, workspace_id=WS_A, subject="s1", attrs={"status": "ok"})
    finally:
        events.unregister_emit_context(bad)


def test_two_providers_cannot_claim_one_key(kind, provider):
    def twin():
        return {"evtest_depth": "1"}

    provider.state["value"] = "1"
    events.register_emit_context(twin)
    try:
        with pytest.raises(EventInvalid):
            events.capture_context()
    finally:
        events.unregister_emit_context(twin)
    with pytest.raises(EventInvalid):
        events.register_emit_context("not callable")
