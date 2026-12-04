"""`/api/v1/channels/...` (Phase 16 D8): role x endpoint permission matrix
(owner web, owner over a low-trust PAT channel, anonymous, a non-owner
user, a company workspace), `deny_if_unattended` on every write,
cross-workspace isolation through `for_actor()`, and the happy paths."""

import uuid

import pytest
from rest_framework.test import APIClient

from accounts.tests.node_voice_helpers import bearer, make_pat
from audit.models import AuditLog
from channels import services
from channels.models import ChannelAccount, ChannelPeer, PairingRequest
from channels.tests.conftest import envelope
from channels.tests.helpers import pair
from core.channels import CHANNEL_WEB
from core.unattended import UnattendedDenied, unattended_run
from workspaces.models import Workspace, WorkspaceMember

pytestmark = pytest.mark.django_db

BASE = "/api/v1/channels"


@pytest.fixture
def scene(make_account, owner, workspace, deliver, adapters):
    account = make_account("telegram")
    peer = pair(account, owner, external_id="paired")
    deliver(account, envelope(external_id="newcomer", message_id="m-new"))
    request = PairingRequest.objects.get(external_id="newcomer")
    return {"account": account, "peer": peer, "request": request, "workspace": workspace}


def _endpoints(scene):
    ws = scene["workspace"].pk
    return [
        ("get", f"{BASE}/accounts?workspace={ws}", None),
        ("post", f"{BASE}/accounts?workspace={ws}", {"kind": "slack"}),
        ("patch", f"{BASE}/accounts/{scene['account'].pk}", {"personal": True}),
        ("get", f"{BASE}/peers?workspace={ws}", None),
        ("post", f"{BASE}/peers/{scene['peer'].pk}/revoke", {}),
        ("get", f"{BASE}/pairing?workspace={ws}", None),
        ("post", f"{BASE}/pairing/{scene['request'].pk}/approve", {"code": "AAAA-AAAA"}),
        ("post", f"{BASE}/pairing/{scene['request'].pk}/deny", {}),
    ]


def _call(client, method, url, body):
    if body is None:
        return getattr(client, method)(url)
    return getattr(client, method)(url, body, format="json")


ENDPOINT_COUNT = 8


@pytest.mark.parametrize("index", range(ENDPOINT_COUNT))
def test_anonymous_is_401(scene, index):
    method, url, body = _endpoints(scene)[index]
    assert _call(APIClient(), method, url, body).status_code == 401


@pytest.mark.parametrize("index", range(ENDPOINT_COUNT))
@pytest.mark.parametrize("kind", ["cli", "openai", "hook"])
def test_a_low_trust_token_is_refused_even_for_the_owner(scene, owner, index, kind):
    """A PAT of any kind never reaches a channel endpoint (web only)."""
    raw, _ = make_pat(owner, scene["workspace"], kind)
    method, url, body = _endpoints(scene)[index]
    response = _call(bearer(raw, trigger=None), method, url, body)
    assert response.status_code in (401, 403), response.content
    assert ChannelPeer.objects.get(pk=scene["peer"].pk).revoked_at is None
    assert PairingRequest.objects.get(pk=scene["request"].pk).status == "pending"


@pytest.mark.parametrize("index", range(ENDPOINT_COUNT))
def test_another_user_never_sees_the_owners_rows(scene, stranger, web_client, index):
    method, url, body = _endpoints(scene)[index]
    response = _call(web_client(stranger), method, url, body)
    assert response.status_code == 404, response.content


def test_a_non_owner_is_refused_on_their_own_workspace(stranger, stranger_workspace, web_client):
    client = web_client(stranger)
    response = client.get(f"{BASE}/accounts?workspace={stranger_workspace.pk}")
    assert response.status_code == 403
    assert response.json()["code"] == "channel.permission_denied"
    response = client.post(
        f"{BASE}/accounts?workspace={stranger_workspace.pk}", {"kind": "slack"}, format="json"
    )
    assert response.status_code == 403
    assert not ChannelAccount.objects.exists()


def test_a_member_of_the_owners_workspace_is_refused(scene, stranger, web_client):
    """A second member added to the owner's workspace (role member or
    admin) still is not the owner."""
    WorkspaceMember.objects.create(
        workspace=scene["workspace"], user=stranger, role=WorkspaceMember.Role.ADMIN
    )
    client = web_client(stranger)
    for method, url, body in _endpoints(scene):
        response = _call(client, method, url, body)
        assert response.status_code == 403, (method, url, response.content)


def test_company_workspaces_have_no_channels(owner, web_client):
    firm = Workspace.objects.create(name="Acme", type=Workspace.Type.COMPANY, owner=owner)
    WorkspaceMember.objects.create(workspace=firm, user=owner, role=WorkspaceMember.Role.OWNER)
    response = web_client(owner).post(
        f"{BASE}/accounts?workspace={firm.pk}", {"kind": "slack"}, format="json"
    )
    assert response.status_code == 403
    assert response.json()["code"] == "channel.permission_denied"


def test_unknown_ids_are_404(owner, workspace, web_client):
    client = web_client(owner)
    missing = uuid.uuid4()
    assert client.patch(f"{BASE}/accounts/{missing}", {}, format="json").status_code == 404
    assert client.post(f"{BASE}/peers/{missing}/revoke", {}, format="json").status_code == 404
    assert client.post(f"{BASE}/pairing/{missing}/deny", {}, format="json").status_code == 404
    assert client.get(f"{BASE}/accounts?workspace=not-a-uuid").status_code == 404


def test_every_write_is_denied_inside_an_unattended_run(scene, owner):
    calls = [
        lambda: services.create_account(
            actor=owner, workspace=scene["workspace"], channel=CHANNEL_WEB, kind="slack"
        ),
        lambda: services.update_account(
            actor=owner,
            channel=CHANNEL_WEB,
            account_id=scene["account"].pk,
            changes={"personal": True},
        ),
        lambda: services.revoke_peer(actor=owner, channel=CHANNEL_WEB, peer_id=scene["peer"].pk),
        lambda: services.approve_pairing(
            actor=owner, channel=CHANNEL_WEB, request_id=scene["request"].pk, code="x"
        ),
        lambda: services.deny_pairing(
            actor=owner, channel=CHANNEL_WEB, request_id=scene["request"].pk
        ),
    ]
    for call in calls:
        with unattended_run("run-1", allowed_purposes=frozenset(), on_denied=lambda d: None):
            with pytest.raises(UnattendedDenied):
                call()
    assert not ChannelAccount.objects.filter(kind="slack").exists()
    assert ChannelPeer.objects.get(pk=scene["peer"].pk).revoked_at is None
    assert PairingRequest.objects.get(pk=scene["request"].pk).status == "pending"


# --- happy paths ---


def test_the_owner_manages_accounts(owner, workspace, web_client):
    client = web_client(owner)
    created = client.post(
        f"{BASE}/accounts?workspace={workspace.pk}", {"kind": "slack"}, format="json"
    )
    assert created.status_code == 201, created.content
    body = created.json()
    assert body["kind"] == "slack" and body["enabled"] is False and body["personal"] is False
    assert body["pairing_mode"] == "silent"
    again = client.post(
        f"{BASE}/accounts?workspace={workspace.pk}", {"kind": "slack"}, format="json"
    )
    assert again.status_code == 409 and again.json()["code"] == "channel.conflict"
    bad = client.post(
        f"{BASE}/accounts?workspace={workspace.pk}", {"kind": "whatsapp"}, format="json"
    )
    assert bad.status_code == 400 and bad.json()["code"] == "channel.invalid"

    patched = client.patch(
        f"{BASE}/accounts/{body['id']}",
        {"enabled": True, "personal": True, "pairing_mode": "reply"},
        format="json",
    )
    assert patched.status_code == 200
    assert patched.json()["personal"] is True and patched.json()["pairing_mode"] == "reply"
    for wrong in ({"personal": "yes"}, {"pairing_mode": "loud"}, {"state": {}}):
        response = client.patch(f"{BASE}/accounts/{body['id']}", wrong, format="json")
        assert response.status_code == 400, wrong
    listing = client.get(f"{BASE}/accounts?workspace={workspace.pk}").json()["results"]
    assert [row["kind"] for row in listing] == ["slack"]
    updated = AuditLog.objects.get(action="channel.account.updated")
    assert updated.metadata == {
        "kind": "slack",
        "enabled": True,
        "personal": True,
        "pairing_mode": "reply",
    }
    assert updated.actor == owner


def test_the_owner_approves_and_revokes(scene, owner, web_client, adapters):
    client = web_client(owner)
    pending = client.get(f"{BASE}/pairing?workspace={scene['workspace'].pk}").json()["results"]
    assert [row["id"] for row in pending] == [str(scene["request"].pk)]
    assert pending[0]["code"] is None  # reply mode: the sender holds it
    assert "external_id" not in pending[0]
    wrong = client.post(
        f"{BASE}/pairing/{scene['request'].pk}/approve", {"code": "AAAA-AAAA"}, format="json"
    )
    assert wrong.status_code == 400 and wrong.json()["code"] == "channel.pairing_code_mismatch"
    code = adapters["telegram"].texts_to("newcomer")[-1].split("Pairing code ")[1].split(" ")[0]
    approved = client.post(
        f"{BASE}/pairing/{scene['request'].pk}/approve", {"code": code}, format="json"
    )
    assert approved.status_code == 201, approved.content
    peers = client.get(f"{BASE}/peers?workspace={scene['workspace'].pk}").json()["results"]
    assert len(peers) == 2 and all("external_id" not in row for row in peers)
    revoked = client.post(f"{BASE}/peers/{approved.json()['id']}/revoke", {}, format="json")
    assert revoked.status_code == 200 and revoked.json()["revoked_at"]
    denied_again = client.post(f"{BASE}/pairing/{scene['request'].pk}/deny", {}, format="json")
    assert denied_again.status_code == 409


def test_a_locked_account_answers_423(scene, owner, web_client):
    client = web_client(owner)
    url = f"{BASE}/pairing/{scene['request'].pk}/approve"
    statuses = [
        client.post(url, {"code": "AAAA-AAAA"}, format="json").status_code for _ in range(6)
    ]
    assert statuses == [400, 400, 400, 400, 423, 423]
    assert client.get(f"{BASE}/accounts?workspace={scene['workspace'].pk}").json()["results"][0][
        "pairing_locked_until"
    ]
