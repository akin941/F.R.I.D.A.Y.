"""Sender pairing (Phase 16 D2): one pending request per sender, the
10-request cap, constant-time code check, the 5-wrong-codes lock, the
approved peer and its conversation, deny, expiry."""

from datetime import timedelta
from unittest import mock

import pytest
from django.utils import timezone

from assistant.models import Conversation
from audit.models import AuditLog
from channels import pairing, services, tasks
from channels.models import ChannelPeer, PairingRequest
from channels.tests.conftest import envelope
from core.channels import CHANNEL_WEB

pytestmark = pytest.mark.django_db


def _request(deliver, account, external_id="peer-1", **extra):
    deliver(account, envelope(external_id=external_id, message_id=f"m-{external_id}", **extra))
    return PairingRequest.objects.get(external_id=external_id, status="pending")


def _code_from_notice(adapter, external_id="peer-1"):
    notice = adapter.texts_to(external_id)[-1]
    return notice.split("Pairing code ")[1].split(" ")[0]


def test_codes_use_an_unambiguous_alphabet():
    for _ in range(50):
        code = pairing.new_code()
        assert len(code) == 8 and set(code) <= set(pairing.CODE_ALPHABET)
    assert not set("01OIL") & set(pairing.CODE_ALPHABET)
    assert pairing.normalize_code(" abcd-efgh ") == "ABCDEFGH"
    assert pairing.code_matches("abcd-efgh", pairing.hash_code("ABCDEFGH"))


def test_approving_with_the_senders_code_pairs_and_opens_a_private_conversation(
    make_account, owner, deliver, adapters
):
    account = make_account("telegram")
    request = _request(deliver, account, display="Ayşe‮\x00")
    code = _code_from_notice(adapters["telegram"])
    assert request.code_hash != code and request.code_display == ""
    peer = services.approve_pairing(
        actor=owner, channel=CHANNEL_WEB, request_id=request.pk, code=code.lower()
    )
    assert isinstance(peer, ChannelPeer) and peer.external_id == "peer-1"
    assert peer.display == "Ayşe"  # format/control characters dropped
    conversation = Conversation.objects.get(pk=peer.conversation_id)
    assert conversation.private  # account not personal
    assert conversation.opened_via == "telegram"
    request.refresh_from_db()
    assert request.status == PairingRequest.Status.APPROVED
    assert AuditLog.objects.filter(action="channel.pairing.approved").exists()


def test_a_personal_account_opens_a_normal_conversation(make_account, owner, deliver, adapters):
    account = make_account("telegram", personal=True)
    request = _request(deliver, account)
    peer = services.approve_pairing(
        actor=owner,
        channel=CHANNEL_WEB,
        request_id=request.pk,
        code=_code_from_notice(adapters["telegram"]),
    )
    assert not Conversation.objects.get(pk=peer.conversation_id).private


def test_silent_mode_approval_uses_the_code_shown_on_the_web(
    make_account, owner, deliver, adapters
):
    account = make_account("signal")
    request = _request(deliver, account)
    peer = services.approve_pairing(
        actor=owner, channel=CHANNEL_WEB, request_id=request.pk, code=request.code_display
    )
    assert peer is not None
    request.refresh_from_db()
    assert request.code_display == ""


def test_five_wrong_codes_lock_the_account_for_an_hour(make_account, owner, deliver, adapters):
    account = make_account("telegram")
    request = _request(deliver, account)
    for _ in range(pairing.MAX_WRONG_CODES - 1):
        with pytest.raises(services.PairingCodeMismatch):
            services.approve_pairing(
                actor=owner, channel=CHANNEL_WEB, request_id=request.pk, code="AAAA-AAAA"
            )
    with pytest.raises(services.PairingLocked):
        services.approve_pairing(
            actor=owner, channel=CHANNEL_WEB, request_id=request.pk, code="AAAA-AAAA"
        )
    account.refresh_from_db()
    assert account.pairing_locked_until > timezone.now() + timedelta(minutes=59)
    # Even the right code waits out the lock.
    with pytest.raises(services.PairingLocked):
        services.approve_pairing(
            actor=owner,
            channel=CHANNEL_WEB,
            request_id=request.pk,
            code=_code_from_notice(adapters["telegram"]),
        )
    assert AuditLog.objects.filter(action="channel.pairing.locked").count() == 1
    assert AuditLog.objects.filter(action="channel.pairing.code_rejected").count() == 5
    assert not ChannelPeer.objects.exists()


def test_the_code_is_compared_in_constant_time(make_account, owner, deliver, adapters):
    account = make_account("telegram")
    request = _request(deliver, account)
    with mock.patch("channels.pairing.hmac.compare_digest", return_value=False) as compare:
        with pytest.raises(services.PairingCodeMismatch):
            services.approve_pairing(
                actor=owner, channel=CHANNEL_WEB, request_id=request.pk, code="whatever"
            )
    compare.assert_called_once()


def test_the_eleventh_request_replaces_the_oldest(make_account, deliver, adapters):
    account = make_account("discord")
    for i in range(pairing.MAX_PENDING_PER_ACCOUNT + 1):
        _request(deliver, account, external_id=f"s{i}")
    pending = PairingRequest.objects.filter(status="pending")
    assert pending.count() == pairing.MAX_PENDING_PER_ACCOUNT
    assert not pending.filter(external_id="s0").exists()
    assert PairingRequest.objects.get(external_id="s0").status == "expired"
    assert AuditLog.objects.filter(action="channel.pairing.replaced").count() == 1


def test_a_new_request_only_after_the_old_one_expired(make_account, deliver, adapters):
    account = make_account("telegram")
    first = _request(deliver, account)
    PairingRequest.objects.filter(pk=first.pk).update(
        expires_at=timezone.now() - timedelta(seconds=1)
    )
    deliver(account, envelope(message_id="m-again"))
    first.refresh_from_db()
    assert first.status == "expired"
    assert PairingRequest.objects.filter(status="pending").count() == 1
    assert len(adapters["telegram"].sent) == 2


def test_an_expired_request_cannot_be_approved(make_account, owner, deliver, adapters):
    account = make_account("telegram")
    request = _request(deliver, account)
    code = _code_from_notice(adapters["telegram"])
    PairingRequest.objects.filter(pk=request.pk).update(
        expires_at=timezone.now() - timedelta(seconds=1)
    )
    with pytest.raises(services.PairingNotPending):
        services.approve_pairing(actor=owner, channel=CHANNEL_WEB, request_id=request.pk, code=code)
    request.refresh_from_db()
    assert request.status == "expired"


def test_deny_and_the_expiry_sweep(make_account, owner, deliver, adapters):
    account = make_account("telegram")
    denied = _request(deliver, account)
    services.deny_pairing(actor=owner, channel=CHANNEL_WEB, request_id=denied.pk)
    denied.refresh_from_db()
    assert denied.status == "denied"
    with pytest.raises(services.PairingNotPending):
        services.deny_pairing(actor=owner, channel=CHANNEL_WEB, request_id=denied.pk)
    # A denied sender may ask again (a new request), never be answered.
    stale = _request(deliver, account, external_id="peer-2")
    PairingRequest.objects.filter(pk=stale.pk).update(
        expires_at=timezone.now() - timedelta(seconds=1)
    )
    assert tasks.sweep_pairing_requests() == 1
    stale.refresh_from_db()
    assert stale.status == "expired"


def test_a_paired_sender_is_answered_after_approval(make_account, owner, deliver, adapters, llm):
    account = make_account("telegram")
    request = _request(deliver, account)
    services.approve_pairing(
        actor=owner,
        channel=CHANNEL_WEB,
        request_id=request.pk,
        code=_code_from_notice(adapters["telegram"]),
    )
    row = deliver(account, envelope(message_id="m-after"))
    row.refresh_from_db()
    assert row.outcome == "answered"


def test_revoking_keeps_the_conversation(make_account, owner, deliver, adapters):
    account = make_account("telegram")
    request = _request(deliver, account)
    peer = services.approve_pairing(
        actor=owner,
        channel=CHANNEL_WEB,
        request_id=request.pk,
        code=_code_from_notice(adapters["telegram"]),
    )
    services.revoke_peer(actor=owner, channel=CHANNEL_WEB, peer_id=peer.pk)
    services.revoke_peer(actor=owner, channel=CHANNEL_WEB, peer_id=peer.pk)
    peer.refresh_from_db()
    assert peer.revoked_at is not None
    assert Conversation.objects.filter(pk=peer.conversation_id).exists()
    assert AuditLog.objects.filter(action="channel.peer.revoked").count() == 1


def test_a_denied_sender_gets_silence_for_an_hour(make_account, owner, deliver, adapters):
    account = make_account("telegram")
    request = _request(deliver, account)
    services.deny_pairing(actor=owner, channel=CHANNEL_WEB, request_id=request.pk)
    row = deliver(account, envelope(message_id="m-retry"))
    row.refresh_from_db()
    assert row.outcome == "pairing"
    assert PairingRequest.objects.count() == 1
    assert len(adapters["telegram"].sent) == 1  # only the first notice


def test_the_sweep_clears_a_shown_code_past_its_hour(make_account, deliver, adapters):
    account = make_account("signal")
    request = _request(deliver, account)
    assert request.code_display
    PairingRequest.objects.filter(pk=request.pk).update(
        expires_at=timezone.now() - timedelta(seconds=1)
    )
    tasks.sweep_pairing_requests()
    request.refresh_from_db()
    assert request.status == "expired" and request.code_display == ""


def test_pairing_notices_are_capped_per_account(make_account, deliver, adapters, settings):
    settings.CHANNEL_PAIRING_NOTICES_PER_HOUR = 2
    account = make_account("telegram")
    for i in range(4):
        deliver(account, envelope(external_id=f"s{i}", message_id=f"m{i}"))
    assert PairingRequest.objects.filter(status="pending").count() == 4
    assert len(adapters["telegram"].sent) == 2
    suppressed = AuditLog.objects.filter(action="channel.pairing.notice_suppressed")
    assert suppressed.count() == 2
    assert all(set(r.metadata) == {"kind", "peer"} for r in suppressed)


def test_a_stranger_flood_never_spends_the_paired_peers_budget(
    make_account, owner, llm, deliver, adapters, settings
):
    from channels.tests.helpers import pair

    settings.CHANNEL_STRANGER_PER_HOUR = 1
    settings.CHANNEL_INBOUND_PER_HOUR = 1
    account = make_account("telegram")
    pair(account, owner, external_id="friend")
    first = deliver(account, envelope(external_id="s1", message_id="m1"))
    second = deliver(account, envelope(external_id="s2", message_id="m2"))
    friend = deliver(account, envelope(external_id="friend", message_id="m3"))
    for row in (first, second, friend):
        row.refresh_from_db()
    assert (first.outcome, second.outcome) == ("pairing", "rate_limited")
    assert friend.outcome == "answered"
    assert PairingRequest.objects.count() == 1


def test_a_replaced_sender_may_ask_again_a_denied_one_waits(make_account, owner, deliver, adapters):
    account = make_account("discord")
    for i in range(pairing.MAX_PENDING_PER_ACCOUNT + 1):
        _request(deliver, account, external_id=f"s{i}")
    assert PairingRequest.objects.get(external_id="s0").status == "expired"
    deliver(account, envelope(external_id="s0", message_id="m-s0-again"))
    assert PairingRequest.objects.filter(external_id="s0", status="pending").count() == 1

    denied = PairingRequest.objects.get(external_id="s5", status="pending")
    services.deny_pairing(actor=owner, channel=CHANNEL_WEB, request_id=denied.pk)
    deliver(account, envelope(external_id="s5", message_id="m-s5-again"))
    assert not PairingRequest.objects.filter(external_id="s5", status="pending").exists()
    PairingRequest.objects.filter(pk=denied.pk).update(
        decided_at=timezone.now() - pairing.PAIRING_TTL - timedelta(seconds=1)
    )
    deliver(account, envelope(external_id="s5", message_id="m-s5-later"))
    assert PairingRequest.objects.filter(external_id="s5", status="pending").count() == 1
