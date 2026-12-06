"""The internal event registry (Phase 18 D5, ADR-022 decision 4).

A small, in-process registry like `core.probes`: the app that owns a
change registers an `EventKind` at startup and calls `emit` from inside the
service transaction that made the change; consumers (the standing intents,
branch 5) call `subscribe` and are dispatched **after commit**
(`transaction.on_commit`) -- a rolled-back change fires nothing. No
consumer imports the owning app: the kind also carries the owning app's
`subjects` / `validate` callbacks, so a form can list "which task / which
flow" and a service can check a subject id without importing `tasks` or
`flows`.

This module imports the standard library and `django.db.transaction` only
-- never a kernel app, never `django.conf` (the "core must stay independent
of kernel apps" contract; `core/tests/test_events.py` pins the imports).
The handler time budget is pushed in by `CoreConfig.ready` through
`configure`.

What an event may say is closed:

- `name` is `<owner_app>.<snake_case>` (the owning app's label first).
- `subject` is an opaque id (a row's UUID), never text.
- `attrs` is the kind's closed dict of tokens (`{"status": "failed"}`):
  every declared key present, every value from its closed set -- never
  free text, never content.
- `conditions` are the kind's closed `attr=value` strings a consumer may
  match on ("" always means "any").

Dispatch guarantees:

- **After commit only**, once per emit; nothing on rollback.
- **Isolation**: every handler runs in its own `transaction.atomic()`
  (a savepoint when the caller still holds a transaction), so a handler's
  failed write never poisons the emitter or the next handler; an exception
  is logged by **class name only** (never its message, never the event's
  values beyond kind and handler) and swallowed -- never raised into the
  emitter.
- **Bounded**: on PostgreSQL each handler's atomic block runs under
  `statement_timeout = EVENTS_HANDLER_TIMEOUT_MS` (restored afterwards), and
  a handler that overruns the budget in wall-clock time is logged
  `events.handler_slow`. By contract a handler does bookkeeping writes
  only, through one indexed `queryset.update()`.
- **Workspace scoping**: the event carries its `workspace_id`; a
  subscription may name one workspace (only that workspace's events reach
  it), and a global subscriber must filter by `event.workspace_id` (the
  intents handler matches `workspace_id=event.workspace_id` in its one
  query).
"""

import logging
import re
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from types import MappingProxyType
from typing import Any

from django.db import transaction

logger = logging.getLogger("friday.events")

MAX_SUBJECTS = 50
MAX_LABEL_CHARS = 120
DEFAULT_HANDLER_TIMEOUT_MS = 2000

_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}\.[a-z][a-z0-9_]{0,47}$")
_APP_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
_TOKEN_RE = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
SUBJECT_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")
_WORKSPACE_RE = re.compile(r"^[A-Za-z0-9-]{1,64}$")
# A subject label is short, plain, Friday-template or owner text (the
# owning app builds it through `core.probes.safe_label`); the belt here is
# the same shape `core.probes` refuses: markup, links, control characters.
_LABEL_REFUSED = re.compile(
    r"[<>\x00-\x1f\x7f​-‏‪-‮⁠-⁤﻿]"
    r"|://|\bwww\.|\[[^\]]*\]\(",
    re.IGNORECASE,
)


class EventInvalid(ValueError):
    """An emit or a registration outside the contract -- a programming
    error in the owning app (raised synchronously, at the emit site)."""


@dataclass(frozen=True)
class Event:
    """What a handler receives. `attrs` is read-only; `id` is a fresh
    opaque id per emit (handlers may use it for idempotency)."""

    kind: str
    workspace_id: str
    subject: str
    attrs: Mapping[str, str]
    occurred_at: datetime
    id: str

    def matches(self, condition: str) -> bool:
        """`""` matches every event; `attr=value` matches when the event's
        attr has that value. An unknown attr never matches."""
        if not condition:
            return True
        attr, _, value = condition.partition("=")
        return self.attrs.get(attr) == value


@dataclass(frozen=True)
class EventKind:
    name: str  # "tasks.completed"
    owner_app: str  # "tasks"
    # (workspace, actor) -> [(subject id, label)]: at most MAX_SUBJECTS
    # current candidates the actor may see (`for_actor()`), labels from
    # owner-authored fields or Friday templates only. Typed `Any` so core
    # imports no model.
    subjects: Callable[[Any, Any], list]
    # (workspace, actor, subject) -> bool: the id exists, is in this
    # workspace and the actor may see it (`for_actor()`).
    validate: Callable[[Any, Any, str], bool]
    # The closed attrs: {attr: frozenset(values)}. Every emit carries every
    # key with a value from its set.
    attrs: Mapping[str, frozenset] = field(default_factory=dict)
    # The closed `attr=value` conditions a consumer may match on.
    conditions: tuple = ()


_KINDS: dict[str, EventKind] = {}
# kind name -> [(handler, workspace_id or None)], in subscription order.
_SUBSCRIBERS: dict[str, list[tuple[Callable[[Event], Any], str | None]]] = {}
_CONFIG = {"handler_timeout_ms": DEFAULT_HANDLER_TIMEOUT_MS}


def configure(*, handler_timeout_ms: int) -> None:
    """Set the per-handler time budget (`CoreConfig.ready` passes
    `EVENTS_HANDLER_TIMEOUT_MS`)."""
    value = int(handler_timeout_ms)
    if value < 1:
        raise ValueError("handler_timeout_ms must be positive.")
    _CONFIG["handler_timeout_ms"] = value


def handler_timeout_ms() -> int:
    return int(_CONFIG["handler_timeout_ms"])


# --- registration --------------------------------------------------------


def validate_kind(kind: EventKind) -> None:
    """Boot-time checks (a programming error raises `EventInvalid`)."""
    if not isinstance(kind.name, str) or not _NAME_RE.match(kind.name):
        raise EventInvalid(f"Event kind {kind.name!r} is not <app>.<snake_case>.")
    if not isinstance(kind.owner_app, str) or not _APP_RE.match(kind.owner_app):
        raise EventInvalid(f"{kind.name!r}: invalid owner app {kind.owner_app!r}.")
    if kind.name.split(".", 1)[0] != kind.owner_app:
        raise EventInvalid(f"{kind.name!r}: the name must start with its owner app.")
    if not callable(kind.subjects) or not callable(kind.validate):
        raise EventInvalid(f"{kind.name!r}: subjects and validate must be callable.")
    for attr, values in kind.attrs.items():
        if not isinstance(attr, str) or not _TOKEN_RE.match(attr):
            raise EventInvalid(f"{kind.name!r}: attr {attr!r} is not a token.")
        if not isinstance(values, frozenset) or not values:
            raise EventInvalid(f"{kind.name!r}: attr {attr!r} needs a closed frozenset.")
        for value in values:
            if not isinstance(value, str) or not _TOKEN_RE.match(value):
                raise EventInvalid(f"{kind.name!r}: value {value!r} is not a token.")
    seen = set()
    for condition in kind.conditions:
        if not isinstance(condition, str) or condition in seen:
            raise EventInvalid(f"{kind.name!r}: duplicate or invalid condition.")
        seen.add(condition)
        attr, sep, value = condition.partition("=")
        if not sep or value not in kind.attrs.get(attr, frozenset()):
            raise EventInvalid(f"{kind.name!r}: condition {condition!r} is outside its attrs.")


def register_kind(kind: EventKind) -> None:
    validate_kind(kind)
    if kind.name in _KINDS and _KINDS[kind.name] is not kind:
        raise EventInvalid(f"Event kind {kind.name!r} is already registered.")
    _KINDS[kind.name] = kind


def unregister_kind(name: str) -> None:
    """Test-only."""
    _KINDS.pop(name, None)


def get_kind(name: str) -> EventKind | None:
    return _KINDS.get(name)


def list_kinds() -> list[EventKind]:
    return sorted(_KINDS.values(), key=lambda k: k.name)


def is_condition_allowed(name: str, condition: str) -> bool:
    kind = _KINDS.get(name)
    return kind is not None and (condition == "" or condition in kind.conditions)


# --- subscribers ---------------------------------------------------------


def subscribe(name: str, handler: Callable[[Event], Any], *, workspace_id: Any = None) -> None:
    """Register `handler` for a kind (registered now or later: app order is
    not significant). With `workspace_id`, only that workspace's events
    reach it. Subscribing the same handler twice is a no-op."""
    if not isinstance(name, str) or not _NAME_RE.match(name):
        raise EventInvalid(f"Event kind {name!r} is not <app>.<snake_case>.")
    if not callable(handler):
        raise EventInvalid(f"{name!r}: handler is not callable.")
    scope = None if workspace_id is None else _workspace_key(workspace_id)
    entries = _SUBSCRIBERS.setdefault(name, [])
    if (handler, scope) not in entries:
        entries.append((handler, scope))


def unsubscribe(name: str, handler: Callable[[Event], Any]) -> None:
    """Test-only: drop every subscription of `handler` to `name`."""
    entries = _SUBSCRIBERS.get(name, [])
    _SUBSCRIBERS[name] = [entry for entry in entries if entry[0] is not handler]


def subscribers(name: str) -> list[Callable[[Event], Any]]:
    return [handler for handler, _ in _SUBSCRIBERS.get(name, [])]


# --- subjects ------------------------------------------------------------


def _label_ok(label: Any) -> bool:
    return (
        isinstance(label, str)
        and bool(label.strip())
        and len(label) <= MAX_LABEL_CHARS
        and not _LABEL_REFUSED.search(label)
    )


def list_subjects(name: str, workspace: Any, actor: Any) -> list[tuple[str, str]]:
    """The kind's current candidate subjects for this actor in this
    workspace, from the owning app's callback: at most MAX_SUBJECTS, each
    `(opaque id, label)`. An entry outside the contract is dropped; a
    callback that raises yields an empty list (logged by class name)."""
    kind = _KINDS.get(name)
    if kind is None:
        return []
    try:
        raw = list(kind.subjects(workspace, actor) or ())
    except Exception as exc:  # noqa: BLE001 -- a broken provider lists nothing
        logger.warning("events.subjects_failed kind=%s error=%s", name, type(exc).__name__)
        return []
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for entry in raw:
        if not (isinstance(entry, tuple) and len(entry) == 2):
            continue
        subject, label = entry
        if not isinstance(subject, str) or not SUBJECT_RE.match(subject) or subject in seen:
            continue
        if not _label_ok(label):
            continue
        seen.add(subject)
        out.append((subject, label))
        if len(out) >= MAX_SUBJECTS:
            break
    return out


def validate_subject(name: str, workspace: Any, actor: Any, subject: Any) -> bool:
    """Whether `subject` is a real id of this kind in this workspace that
    the actor may see (the owning app's callback). Fails closed."""
    kind = _KINDS.get(name)
    if kind is None or not isinstance(subject, str) or not SUBJECT_RE.match(subject):
        return False
    try:
        return kind.validate(workspace, actor, subject) is True
    except Exception as exc:  # noqa: BLE001 -- fail closed
        logger.warning("events.validate_failed kind=%s error=%s", name, type(exc).__name__)
        return False


# --- emit / dispatch -----------------------------------------------------


def _workspace_key(workspace_id: Any) -> str:
    key = str(workspace_id or "")
    if not _WORKSPACE_RE.match(key):
        raise EventInvalid("workspace_id must be an opaque id.")
    return key


def build_event(name: str, *, workspace_id: Any, subject: Any, attrs: Mapping | None) -> Event:
    """The checked, immutable event (raises `EventInvalid`)."""
    kind = _KINDS.get(name)
    if kind is None:
        raise EventInvalid(f"Event kind {name!r} is not registered.")
    workspace_key = _workspace_key(workspace_id)
    subject_key = str(subject or "")
    if not SUBJECT_RE.match(subject_key):
        raise EventInvalid(f"{name!r}: the subject must be an opaque id.")
    given = dict(attrs or {})
    if set(given) != set(kind.attrs):
        raise EventInvalid(f"{name!r}: attrs must be exactly {sorted(kind.attrs)}.")
    for attr, value in given.items():
        if not isinstance(value, str) or value not in kind.attrs[attr]:
            raise EventInvalid(f"{name!r}: attr {attr!r} is outside its closed set.")
    return Event(
        kind=name,
        workspace_id=workspace_key,
        subject=subject_key,
        attrs=MappingProxyType(given),
        occurred_at=datetime.now(UTC),
        id=uuid.uuid4().hex,
    )


def emit(name: str, *, workspace_id: Any, subject: Any, attrs: Mapping | None = None) -> Event:
    """Called by the owning service **inside** the transaction that made the
    change. The event is checked now (a contract breach raises at the emit
    site) and dispatched once that transaction commits; on rollback nothing
    is dispatched. Outside any transaction (autocommit) the change is
    already committed, so dispatch happens at once."""
    event = build_event(name, workspace_id=workspace_id, subject=subject, attrs=attrs)
    transaction.on_commit(lambda: dispatch(event))
    return event


def _set_statement_timeout(timeout_ms: int) -> str | None:
    """PostgreSQL only: bound every statement of this handler; returns the
    previous value to restore (None elsewhere)."""
    connection = transaction.get_connection()
    if connection.vendor != "postgresql":
        return None
    with connection.cursor() as cursor:
        cursor.execute("SHOW statement_timeout")
        previous = cursor.fetchone()[0]
        cursor.execute("SELECT set_config('statement_timeout', %s, true)", [f"{int(timeout_ms)}ms"])
    return previous


def _restore_statement_timeout(previous: str | None) -> None:
    if previous is None:
        return
    with transaction.get_connection().cursor() as cursor:
        cursor.execute("SELECT set_config('statement_timeout', %s, true)", [previous])


def _handler_name(handler: Callable) -> str:
    module = getattr(handler, "__module__", "") or ""
    qualname = getattr(handler, "__qualname__", "") or type(handler).__name__
    return f"{module}.{qualname}" if module else qualname


def dispatch(event: Event) -> int:
    """Run every subscriber of `event.kind` (in its workspace scope), each
    isolated. Returns how many handlers completed. Never raises."""
    if event.kind not in _KINDS:
        return 0
    completed = 0
    budget_ms = handler_timeout_ms()
    for handler, scope in list(_SUBSCRIBERS.get(event.kind, ())):
        if scope is not None and scope != event.workspace_id:
            continue
        started = time.monotonic()
        try:
            with transaction.atomic():
                previous = _set_statement_timeout(budget_ms)
                handler(event)
                _restore_statement_timeout(previous)
        except Exception as exc:  # noqa: BLE001 -- isolation: never into the emitter
            logger.warning(
                "events.handler_failed kind=%s handler=%s error=%s",
                event.kind,
                _handler_name(handler),
                type(exc).__name__,
            )
            continue
        completed += 1
        elapsed_ms = (time.monotonic() - started) * 1000
        if elapsed_ms > budget_ms:
            logger.warning(
                "events.handler_slow kind=%s handler=%s elapsed_ms=%d",
                event.kind,
                _handler_name(handler),
                int(elapsed_ms),
            )
    return completed
