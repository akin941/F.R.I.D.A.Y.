"""Shared fixtures for the Phase 18 D6 standing-intent tests: the owner and
their personal workspace, a firm with a non-owner member, open tasks to
watch, and helpers that create intents through the one service door. No
test reaches a model or the network (the gateway runs the fake provider)."""

import pytest
from rest_framework.test import APIClient

from accounts import devices
from accounts.models import PersonalAccessToken, User
from accounts.services import register_user
from accounts.tests.node_voice_helpers import bearer, make_pat, mint_token, pair_node
from core.channels import CHANNEL_WEB
from intents import services
from tasks.models import Task
from workspaces.models import Workspace, WorkspaceMember

PASSWORD = "Str0ngDevPass!42"
BASE = "/api/v1/intents"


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
def member_workspace(member):
    return Workspace.objects.get(owner=member, type=Workspace.Type.PERSONAL)


@pytest.fixture
def firm(owner, member):
    firm = Workspace.objects.create(name="Acme", type=Workspace.Type.COMPANY, owner=owner)
    WorkspaceMember.objects.create(workspace=firm, user=owner, role=WorkspaceMember.Role.OWNER)
    WorkspaceMember.objects.create(workspace=firm, user=member, role=WorkspaceMember.Role.MEMBER)
    return firm


def make_node(owner, name="MacBook"):
    """A paired node (its name is client-supplied at pairing)."""
    from accounts.models import DevicePairingCode, TrustedDevice
    from nodes.services import pair_node as pair

    raw, _ = devices.issue_pairing_code(
        owner=owner,
        kind=DevicePairingCode.Kind.STRONG,
        issued_via=DevicePairingCode.IssuedVia.MANAGEMENT_COMMAND,
        device_kind=TrustedDevice.Kind.NODE,
    )
    return pair(raw_code=raw, node_name=name, protocol_versions=[1]).node


def make_task(workspace, actor, title="Raporu bitir"):
    return Task.objects.create(workspace=workspace, created_by=actor, title=title)


@pytest.fixture
def task(owner, workspace):
    return make_task(workspace, owner)


def create(workspace, owner, **fields):
    fields.setdefault("event_kind", "tasks.completed")
    return services.create_intent(workspace=workspace, actor=owner, channel=CHANNEL_WEB, **fields)


@pytest.fixture
def principals(owner, workspace, member, web_client):
    _, secret = pair_node(owner)
    voice = mint_token(secret)

    def make(principal):
        if principal == "owner-web":
            return web_client(owner)
        if principal == "kill-switched-owner":
            devices.engage_node_kill_switch(owner=owner, via="test")
            return web_client(owner)
        if principal.startswith("owner-pat-"):
            return bearer(make_pat(owner, workspace, principal.removeprefix("owner-pat-"))[0])
        if principal == "node-secret":
            return bearer(secret)
        if principal == "node-voice":
            return bearer(voice)
        if principal == "non-owner":
            return web_client(member)
        if principal == "agent":
            return web_client(User.objects.create_user(email="agent@test.dev", is_agent=True))
        return APIClient()

    return make


MATRIX = [
    ("owner-web", 200),
    ("kill-switched-owner", 200),
    ("owner-pat-" + PersonalAccessToken.Kind.CLI, 401),
    ("owner-pat-" + PersonalAccessToken.Kind.OPENAI, 401),
    ("owner-pat-" + PersonalAccessToken.Kind.HOOK, 401),
    ("owner-pat-" + PersonalAccessToken.Kind.MCP, 401),
    ("node-secret", 401),
    ("node-voice", 401),
    ("non-owner", 403),
    ("agent", 403),
    ("anonymous", 401),
]
