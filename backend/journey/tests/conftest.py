"""Shared fixtures for the Phase 18 D7 journey tests: the owner and their
personal workspace, a member with their own, a firm, one item of each kind
(a learned skill, an owner memory and a learned one, an owner fact, a
standing intent) built through the owning services, and the principals of
the permission matrix. No test reaches a model or the network."""

import pytest
from rest_framework.test import APIClient

from accounts import devices
from accounts.models import PersonalAccessToken, User
from accounts.services import register_user
from accounts.tests.node_voice_helpers import bearer, make_pat, mint_token, pair_node
from core.channels import CHANNEL_WEB
from intents import services as intent_services
from memory import services as memory_services
from memory.graph import services as graph_services
from memory.models import Memory
from skills.tests.helpers import active_skill, skill_text
from workspaces.models import Workspace, WorkspaceMember

PASSWORD = "Str0ngDevPass!42"
BASE = "/api/v1/journey"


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


def make_skill(workspace, owner, name="pr-yaz"):
    return active_skill(workspace, owner, skill_text(name=name))


def make_memory(workspace, actor, title="Kahveyi sade içerim", content=None, **fields):
    memory = memory_services.create_memory(
        workspace=workspace,
        actor=actor,
        title=title,
        content=content or f"{title} -- içerik",
        memory_type=Memory.Type.PREFERENCE,
        sensitivity=fields.pop("sensitivity", Memory.Sensitivity.NORMAL),
    )
    if fields:
        Memory.objects.filter(pk=memory.pk).update(**fields)
        memory.refresh_from_db()
    return memory


def make_fact(workspace, owner, statement="API Hetzner'de çalışıyor", **extra):
    return graph_services.create_fact(
        workspace=workspace,
        actor=owner,
        channel=CHANNEL_WEB,
        subject_kind="service",
        subject_name="API",
        predicate="deployed_to",
        object_kind="tool",
        object_name="Hetzner",
        statement=statement,
        **extra,
    )


def make_intent(workspace, owner, **fields):
    fields.setdefault("event_kind", "tasks.completed")
    return intent_services.create_intent(
        workspace=workspace, actor=owner, channel=CHANNEL_WEB, **fields
    )


@pytest.fixture
def items(owner, workspace):
    """One live item of each kind, plus a trashed intent."""
    skill = make_skill(workspace, owner)
    memory = make_memory(workspace, owner)
    fact = make_fact(workspace, owner)
    intent = make_intent(workspace, owner, label="Rapor bitince")
    gone = make_intent(workspace, owner, label="Eski istek")
    intent_services.cancel_intent(intent=gone, actor=owner, channel=CHANNEL_WEB)
    return {
        "skill": skill,
        "memory": memory,
        "fact": fact,
        "intent": intent,
        "trashed_intent": gone,
    }


@pytest.fixture
def principals(owner, workspace, member, web_client):
    _, secret = pair_node(owner)
    voice = mint_token(secret)

    def make(principal):
        if principal == "owner-web":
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
        if principal == "kill-switched-owner":
            devices.engage_node_kill_switch(owner=owner, via="test")
            return web_client(owner)
        return APIClient()

    return make


MATRIX = [
    ("owner-web", 200),
    ("kill-switched-owner", 200),
    # Every PAT kind; `node_voice` is minted for real below ("node-voice":
    # a node_voice row cannot exist without its node device).
    *[
        ("owner-pat-" + kind, 401)
        for kind in PersonalAccessToken.Kind.values
        if kind != PersonalAccessToken.Kind.NODE_VOICE
    ],
    ("node-secret", 401),
    ("node-voice", 401),
    ("non-owner", 403),
    ("agent", 403),
    ("anonymous", 401),
]
