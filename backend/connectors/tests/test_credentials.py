"""Phase 15 D2: the credential vault -- owner over the web, personal
workspace only; values write-only and encrypted at rest; never in a
response, audit row, log or repr; bound to one connector; the ADR-009
trash move; denied inside unattended runs."""

import json
import logging
from datetime import timedelta

import pytest
from cryptography.fernet import Fernet
from django.utils import timezone
from rest_framework.test import APIClient

from accounts import devices
from accounts.models import PersonalAccessToken, User
from accounts.services import register_user
from accounts.tests.node_voice_helpers import bearer, make_pat, mint_token, pair_node
from audit.models import AuditLog
from connectors import credentials
from connectors.models import Credential
from connectors.tasks import purge_expired_trashed_credentials_task
from core import crypto
from core.channels import CHANNEL_WEB
from core.unattended import UnattendedDenied, unattended_run
from workspaces.models import Workspace, WorkspaceMember

pytestmark = pytest.mark.django_db

BASE = "/api/v1/connectors/credentials"
SECRET = "ghp_SUPERSECRETVALUE_0123456789abcd"
PASSWORD = "Str0ngDevPass!42"


@pytest.fixture(autouse=True)
def key(settings):
    settings.FRIDAY_CREDENTIAL_KEY = Fernet.generate_key().decode()
    settings.FRIDAY_CREDENTIAL_KEY_PREVIOUS = ""
    return settings


@pytest.fixture
def member(db):
    return register_user(email="member@test.dev", password=PASSWORD, name="Member")


@pytest.fixture
def firm_ws(owner, member):
    firm = Workspace.objects.create(name="Acme", type=Workspace.Type.COMPANY, owner=owner)
    WorkspaceMember.objects.create(workspace=firm, user=owner, role=WorkspaceMember.Role.OWNER)
    WorkspaceMember.objects.create(workspace=firm, user=member, role=WorkspaceMember.Role.MEMBER)
    return firm


def _create(owner, workspace, **overrides):
    fields = {
        "connector": "github",
        "name": "token",
        "kind": "bearer",
        "value": SECRET,
        **overrides,
    }
    return credentials.create_credential(
        actor=owner, workspace=workspace, channel=CHANNEL_WEB, **fields
    )


def test_round_trip_never_returns_the_value(owner, workspace, web_client, caplog):
    caplog.set_level(logging.DEBUG)
    client = web_client(owner)
    created = client.post(
        f"{BASE}?workspace={workspace.pk}",
        {"connector": "github", "name": "token", "kind": "bearer", "value": SECRET},
        format="json",
    )
    assert created.status_code == 201, created.content
    body = created.json()
    assert body["hint"] == SECRET[-4:]
    listing = client.get(f"{BASE}?workspace={workspace.pk}")
    assert listing.status_code == 200
    assert listing.json()["key_configured"] is True
    assert "github" in listing.json()["connectors"]
    row = Credential.objects.get()
    everything = json.dumps([created.json(), listing.json()])
    assert SECRET not in everything and row.ciphertext not in everything
    assert SECRET not in row.ciphertext and SECRET not in repr(row) and SECRET not in str(row)
    rotated = client.post(f"{BASE}/{row.pk}/rotate", {"value": "short"}, format="json")
    assert rotated.status_code == 200 and rotated.json()["hint"] == ""
    assert rotated.json()["rotated_at"]
    audits = AuditLog.objects.filter(action__startswith="connector.credential_")
    assert {a.action for a in audits} == {
        "connector.credential_created",
        "connector.credential_rotated",
    }
    dumped = json.dumps([a.metadata for a in audits])
    assert SECRET not in dumped and "short" not in dumped
    assert SECRET not in caplog.text


def test_values_decrypt_only_for_their_connector(owner, workspace):
    _create(owner, workspace)
    assert credentials.credential_value(workspace, "github", "token") == ("bearer", SECRET)
    with pytest.raises(credentials.CredentialUnavailable) as exc:
        credentials.credential_value(workspace, "google", "token")
    assert exc.value.code == "credential_missing"
    row = Credential.objects.get()
    assert row.last_used_at is not None


def test_validation(owner, workspace):
    for overrides in (
        {"connector": "nope"},
        {"name": "Bad Name"},
        {"kind": "oauth"},
        {"value": ""},
        {"value": "a\nb"},
        {"kind": "basic", "value": "no-colon"},
        {"value": "x" * 5000},
    ):
        with pytest.raises(credentials.CredentialError):
            _create(owner, workspace, **overrides)
    _create(owner, workspace, kind="basic", value="user:pass")
    with pytest.raises(credentials.CredentialConflict):
        _create(owner, workspace, kind="basic", value="user:pass")


def test_trash_restore_and_retention(owner, workspace, web_client, settings):
    row = _create(owner, workspace)
    client = web_client(owner)
    assert client.delete(f"{BASE}/{row.pk}").status_code == 204
    with pytest.raises(credentials.CredentialUnavailable):
        credentials.credential_value(workspace, "github", "token")
    assert client.get(f"{BASE}?workspace={workspace.pk}").json()["results"] == []
    trashed = client.get(f"{BASE}?workspace={workspace.pk}&trashed=1").json()["results"]
    assert [r["id"] for r in trashed] == [str(row.pk)]
    # A trashed name still blocks a new one (a restore never collides).
    with pytest.raises(credentials.CredentialConflict):
        _create(owner, workspace)
    assert client.post(f"{BASE}/{row.pk}/restore").status_code == 200
    assert credentials.credential_value(workspace, "github", "token")[1] == SECRET
    client.delete(f"{BASE}/{row.pk}")
    purge_expired_trashed_credentials_task()
    assert Credential.all_objects.filter(pk=row.pk).exists()
    Credential.all_objects.filter(pk=row.pk).update(
        deleted_at=timezone.now() - timedelta(days=settings.TRASH_RETENTION_DAYS + 1)
    )
    assert purge_expired_trashed_credentials_task() == 1
    assert not Credential.all_objects.filter(pk=row.pk).exists()
    assert AuditLog.objects.filter(action="connector.credential_purged").exists()


def test_without_a_key_nothing_is_stored(owner, workspace, web_client, settings):
    settings.FRIDAY_CREDENTIAL_KEY = ""
    response = web_client(owner).post(
        f"{BASE}?workspace={workspace.pk}",
        {"connector": "github", "name": "token", "kind": "bearer", "value": SECRET},
        format="json",
    )
    assert response.status_code == 503
    assert response.json()["code"] == "credential_key_missing"
    assert not Credential.all_objects.exists()


def test_a_changed_key_makes_values_unreadable_and_rotation_recovers(owner, workspace, settings):
    old = settings.FRIDAY_CREDENTIAL_KEY
    _create(owner, workspace)
    settings.FRIDAY_CREDENTIAL_KEY = Fernet.generate_key().decode()
    with pytest.raises(credentials.CredentialUnavailable) as exc:
        credentials.credential_value(workspace, "github", "token")
    assert exc.value.code == "credential_unreadable"
    settings.FRIDAY_CREDENTIAL_KEY_PREVIOUS = old
    assert credentials.credential_value(workspace, "github", "token")[1] == SECRET
    row = Credential.objects.get()
    Credential.objects.filter(pk=row.pk).update(ciphertext=crypto.rotate(row.ciphertext))
    settings.FRIDAY_CREDENTIAL_KEY_PREVIOUS = ""
    assert credentials.credential_value(workspace, "github", "token")[1] == SECRET


def test_writes_are_denied_inside_an_unattended_run(owner, workspace):
    with unattended_run(
        "flowrun:test", allowed_purposes=frozenset(), on_denied=lambda denial: None
    ):
        with pytest.raises(UnattendedDenied):
            _create(owner, workspace)
    assert not Credential.all_objects.exists()


@pytest.fixture
def principals(owner, workspace, member, firm_ws, web_client):
    _, secret = pair_node(owner)
    voice = mint_token(secret)

    def make(principal):
        if principal in ("owner-web", "owner-firm"):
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
        if principal in ("non-owner", "firm-member"):
            return web_client(member)
        if principal == "agent":
            return web_client(User.objects.create_user(email="agent@test.dev", is_agent=True))
        return APIClient()

    return make


MATRIX = [
    ("owner-web", "ok"),
    ("owner-firm", 404),
    ("kill-switched-owner", "ok"),
    ("owner-pat-" + PersonalAccessToken.Kind.CLI, 401),
    ("owner-pat-" + PersonalAccessToken.Kind.OPENAI, 401),
    ("owner-pat-" + PersonalAccessToken.Kind.HOOK, 401),
    ("node-secret", 401),
    ("node-voice", 401),
    ("non-owner", 404),
    ("firm-member", 404),
    ("agent", 404),
    ("anonymous", 401),
]
OK = {"list": 200, "create": 201, "rotate": 200, "delete": 204, "restore": 200}


@pytest.mark.parametrize(("principal", "expected"), MATRIX)
@pytest.mark.parametrize("endpoint", sorted(OK))
def test_role_matrix(principals, owner, workspace, firm_ws, endpoint, principal, expected):
    row = _create(owner, workspace)
    trashed = _create(owner, workspace, name="old")
    Credential.objects.filter(pk=trashed.pk).update(deleted_at=timezone.now())
    # Rows planted in the firm (only the ORM could): the firm principals
    # address those; a non-personal row answers 404.
    firm_row = Credential.objects.create(
        workspace=firm_ws,
        connector="github",
        name="token",
        kind="bearer",
        ciphertext=crypto.encrypt(SECRET),
        created_by=owner,
    )
    firm_trashed = Credential.objects.create(
        workspace=firm_ws,
        connector="github",
        name="old",
        kind="bearer",
        ciphertext=crypto.encrypt(SECRET),
        created_by=owner,
        deleted_at=timezone.now(),
    )
    firm_side = principal in ("owner-firm", "firm-member")
    target = firm_ws if firm_side else workspace
    if firm_side:
        row, trashed = firm_row, firm_trashed
    client = principals(principal)
    calls = {
        "list": lambda: client.get(BASE, {"workspace": str(target.pk)}),
        "create": lambda: client.post(
            f"{BASE}?workspace={target.pk}",
            {"connector": "github", "name": "new", "kind": "api_key", "value": "v" * 20},
            format="json",
        ),
        "rotate": lambda: client.post(f"{BASE}/{row.pk}/rotate", {"value": "new"}, format="json"),
        "delete": lambda: client.delete(f"{BASE}/{row.pk}"),
        "restore": lambda: client.post(f"{BASE}/{trashed.pk}/restore"),
    }
    response = calls[endpoint]()
    if expected == "ok":
        assert response.status_code == OK[endpoint], response.content
        return
    assert response.status_code == expected, (endpoint, response.status_code, response.content)
    row.refresh_from_db()
    assert row.deleted_at is None and row.rotated_at is None
    assert Credential.all_objects.count() == 4
    assert Credential.all_objects.filter(deleted_at__isnull=False).count() == 2
    assert SECRET not in response.content.decode()
