from unittest import mock

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.services import register_user
from assistant.models import Conversation
from audit.models import AuditLog
from channels.models import ChannelAccount, ChannelPeer
from integrations.models import TelegramLinkCode
from workspaces.models import Workspace, WorkspaceMember

pytestmark = pytest.mark.django_db

PASSWORD = "Str0ngDevPass!42"


@pytest.fixture(autouse=True)
def webhook_secret(settings):
    settings.TELEGRAM_WEBHOOK_SECRET = "test-secret"
    settings.TELEGRAM_BOT_TOKEN = "test-token"
    settings.TELEGRAM_MODE = "webhook"
    return settings


@pytest.fixture
def owner():
    return register_user(email="owner@test.dev", password=PASSWORD, name="Owner")


@pytest.fixture
def workspace(owner):
    return Workspace.objects.get(owner=owner)


@pytest.fixture
def outsider():
    return register_user(email="outsider@test.dev", password=PASSWORD, name="Outsider")


def pat_client(raw_token):
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {raw_token}")
    return client


# --- link-code mint ---


def test_mint_link_code_returns_code_and_expiry(owner, workspace, web_client):
    response = web_client(owner).post(
        "/api/v1/integrations/telegram/link-code", {"workspace": str(workspace.id)}, format="json"
    )
    assert response.status_code == 201
    assert response.data["code"]
    assert response.data["expires_at"]
    assert TelegramLinkCode.objects.filter(user=owner, workspace=workspace).exists()


def test_mint_link_code_in_inaccessible_workspace_is_404(outsider, workspace, web_client):
    response = web_client(outsider).post(
        "/api/v1/integrations/telegram/link-code", {"workspace": str(workspace.id)}, format="json"
    )
    assert response.status_code == 404


def test_mint_link_code_requires_web_auth_not_pat(owner, workspace):
    """PersonalAccessTokenAuthentication is never allowlisted on this view
    -- minting a link code is itself a sensitive, human-decided action,
    same discipline as minting a PersonalAccessToken (accounts/views.py)."""
    from accounts.authentication import hash_token
    from accounts.models import PersonalAccessToken

    raw = "jpat_test-raw-token-0000000000000000"
    PersonalAccessToken.objects.create(
        user=owner, workspace=workspace, name="test", token_hash=hash_token(raw)
    )
    response = pat_client(raw).post(
        "/api/v1/integrations/telegram/link-code", {"workspace": str(workspace.id)}, format="json"
    )
    assert response.status_code == 401


# --- link-status / unlink ---


def _peer(workspace, owner, chat_id="12345"):
    account, _ = ChannelAccount.objects.get_or_create(
        workspace=workspace,
        kind="telegram",
        defaults={"enabled": True, "personal": True, "pairing_mode": "reply"},
    )
    conversation = Conversation.objects.create(workspace=workspace, created_by=owner)
    return ChannelPeer.objects.create(
        workspace=workspace,
        account=account,
        external_id=chat_id,
        user=owner,
        conversation=conversation,
        paired_at=timezone.now(),
    )


def test_link_status_reflects_unlinked_then_linked(owner, workspace, web_client):
    response = web_client(owner).get(
        f"/api/v1/integrations/telegram/link-status?workspace={workspace.id}"
    )
    assert response.status_code == 200
    assert response.data == {"linked": False, "chat_id": None, "linked_at": None}

    _peer(workspace, owner)
    response = web_client(owner).get(
        f"/api/v1/integrations/telegram/link-status?workspace={workspace.id}"
    )
    assert response.status_code == 200
    assert response.data["linked"] is True
    assert response.data["chat_id"] == "12345"
    assert response.data["linked_at"] is not None


def test_unlink_revokes_the_peer_but_keeps_conversation_and_messages(owner, workspace, web_client):
    peer = _peer(workspace, owner)

    response = web_client(owner).delete(
        f"/api/v1/integrations/telegram/link?workspace={workspace.id}"
    )
    assert response.status_code == 204
    peer.refresh_from_db()
    assert peer.revoked_at is not None
    assert Conversation.objects.filter(id=peer.conversation_id).exists()
    assert AuditLog.objects.filter(action="channel.peer.revoked").count() == 1
    status = web_client(owner).get(
        f"/api/v1/integrations/telegram/link-status?workspace={workspace.id}"
    )
    assert status.data["linked"] is False


def test_unlink_requires_web_auth_not_pat(owner, workspace):
    from accounts.authentication import hash_token
    from accounts.models import PersonalAccessToken

    peer = _peer(workspace, owner)
    raw = "jpat_test-raw-token-0000000000000001"
    PersonalAccessToken.objects.create(
        user=owner, workspace=workspace, name="test", token_hash=hash_token(raw)
    )
    response = pat_client(raw).delete(
        f"/api/v1/integrations/telegram/link?workspace={workspace.id}"
    )
    assert response.status_code == 401
    peer.refresh_from_db()
    assert peer.revoked_at is None


def test_link_status_requires_web_auth_not_pat(owner, workspace):
    from accounts.authentication import hash_token
    from accounts.models import PersonalAccessToken

    raw = "jpat_test-raw-token-0000000000000002"
    PersonalAccessToken.objects.create(
        user=owner, workspace=workspace, name="test", token_hash=hash_token(raw)
    )
    response = pat_client(raw).get(
        f"/api/v1/integrations/telegram/link-status?workspace={workspace.id}"
    )
    assert response.status_code == 401


def test_mint_link_code_in_a_company_workspace_is_refused(owner, web_client):
    company = Workspace.objects.create(name="Acme", type=Workspace.Type.COMPANY, owner=owner)
    WorkspaceMember.objects.create(workspace=company, user=owner, role=WorkspaceMember.Role.OWNER)
    response = web_client(owner).post(
        "/api/v1/integrations/telegram/link-code", {"workspace": str(company.id)}, format="json"
    )
    assert response.status_code == 400
    assert not TelegramLinkCode.objects.exists()


def test_relinking_after_unlink_shows_the_new_chat(owner, workspace, web_client):
    _peer(workspace, owner)
    web_client(owner).delete(f"/api/v1/integrations/telegram/link?workspace={workspace.id}")
    _peer(workspace, owner, chat_id="67890")
    response = web_client(owner).get(
        f"/api/v1/integrations/telegram/link-status?workspace={workspace.id}"
    )
    assert response.data["chat_id"] == "67890"


def test_link_status_requires_workspace_param(owner, web_client):
    response = web_client(owner).get("/api/v1/integrations/telegram/link-status")
    assert response.status_code == 400


def test_unlink_out_of_scope_workspace_is_404(outsider, workspace, web_client):
    response = web_client(outsider).delete(
        f"/api/v1/integrations/telegram/link?workspace={workspace.id}"
    )
    assert response.status_code == 404


# --- webhook security ---


def test_webhook_answers_404_in_poll_mode_even_with_the_right_secret(settings):
    """Phase 16 D3: in the default poll mode nothing listens for Telegram."""
    settings.TELEGRAM_MODE = "poll"
    with mock.patch("integrations.views.process_telegram_update.delay") as delay:
        response = APIClient().post(
            "/api/v1/integrations/telegram/webhook",
            {"update_id": 1},
            format="json",
            HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN="test-secret",
        )
    assert response.status_code == 404
    delay.assert_not_called()


def test_webhook_missing_secret_header_is_403_and_does_nothing():
    with mock.patch("integrations.views.process_telegram_update.delay") as delay:
        response = APIClient().post(
            "/api/v1/integrations/telegram/webhook", {"update_id": 1}, format="json"
        )
    assert response.status_code == 403
    delay.assert_not_called()


def test_webhook_wrong_secret_header_is_403_and_does_nothing():
    with mock.patch("integrations.views.process_telegram_update.delay") as delay:
        response = APIClient().post(
            "/api/v1/integrations/telegram/webhook",
            {"update_id": 1},
            format="json",
            HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN="wrong",
        )
    assert response.status_code == 403
    delay.assert_not_called()


def test_webhook_unconfigured_secret_never_matches_empty_header(settings):
    settings.TELEGRAM_WEBHOOK_SECRET = ""
    with mock.patch("integrations.views.process_telegram_update.delay") as delay:
        response = APIClient().post(
            "/api/v1/integrations/telegram/webhook",
            {"update_id": 1},
            format="json",
            HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN="",
        )
    assert response.status_code == 403
    delay.assert_not_called()


def test_webhook_correct_secret_but_missing_bot_token_is_403_and_does_nothing(settings):
    """Proves the round-4 P2 fix: a deployment isn't actually configured
    for Telegram until BOTH the secret and the bot token are set -- an
    unset bot token must fail closed the same as an unset/wrong secret,
    not accept traffic and let /link consume a code before the reply
    attempt fails against an invalid Bot API URL."""
    settings.TELEGRAM_BOT_TOKEN = ""
    with mock.patch("integrations.views.process_telegram_update.delay") as delay:
        response = APIClient().post(
            "/api/v1/integrations/telegram/webhook",
            {"update_id": 1},
            format="json",
            HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN="test-secret",
        )
    assert response.status_code == 403
    delay.assert_not_called()


def test_webhook_correct_secret_enqueues_and_returns_200_without_running_relay_inline():
    payload = {"update_id": 1, "message": {"chat": {"id": 1, "type": "private"}, "text": "hi"}}
    with mock.patch("integrations.views.process_telegram_update.delay") as delay:
        response = APIClient().post(
            "/api/v1/integrations/telegram/webhook",
            payload,
            format="json",
            HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN="test-secret",
        )
    assert response.status_code == 200
    delay.assert_called_once_with(payload)


def test_webhook_accepts_a_vault_only_token(settings):
    """Reviewer minor 1: with no env token, an enabled Telegram account's
    vault token is enough; with neither, the view still fails closed."""
    from cryptography.fernet import Fernet

    from connectors.credentials import create_credential
    from core.channels import CHANNEL_WEB

    settings.TELEGRAM_BOT_TOKEN = ""
    settings.FRIDAY_CREDENTIAL_KEY = Fernet.generate_key().decode()
    owner = register_user(email="vault@test.dev", password=PASSWORD, name="Vault")
    owner.is_owner = True
    owner.save()
    workspace = Workspace.objects.get(owner=owner, type=Workspace.Type.PERSONAL)

    def post():
        with mock.patch("integrations.views.process_telegram_update.delay") as delay:
            response = APIClient().post(
                "/api/v1/integrations/telegram/webhook",
                {"update_id": 1},
                format="json",
                HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN="test-secret",
            )
        return response.status_code, delay.call_count

    assert post() == (403, 0)
    ChannelAccount.objects.create(
        workspace=workspace, kind="telegram", enabled=True, personal=True, pairing_mode="reply"
    )
    assert post() == (403, 0)
    create_credential(
        actor=owner,
        workspace=workspace,
        channel=CHANNEL_WEB,
        connector="channel_telegram",
        name="bot_token",
        kind="bearer",
        value="123:VAULT-ONLY",
    )
    assert post() == (200, 1)
