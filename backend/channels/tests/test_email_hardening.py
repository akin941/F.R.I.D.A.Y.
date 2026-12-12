"""Email channel review fixes (Phase 16 D6): public hosts only, pinned at
connect time; a refused FETCH holds the cursor; a mail that keeps failing
to store is skipped after five tries; database errors are never taken for
an unreadable mail; authserv-id case; per-request wrong pairing codes."""

import socket

import pytest
from django.db import DatabaseError

from audit.models import AuditLog
from channels import services
from channels.adapters.base import ChannelError, SendFailed
from channels.adapters.mail import MAX_STORE_FAILURES, EmailAdapter, auth_verdict, parse
from channels.email_config import STATE_LAST_UID
from channels.models import ChannelAccount, ChannelPeer, InboundMessage, PairingRequest
from channels.tests.email_fakes import PEER, SETTINGS, build_mail
from channels.tests.helpers import pair
from core.channels import CHANNEL_WEB

pytestmark = pytest.mark.django_db

BASE = "/api/v1/channels"


@pytest.fixture
def adapter(mailbox, smtp):
    return EmailAdapter(imap_factory=mailbox.factory, smtp_factory=smtp.factory)


@pytest.fixture
def baselined(adapter, email_account, mailbox, owner):
    pair(email_account, owner, external_id=PEER)
    mailbox.add(build_mail(message_id="<old@example.com>"))
    adapter.poll_once(email_account)
    return email_account


def _last_uid(account):
    account.refresh_from_db()
    return account.state[STATE_LAST_UID]


# --- 1: public hosts only ---


@pytest.mark.parametrize("host", ["127.0.0.1", "10.0.0.1", "169.254.169.254", "[::1]"])
def test_ip_literal_hosts_are_refused(make_account, owner, web_client, host):
    account = make_account("email")
    for field in ("imap_host", "smtp_host"):
        response = web_client(owner).patch(
            f"{BASE}/accounts/{account.pk}", {"email": {**SETTINGS, field: host}}, format="json"
        )
        assert response.status_code == 400, (field, host)
    account.refresh_from_db()
    assert account.state == {}


@pytest.mark.parametrize("ip", ["10.1.2.3", "127.0.0.1", "169.254.169.254", "192.168.1.5", "::1"])
def test_a_name_resolving_private_is_refused(make_account, owner, web_client, fake_dns, ip):
    fake_dns["imap.mine.dev"] = ip
    account = make_account("email")
    response = web_client(owner).patch(
        f"{BASE}/accounts/{account.pk}", {"email": SETTINGS}, format="json"
    )
    assert response.status_code == 400
    assert "imap_host" in response.json()["detail"]
    account.refresh_from_db()
    assert account.state == {}


def test_a_public_name_is_accepted(make_account, owner, web_client):
    account = make_account("email")
    response = web_client(owner).patch(
        f"{BASE}/accounts/{account.pk}", {"email": SETTINGS}, format="json"
    )
    assert response.status_code == 200, response.content


def test_connect_time_resolution_refuses_a_rebound_name(email_account, settings, fake_dns):
    """The name resolved public when saved and private now: no socket."""
    settings.CHANNELS_BLOCK_NETWORK = False
    fake_dns["imap.mine.dev"] = "127.0.0.1"
    with pytest.raises(ChannelError) as raised:
        EmailAdapter().poll_once(email_account)
    assert raised.value.code == "private_address"


def test_a_rebound_smtp_host_surfaces_the_guard_code(email_account, settings, fake_dns):
    """Closeout: the SMTP factory's host-guard refusal keeps its own code
    instead of the generic `refused`."""
    settings.CHANNELS_BLOCK_NETWORK = False
    fake_dns["smtp.mine.dev"] = "10.0.0.7"
    with pytest.raises(SendFailed) as failed:
        EmailAdapter().send_reply(email_account, PEER, "hi", in_reply_to="", subject="x")
    assert failed.value.code == "private_address"


def test_the_default_factories_dial_the_pinned_address(email_account, settings, monkeypatch):
    settings.CHANNELS_BLOCK_NETWORK = False
    dialled = []

    def fake_connect(address, timeout=None, source_address=None):
        dialled.append(address)
        raise ConnectionRefusedError("no")

    monkeypatch.setattr(socket, "create_connection", fake_connect)
    with pytest.raises(ChannelError) as raised:
        EmailAdapter().poll_once(email_account)
    assert raised.value.code == "network"
    assert dialled == [("93.184.216.34", 993)]


# --- 3: a refused FETCH holds the cursor ---


def test_a_refused_fetch_holds_the_cursor(adapter, baselined, mailbox):
    mailbox.add(build_mail(message_id="<a@example.com>"))
    mailbox.fetch_ok = False
    with pytest.raises(ChannelError) as raised:
        adapter.poll_once(baselined)
    assert raised.value.code == "bad_response"
    assert _last_uid(baselined) == 1


def test_an_expunged_mail_is_skipped(adapter, baselined, mailbox, monkeypatch):
    uid = mailbox.add(build_mail(message_id="<gone@example.com>"))
    del mailbox.messages[uid]  # OK answer, no data
    mailbox.messages[uid + 1] = build_mail(message_id="<next@example.com>")
    adapter.poll_once(baselined)
    assert _last_uid(baselined) == uid + 1


# --- 2: a mail that keeps failing to store ---


def test_a_poison_mail_is_skipped_after_five_failures(adapter, baselined, mailbox, monkeypatch):
    mailbox.add(build_mail(message_id="<poison@example.com>"))

    def broken(account, envelope):
        raise RuntimeError("always fails")

    monkeypatch.setattr("channels.ingest.accept_envelope", broken)
    for _ in range(MAX_STORE_FAILURES - 1):
        with pytest.raises(ChannelError):
            adapter.poll_once(baselined)
        assert _last_uid(baselined) == 1  # transient: held
    assert not AuditLog.objects.filter(action="channel.inbound.skipped").exists()
    assert adapter.poll_once(baselined) == 1
    assert _last_uid(baselined) == 2
    row = AuditLog.objects.get(action="channel.inbound.skipped")
    assert row.metadata == {"kind": "email", "reason": "store_failed", "failures": 5}
    assert "email_fail_uid" in baselined.state and baselined.state["email_fail_count"] == 0


def test_a_success_resets_the_failure_count(
    adapter, baselined, mailbox, monkeypatch, django_capture_on_commit_callbacks
):
    from channels import ingest

    mailbox.add(build_mail(message_id="<flaky@example.com>"))
    real = ingest.accept_envelope
    calls = {"n": 0}

    def flaky(account, envelope):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("once")
        return real(account, envelope)

    monkeypatch.setattr("channels.ingest.accept_envelope", flaky)
    with pytest.raises(ChannelError):
        adapter.poll_once(baselined)
    with django_capture_on_commit_callbacks():
        adapter.poll_once(baselined)
    assert InboundMessage.objects.count() == 1 and _last_uid(baselined) == 2
    assert baselined.state["email_fail_count"] == 0


# --- 7: a database error is not an unreadable mail ---


def test_a_db_error_while_screening_holds_the_cursor(adapter, baselined, mailbox, monkeypatch):
    mailbox.add(build_mail(message_id="<a@example.com>"))

    def db_down(*args, **kwargs):
        raise DatabaseError("connection lost")

    monkeypatch.setattr(adapter, "screen", db_down)
    with pytest.raises(ChannelError):
        adapter.poll_once(baselined)
    assert _last_uid(baselined) == 1


# --- 5: authserv-id case ---


def test_authserv_id_is_compared_case_insensitively():
    message = parse(build_mail(auth="MX.Google.COM; dkim=pass header.d=example.com"))
    assert auth_verdict(message, "example.com", "mx.google.com") == "pass"
    assert auth_verdict(message, "example.com", "MX.GOOGLE.com") == "pass"


# --- 4: wrong pairing codes count per request, codeless mail not at all ---


def _start(owner, account, address=PEER):
    return services.start_email_pairing(
        actor=owner, channel=CHANNEL_WEB, account_id=account.pk, address=address
    )


def _pairing_poll(adapter, account, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        adapter.poll_once(account)


@pytest.fixture
def pairing_account(adapter, email_account, mailbox):
    mailbox.add(build_mail(message_id="<old@example.com>"))
    adapter.poll_once(email_account)
    return email_account


def test_a_codeless_mail_is_no_attempt(
    adapter, pairing_account, mailbox, owner, llm, django_capture_on_commit_callbacks
):
    request, code = _start(owner, pairing_account)
    for n in range(7):
        mailbox.add(build_mail(subject="hello", body="no code here", message_id=f"<c{n}@x.dev>"))
    _pairing_poll(adapter, pairing_account, django_capture_on_commit_callbacks)
    request.refresh_from_db()
    assert request.failed_attempts == 0 and request.status == "pending"
    mailbox.add(build_mail(subject=code, message_id="<right@x.dev>"))
    _pairing_poll(adapter, pairing_account, django_capture_on_commit_callbacks)
    assert ChannelPeer.objects.filter(external_id=PEER).exists()


def test_five_wrong_codes_expire_that_request_only(
    adapter, pairing_account, mailbox, owner, llm, django_capture_on_commit_callbacks
):
    request, code = _start(owner, pairing_account)
    other, _ = _start(owner, pairing_account, address="second@example.com")
    for n in range(5):
        mailbox.add(build_mail(subject="AAAA-AAAA", message_id=f"<w{n}@x.dev>"))
    _pairing_poll(adapter, pairing_account, django_capture_on_commit_callbacks)
    request.refresh_from_db()
    other.refresh_from_db()
    assert request.status == PairingRequest.Status.EXPIRED and request.failed_attempts == 5
    assert other.status == PairingRequest.Status.PENDING
    assert ChannelAccount.objects.get(pk=pairing_account.pk).pairing_locked_until is None
    # The right code after expiry pairs nothing (the mail is no longer read).
    mailbox.add(build_mail(subject=code, message_id="<late@x.dev>"))
    _pairing_poll(adapter, pairing_account, django_capture_on_commit_callbacks)
    assert not ChannelPeer.objects.exists()
    # The owner simply starts again.
    _new, new_code = _start(owner, pairing_account)
    mailbox.add(build_mail(subject=new_code, message_id="<again@x.dev>"))
    _pairing_poll(adapter, pairing_account, django_capture_on_commit_callbacks)
    assert ChannelPeer.objects.filter(external_id=PEER).exists()
