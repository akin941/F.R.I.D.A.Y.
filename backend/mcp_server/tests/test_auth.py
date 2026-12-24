"""The `mcp` token (Phase 17 D9): who may mint it, what it reaches, and the
authentication matrix of `/api/v1/mcp` -- missing, invalid, revoked,
expired and other-kind tokens refused; an `mcp` token refused everywhere
else; another workspace's data never visible."""

from datetime import timedelta

import pytest
from django.utils import timezone

from accounts.authentication import hash_token
from accounts.models import PersonalAccessToken
from audit.models import AuditLog
from mcp_server.tests.conftest import bearer, body, call, result_json, rpc
from tasks.models import Task
from workspaces.models import Workspace

pytestmark = pytest.mark.django_db


# --- mint (permission matrix of the token endpoints) ---------------------------


def test_owner_mints_an_mcp_token_on_the_web(mint, personal):
    response = mint()
    assert response.status_code == 201
    assert response.data["kind"] == "mcp"
    assert response.data["scopes"] == ["firm"]
    assert response.data["token"].startswith("jpat_")
    token = PersonalAccessToken.objects.get(pk=response.data["id"])
    assert token.workspace == personal
    # Hashed at rest: the raw value is nowhere in the row.
    assert token.token_hash == hash_token(response.data["token"])
    assert response.data["token"] not in str(token.__dict__)
    # 90 days by default (MCP_TOKEN_MAX_TTL_DAYS).
    assert timedelta(days=89) < token.expires_at - timezone.now() <= timedelta(days=90)
    log = AuditLog.objects.get(action="accounts.pat.created")
    assert log.metadata["kind"] == "mcp" and log.metadata["scopes"] == ["firm"]


def test_personal_scope_is_an_explicit_choice(mint):
    response = mint(scopes=["personal"])
    assert response.status_code == 201
    assert response.data["scopes"] == ["firm", "personal"]


def test_mcp_lifetime_is_capped(mint):
    assert mint(expires_in_days=91).status_code == 400
    assert mint(expires_in_days=30).status_code == 201


def test_only_mcp_tokens_carry_other_scopes(mint):
    response = mint(kind="cli", scopes=["firm", "personal"])
    assert response.status_code == 400
    assert not PersonalAccessToken.objects.exists()


def test_unknown_scope_refused(mint):
    assert mint(scopes=["admin"]).status_code == 400


def test_mcp_token_not_for_a_company_workspace(mint, firm):
    response = mint(workspace=firm)
    assert response.status_code == 400
    assert not PersonalAccessToken.objects.exists()


def test_a_non_owner_cannot_mint_an_mcp_token(mint, member, firm):
    member_personal = Workspace.objects.get(owner=member, type=Workspace.Type.PERSONAL)
    assert mint(user=member, workspace=member_personal).status_code == 400
    assert mint(user=member, workspace=firm).status_code == 400
    assert not PersonalAccessToken.objects.filter(kind="mcp").exists()


def test_the_db_refuses_a_personal_scope_on_another_kind(owner, personal):
    from django.db import IntegrityError, transaction

    with pytest.raises(IntegrityError), transaction.atomic():
        PersonalAccessToken.objects.create(
            workspace=personal,
            user=owner,
            name="x",
            kind="cli",
            scopes=["firm", "personal"],
            token_hash=hash_token("jpat_x"),
        )


@pytest.mark.parametrize("kind", ["cli", "openai", "hook", "mcp"])
def test_no_token_can_mint_or_list_tokens(mint, kind):
    raw = mint(kind=kind).data["token"]
    client = bearer(raw)
    assert client.get("/api/v1/auth/tokens").status_code in (401, 403)
    response = client.post("/api/v1/auth/tokens", {"name": "x", "kind": "mcp"}, format="json")
    assert response.status_code in (401, 403)


def test_owner_revokes_and_the_token_dies_at_once(web_client, owner, mint):
    response = mint()
    raw, token_id = response.data["token"], response.data["id"]
    assert rpc(raw, "ping").status_code == 200
    assert web_client(owner).post(f"/api/v1/auth/tokens/{token_id}/revoke").status_code == 200
    assert rpc(raw, "ping").status_code == 401


def test_an_mcp_token_cannot_revoke_itself(mint):
    response = mint()
    raw, token_id = response.data["token"], response.data["id"]
    assert bearer(raw).post(f"/api/v1/auth/tokens/{token_id}/revoke").status_code in (401, 403)
    assert PersonalAccessToken.objects.get(pk=token_id).revoked_at is None


def test_scopes_are_listed(web_client, owner, mint):
    mint(scopes=["firm", "personal"])
    listing = web_client(owner).get("/api/v1/auth/tokens").data
    assert listing[0]["scopes"] == ["firm", "personal"]


# --- the endpoint's authentication matrix --------------------------------------


def test_missing_token(mcp_token):
    response = rpc(None, "ping")
    assert response.status_code == 401
    assert response["WWW-Authenticate"] == "Bearer"


def test_invalid_token():
    assert rpc("jpat_not-a-real-token", "ping").status_code == 401


def test_non_pat_shaped_token():
    assert rpc("abc.def.ghi", "ping").status_code == 401


def test_expired_token(mcp_token):
    PersonalAccessToken.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
    assert rpc(mcp_token, "ping").status_code == 401


@pytest.mark.parametrize("kind", ["cli", "openai", "hook"])
def test_other_kinds_are_refused_here(mint, kind):
    raw = mint(kind=kind).data["token"]
    response = rpc(raw, "ping")
    assert response.status_code == 403
    log = AuditLog.objects.filter(action="accounts.pat.auth_failed").latest("created_at")
    assert log.metadata["reason"] == "wrong_kind" and log.metadata["surface"] == "mcp"


def test_a_web_session_is_not_an_mcp_client(web_client, owner):
    import json

    response = web_client(owner).post(
        "/api/v1/mcp",
        data=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}),
        content_type="application/json",
    )
    assert response.status_code in (401, 403)


def test_ownership_moving_away_kills_the_token(mcp_token, owner):
    owner.is_owner = False
    owner.save()
    assert rpc(mcp_token, "ping").status_code == 401
    log = AuditLog.objects.filter(action="accounts.pat.auth_failed").latest("created_at")
    assert log.metadata["reason"] == "mcp_binding"


def test_inactive_owner_is_refused(mcp_token, owner):
    owner.is_active = False
    owner.save()
    assert rpc(mcp_token, "ping").status_code == 401


# --- an mcp token is refused everywhere else -----------------------------------


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "/api/v1/ai/conversations"),
        ("post", "/api/v1/ai/conversations"),
        ("get", "/api/v1/approvals/requests"),
        ("get", "/api/v1/tasks"),
        ("get", "/api/v1/agents"),
        ("get", "/api/v1/activity/summary"),
        ("get", "/api/v1/assistant/search?q=x"),
        ("get", "/api/v1/auth/me"),
        ("post", "/v1/chat/completions"),
    ],
)
def test_an_mcp_token_is_refused_elsewhere(mcp_token, method, path):
    response = getattr(bearer(mcp_token), method)(path, {}, format="json")
    assert response.status_code in (401, 403, 404), (path, response.status_code)
    assert response.status_code != 200


def test_an_mcp_token_cannot_decide_a_card(mcp_token, personal):
    text = call(mcp_token, "propose_task", {"title": "Write docs"})
    card_id = result_json(text)["approval_id"]
    for action in ("approve", "reject"):
        response = bearer(mcp_token).post(f"/api/v1/approvals/requests/{card_id}/{action}")
        assert response.status_code == 403
    from approvals.models import ApprovalRequest

    assert ApprovalRequest.objects.get(pk=card_id).status == "pending"
    assert not Task.objects.exists()


def test_an_mcp_token_is_explicitly_refused_by_the_cli_authenticator(mcp_token):
    response = bearer(mcp_token).get("/api/v1/approvals/requests")
    assert response.status_code == 403
    log = AuditLog.objects.filter(action="accounts.pat.auth_failed").latest("created_at")
    assert log.metadata["reason"] == "mcp_kind_refused"


# --- scope: another workspace's data is never visible --------------------------


def test_other_workspaces_are_never_visible(mcp_token, owner, personal, firm, member):
    Task.objects.create(workspace=personal, title="mine-personal", created_by=owner)
    Task.objects.create(workspace=firm, title="firm-task", created_by=owner)
    member_personal = Workspace.objects.get(owner=member, type=Workspace.Type.PERSONAL)
    Task.objects.create(workspace=member_personal, title="member-task", created_by=member)
    items = result_json(call(mcp_token, "tasks_list"))["items"]
    assert [item["title"] for item in items] == ["mine-personal"]


def test_audit_never_holds_argument_text(mcp_token):
    call(mcp_token, "propose_task", {"title": "secret plan zebra", "notes": "more secrets"})
    log = AuditLog.objects.get(action="mcp.call")
    assert log.metadata["tool"] == "propose_task"
    assert log.metadata["outcome"] == "ok"
    assert log.metadata["token_prefix"] == mcp_token[:9]
    assert "zebra" not in str(log.metadata) and "secrets" not in str(log.metadata)


def test_every_call_is_audited_including_refusals(mcp_token):
    call(mcp_token, "memory_search", {"query": "x"})
    call(mcp_token, "nope")
    outcomes = sorted(
        AuditLog.objects.filter(action="mcp.call").values_list("metadata", flat=True),
        key=lambda m: m["outcome"],
    )
    assert [m["outcome"] for m in outcomes] == ["personal_scope_required", "unknown_tool"]


def test_rate_limit_per_token(settings, mcp_token, mint):
    settings.MCP_RATE = "2/min"
    assert rpc(mcp_token, "ping").status_code == 200
    assert rpc(mcp_token, "ping").status_code == 200
    assert rpc(mcp_token, "ping").status_code == 429
    # Another token has its own budget.
    other = mint().data["token"]
    assert rpc(other, "ping").status_code == 200


def test_rate_limit_fails_closed(mcp_token, monkeypatch):
    from mcp_server.throttling import McpTokenThrottle

    class DownCache:
        def get(self, *args, **kwargs):
            raise ConnectionError("redis down")

        set = get

    monkeypatch.setattr(McpTokenThrottle, "cache", DownCache())
    assert rpc(mcp_token, "ping").status_code == 503


def test_the_token_never_appears_in_a_response(mcp_token):
    response = rpc(mcp_token, "tools/list")
    assert mcp_token not in repr(body(response))
