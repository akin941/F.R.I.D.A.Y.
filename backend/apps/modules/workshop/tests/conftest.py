"""Workshop test fixtures (Phase 7 branch 1): the owner and their personal
workspace, a member, a firm, the Phase 4 principals (every PAT kind, a node
secret, a node voice token), valid specs and builds with versions written
through the real services (no gateway, no model)."""

import copy
from datetime import timedelta

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from accounts import devices
from accounts.models import PersonalAccessToken, User
from accounts.services import register_user
from accounts.tests.node_voice_helpers import bearer, make_pat, mint_token, pair_node
from apps.modules.workshop import services
from apps.modules.workshop.models import WorkshopBuild, WorkshopCall
from core.channels import CHANNEL_WEB
from workspaces.models import Workspace, WorkspaceMember

PASSWORD = "Str0ngDevPass!42"
BASE = "/api/v1/workshop"


def part(part_id, kind="box", params=None, parent=None, **extra):
    row = {
        "id": part_id,
        "kind": kind,
        "params": params if params is not None else {"x": 10, "y": 10, "z": 2},
        "parent": parent,
        "transform": {"position": [0, 0, 0], "rotation": [0, 0, 0], "scale": [1, 1, 1]},
        "material": "brass",
        "label": None,
        "animation": None,
    }
    row.update(extra)
    return row


def make_spec(*parts, title="Saat mekanizması"):
    return {
        "schema": "friday.workshop/v1",
        "title": title,
        "units": "mm",
        "parts": list(parts) or [part("base_plate")],
    }


def clock_spec():
    """The brief's D3 example."""
    return make_spec(
        part(
            "base_plate",
            params={"x": 120, "y": 120, "z": 4},
            label={"text": "Taban plakası", "anchor": "top"},
        ),
        part(
            "hour_gear",
            kind="gear",
            params={"teeth": 48, "module": 1.0, "thickness": 3, "bore_radius": 2},
            parent="base_plate",
            transform={"position": [0, 0, 6], "rotation": [0, 0, 0], "scale": [1, 1, 1]},
            label={"text": "Akrep dişlisi", "anchor": "center"},
            animation={"kind": "rotate", "axis": "z", "rpm": 0.5},
        ),
    )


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


def new_build(owner, workspace, spec=None, *, versions=1, on_shelf=False):
    """A build with `versions` versions (v1 the spec, each later one a title
    change through the real patch applier)."""
    build = services.create_build(actor=owner, workspace=workspace, channel=CHANNEL_WEB)
    if versions:
        services.create_build_version(build=build, spec=copy.deepcopy(spec or clock_spec()))
    for number in range(2, versions + 1):
        build.refresh_from_db()
        services.create_change_version(
            build=build,
            base_version=build.current_version,
            patch={"schema": "friday.workshop.patch/v1", "title": f"Sürüm {number}", "ops": []},
        )
    if on_shelf:
        WorkshopBuild.objects.filter(pk=build.pk).update(on_shelf=True)
    return WorkshopBuild.all_objects.get(pk=build.pk)


def age(build, days):
    """Move a build, its versions and calls `days` into the past."""
    past = timezone.now() - timedelta(days=days)
    WorkshopBuild.all_objects.filter(pk=build.pk).update(created_at=past, updated_at=past)
    # Versions are immutable for the app; a test may still rewrite history
    # with raw SQL-level updates through the base manager's queryset class.
    from django.db import connection

    with connection.cursor() as cursor:
        cursor.execute(
            "UPDATE workshop_workshopversion SET created_at = %s WHERE build_id = %s",
            [past, build.pk],
        )
    WorkshopCall.objects.filter(build=build).update(created_at=past)


def in_flight_call(build, owner, status=WorkshopCall.Status.PENDING):
    return WorkshopCall.objects.create(
        workspace=build.workspace,
        build=build,
        kind=WorkshopCall.Kind.CHANGE,
        status=status,
        requested_by=owner,
    )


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
        if principal == "firm-member":
            other = register_user(email="firm@test.dev", password=PASSWORD, name="Firm")
            firm = Workspace.objects.create(name="Firm", type=Workspace.Type.COMPANY, owner=owner)
            WorkspaceMember.objects.create(
                workspace=firm, user=other, role=WorkspaceMember.Role.MEMBER
            )
            return web_client(other)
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
    ("owner-pat-" + PersonalAccessToken.Kind.CLI, 401),
    ("owner-pat-" + PersonalAccessToken.Kind.OPENAI, 401),
    ("owner-pat-" + PersonalAccessToken.Kind.HOOK, 401),
    ("owner-pat-" + PersonalAccessToken.Kind.MCP, 401),
    ("node-secret", 401),
    ("node-voice", 401),
    ("non-owner", 403),
    ("firm-member", 403),
    ("agent", 403),
    ("anonymous", 401),
]
