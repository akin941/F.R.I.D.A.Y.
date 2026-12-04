import pytest

from accounts.services import register_user
from ai_core.models import ModelProvider, PromptTemplate, PromptVersion
from channels.adapters import get_adapter, register_adapter, unregister_adapter
from channels.adapters.fake import FakeAdapter
from channels.envelope import Envelope
from channels.models import ChannelAccount

# Phase 16 D6: the fake IMAP/SMTP fixtures of the email tests.
from channels.tests.email_fakes import (  # noqa: F401, I001
    email_account,
    email_adapter,
    mailbox,
    smtp,
)
from core.channels import CHANNEL_KINDS
from workspaces.models import Workspace

PASSWORD = "Str0ngDevPass!42"


@pytest.fixture(autouse=True)
def ai_settings(settings):
    settings.AI_FAKE_PROVIDER = True
    settings.AI_RETRY_BACKOFF_SECONDS = 0
    return settings


PUBLIC_IP = "93.184.216.34"


@pytest.fixture(autouse=True)
def fake_dns(monkeypatch):
    """Phase 16 D6: every name resolves to one public address unless a test
    maps it elsewhere (`fake_dns[name] = ip`). No test reaches DNS."""
    import socket

    from channels import hosts

    answers = {}

    def resolve(host, port, type=0, **kwargs):
        ip = answers.get(host, PUBLIC_IP)
        family = socket.AF_INET6 if ":" in ip else socket.AF_INET
        return [(family, socket.SOCK_STREAM, 6, "", (ip, port))]

    monkeypatch.setattr(hosts, "resolver", resolve)
    return answers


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
def stranger(db):
    """Another user with their own personal workspace (not the owner)."""
    return register_user(email="stranger@test.dev", password=PASSWORD, name="Stranger")


@pytest.fixture
def stranger_workspace(stranger):
    return Workspace.objects.get(owner=stranger, type=Workspace.Type.PERSONAL)


def _prompt(name, purpose, content):
    template = PromptTemplate.objects.create(name=name, purpose=purpose)
    version = PromptVersion.objects.create(template=template, version=1, content=content)
    template.active_version = version
    template.save(update_fields=["active_version"])
    return version


@pytest.fixture
def llm(db):
    """The fake provider and the prompts a chat turn needs (no real model,
    CLAUDE.md rule 5)."""
    ModelProvider.objects.create(
        name="fake-local",
        provider_type=ModelProvider.ProviderType.FAKE,
        model_id="fake-1",
        priority=0,
    )
    _prompt("friday_system", "chat", "You are Friday.")
    _prompt("friday_router_intent", "router.intent", "Classify the message.")
    _prompt("friday_router_task_draft", "router.task_draft", "Extract the task.")


@pytest.fixture
def adapters():
    """A FakeAdapter registered for every kind (in place of the real
    Telegram adapter), the real ones restored afterwards."""
    fakes = {kind: FakeAdapter(kind) for kind in CHANNEL_KINDS}
    real = {kind: get_adapter(kind) for kind in CHANNEL_KINDS}
    for kind, adapter in fakes.items():
        unregister_adapter(kind)
        register_adapter(adapter)
    yield fakes
    for kind in fakes:
        unregister_adapter(kind)
        if real[kind] is not None:
            register_adapter(real[kind])


@pytest.fixture
def make_account(workspace):
    def make(kind="telegram", **fields):
        defaults = {"enabled": True, "pairing_mode": "reply" if kind == "telegram" else "silent"}
        defaults.update(fields)
        return ChannelAccount.objects.create(workspace=workspace, kind=kind, **defaults)

    return make


def envelope(external_id="peer-1", text="hello", message_id="m-1", is_direct=True, **extra):
    return Envelope(
        external_id=external_id, text=text, message_id=message_id, is_direct=is_direct, **extra
    )


@pytest.fixture
def deliver(django_capture_on_commit_callbacks):
    """`accept_envelope` with its on-commit enqueue run (the test database
    never commits), i.e. what an adapter sees in production."""
    from channels.ingest import accept_envelope

    def run(account, env):
        with django_capture_on_commit_callbacks(execute=True):
            return accept_envelope(account, env)

    return run
