"""Phase 14 branch 1 fixtures: the owner, a personal and a firm workspace
(with a non-owner member), and fake read tools the tests control."""

import pytest

from accounts.services import register_user
from tools import registry
from workspaces.models import Workspace, WorkspaceMember

PASSWORD = "Str0ngDevPass!42"


@pytest.fixture
def owner(db):
    user = register_user(email="owner@test.dev", password=PASSWORD, name="Owner")
    user.is_owner = True
    user.save()
    return user


@pytest.fixture
def workspace(owner):
    return Workspace.objects.get(owner=owner, type=Workspace.Type.PERSONAL)


@pytest.fixture
def member(db):
    return register_user(email="member@test.dev", password=PASSWORD, name="Member")


@pytest.fixture
def firm(owner, member):
    firm = Workspace.objects.create(name="Acme", type=Workspace.Type.COMPANY, owner=owner)
    WorkspaceMember.objects.create(workspace=firm, user=owner, role=WorkspaceMember.Role.OWNER)
    WorkspaceMember.objects.create(workspace=firm, user=member, role=WorkspaceMember.Role.MEMBER)
    return firm


class _Args:
    """A permissive argument check standing in for a DRF serializer."""


class FakeRead:
    """A controllable read tool: `result` (a ReadResult), `error` (raised
    instead), `calls` (the arguments it saw)."""

    def __init__(
        self,
        name,
        *,
        available=True,
        mode="sync",
        accepts_context=False,
        flow_context=False,
        scope_fields=None,
        channels=frozenset({"web", "flow"}),
        poll_items=None,
        argument_serializer=None,
    ):
        self.name = name
        self.available = available
        self.result = registry.ReadResult(text="ok", structured={"items": []})
        self.error = None
        self.calls = []
        self.contexts = []
        self.on_call = None
        self.spec = registry.ReadToolSpec(
            name=name,
            description="fake",
            argument_serializer=argument_serializer or _Args,
            data_class=registry.DATA_CLASS_FIRM,
            channels=channels,
            execute=self._execute,
            is_available=self._available,
            source="fake",
            mode=mode,
            start_async=(lambda **kw: None) if mode == "async" else None,
            fetch_async=(lambda handle: None) if mode == "async" else None,
            accepts_context=accepts_context,
            flow_context=flow_context,
            scope_fields=scope_fields,
            # Phase 20 D5: a pollable fake (`registry.PollItems`).
            poll_items=poll_items,
        )

    def _available(self, workspace, context=None):
        return self.available

    def _execute(self, *, workspace, actor, args, channel, context=None):
        self.calls.append({"args": args, "channel": channel})
        self.contexts.append(context)
        if self.on_call:
            self.on_call()
        if self.error is not None:
            raise self.error
        return self.result


@pytest.fixture
def fake_reads():
    made = []

    def make(name, **kwargs):
        fake = FakeRead(name, **kwargs)
        registry.register_read_tool(fake.spec)
        made.append(name)
        return fake

    yield make
    for name in made:
        registry.unregister_read_tool(name)


class _ImmediateCommit:
    """`flows.services`' view of `django.db.transaction` in tests: the test
    transaction never commits, so the run dispatch registered with
    `on_commit` runs right away (Celery is eager in tests)."""

    from django.db import transaction as _transaction

    atomic = staticmethod(_transaction.atomic)

    @staticmethod
    def on_commit(func, using=None, robust=False):
        func()


@pytest.fixture(autouse=True)
def _dispatch_on_commit(monkeypatch):
    from flows import services

    monkeypatch.setattr(services, "transaction", _ImmediateCommit)
