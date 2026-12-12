"""Phase 17 D9/D10: the `mcp_tokens` preflight row -- off -> PASS; on ->
no active token WARN, expiry < 14 days WARN, any `personal`-scoped token
WARN; never a hash or a prefix in the detail."""

from datetime import timedelta

import pytest
from django.utils import timezone

from accounts.authentication import hash_token
from accounts.models import PersonalAccessToken
from accounts.services import register_user
from ops import preflight
from ops.preflight import PASS, WARN
from workspaces.models import Workspace

pytestmark = pytest.mark.django_db


@pytest.fixture
def owner():
    user = register_user(email="owner@test.dev", password="Str0ngDevPass!42", name="Owner")
    user.is_owner = True
    user.save()
    return user


def _token(owner, *, name="claude", days=60, scopes=("firm",), revoked=False, kind="mcp"):
    return PersonalAccessToken.objects.create(
        workspace=Workspace.objects.get(owner=owner),
        user=owner,
        name=name,
        kind=kind,
        scopes=list(scopes),
        token_hash=hash_token(f"jpat_{name}_{days}_{kind}"),
        expires_at=timezone.now() + timedelta(days=days),
        revoked_at=timezone.now() if revoked else None,
    )


def test_off_passes_not_enabled(settings, owner):
    settings.MCP_SERVER_ENABLED = False
    _token(owner, days=2)
    row = preflight._check_mcp_tokens()
    assert row.status == PASS and "not enabled" in row.detail


def test_on_without_an_active_token_warns(settings, owner):
    settings.MCP_SERVER_ENABLED = True
    _token(owner, revoked=True)
    _token(owner, name="cli", kind="cli")
    row = preflight._check_mcp_tokens()
    assert row.status == WARN and "no active mcp token" in row.detail


def test_on_with_a_healthy_firm_token_passes(settings, owner):
    settings.MCP_SERVER_ENABLED = True
    _token(owner)
    row = preflight._check_mcp_tokens()
    assert row.status == PASS and "1 active" in row.detail


def test_expiring_soon_warns(settings, owner):
    settings.MCP_SERVER_ENABLED = True
    _token(owner, name="soon", days=3)
    row = preflight._check_mcp_tokens()
    assert row.status == WARN and "expire within 14 days" in row.detail and "soon" in row.detail


def test_personal_scope_warns(settings, owner):
    settings.MCP_SERVER_ENABLED = True
    token = _token(owner, scopes=("firm", "personal"))
    row = preflight._check_mcp_tokens()
    assert row.status == WARN and "personal scope" in row.detail
    assert token.token_hash not in row.detail and "jpat_" not in row.detail
