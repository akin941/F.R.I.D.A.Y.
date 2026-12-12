"""Phase 16 D3 data migration: every LinkedTelegramChat becomes a
ChannelPeer on a ChannelAccount(kind=telegram, personal, reply);
idempotent; company-workspace links are left alone; the reverse is a no-op."""

from importlib import import_module

import pytest
from django.apps import apps

from accounts.services import register_user
from assistant.models import Conversation
from channels.models import ChannelAccount, ChannelPeer
from integrations.models import LinkedTelegramChat
from workspaces.models import Workspace, WorkspaceMember

pytestmark = pytest.mark.django_db

migration = import_module("integrations.migrations.0003_linked_chats_to_channel_peers")


def _link(user, workspace, chat_id):
    conversation = Conversation.objects.create(workspace=workspace, created_by=user)
    return LinkedTelegramChat.objects.create(
        workspace=workspace, user=user, chat_id=chat_id, conversation=conversation
    )


@pytest.fixture
def owner():
    return register_user(email="owner@test.dev", password="Str0ngDevPass!42", name="Owner")


@pytest.fixture
def workspace(owner):
    return Workspace.objects.get(owner=owner, type=Workspace.Type.PERSONAL)


def test_each_link_becomes_a_peer_on_a_personal_reply_account(owner, workspace):
    link = _link(owner, workspace, "4242")
    migration.links_to_peers(apps, None)

    account = ChannelAccount.objects.get(workspace=workspace, kind="telegram")
    assert account.enabled and account.personal and account.pairing_mode == "reply"
    peer = ChannelPeer.objects.get(account=account)
    assert peer.external_id == "4242"
    assert peer.user == owner and peer.workspace == workspace
    assert peer.conversation_id == link.conversation_id
    assert peer.paired_at == link.created_at and peer.revoked_at is None


def test_running_it_again_creates_nothing(owner, workspace):
    _link(owner, workspace, "4242")
    migration.links_to_peers(apps, None)
    migration.links_to_peers(apps, None)
    assert ChannelAccount.objects.count() == 1
    assert ChannelPeer.objects.count() == 1


def test_an_existing_account_keeps_the_owners_settings(owner, workspace):
    ChannelAccount.objects.create(
        workspace=workspace, kind="telegram", enabled=False, personal=False, pairing_mode="silent"
    )
    _link(owner, workspace, "4242")
    migration.links_to_peers(apps, None)
    account = ChannelAccount.objects.get()
    assert (account.enabled, account.personal, account.pairing_mode) == (False, False, "silent")
    assert ChannelPeer.objects.filter(account=account, external_id="4242").exists()


def test_a_company_workspace_link_is_left_alone(owner):
    company = Workspace.objects.create(name="Acme", type=Workspace.Type.COMPANY, owner=owner)
    WorkspaceMember.objects.create(workspace=company, user=owner, role=WorkspaceMember.Role.OWNER)
    _link(owner, company, "777")
    migration.links_to_peers(apps, None)
    assert not ChannelAccount.objects.exists()
    assert not ChannelPeer.objects.exists()
    assert LinkedTelegramChat.objects.count() == 1


def test_the_reverse_is_a_noop():
    (operation,) = migration.Migration.operations
    assert operation.reverse_code is not None and operation.reversible
