"""Phase 20 D6 (ADR-024 decision 6): `channel_send` to a paired **email**
peer. A new message (not a reply) built by `EmailAdapter.send_new`: one
recipient -- the paired address --, `Auto-Submitted: auto-generated`, no
In-Reply-To/References/Cc/Bcc/Reply-To, text/plain, the sanitised
single-line subject the owner saw on the card. Decided on the web only,
never retried, never inside an unattended run, capped per peer and per
account (the account cap counted under a lock on the account row), and a
claim that meets a peer locked by a reply in flight leaves the send
`pending` for the sweep. Only the fake SMTP server is reached."""

import dataclasses
import json
import threading
import time
import unicodedata
from email import message_from_bytes, policy

import pytest
from django.db import OperationalError, connection, transaction
from django.utils import timezone

from accounts.models import PersonalAccessToken, User
from accounts.services import register_user
from accounts.tests.node_voice_helpers import bearer, make_pat, mint_token, pair_node
from approvals.models import ApprovalRequest
from approvals.services import InvalidTransition, approve_request, create_request
from audit.models import AuditLog
from channels import send as channel_send
from channels import tasks
from channels.adapters.base import SendFailed
from channels.adapters.mail import EmailAdapter
from channels.email_config import clean_new_subject, masked
from channels.models import ChannelAccount, ChannelPeer, ChannelSend
from channels.tests.conftest import PASSWORD
from channels.tests.email_fakes import OWN_ADDRESS, PEER
from channels.tests.helpers import pair
from core.channels import CHANNEL_WEB
from tools import home_ports, registry
from workspaces.models import Workspace, WorkspaceMember

TEXT = "Merhaba, CANARY-BODY-4417 yarın 10:00 uygun mu?"
SUBJECT = "Toplantı CANARY-SUBJ-9902"
SECOND_PEER = "second@example.org"
Origin = ApprovalRequest.Origin
Status = ChannelSend.Status
REQUESTS = "/api/v1/approvals/requests"

pytestmark = pytest.mark.django_db


@pytest.fixture
def committed(django_capture_on_commit_callbacks):
    def run():
        return django_capture_on_commit_callbacks(execute=True)

    return run


@pytest.fixture
def mail_peer(email_account, email_adapter, owner):
    return pair(email_account, owner, external_id=PEER, display=masked(PEER))


@pytest.fixture
def no_dispatch(monkeypatch):
    """The broker publish lost: approval creates the row, nothing runs."""
    spec = registry.get_tool("channel_send")
    monkeypatch.setitem(
        registry._REGISTRY, "channel_send", dataclasses.replace(spec, dispatch=lambda _id: None)
    )
    return spec


def _arguments(peer_id, text=TEXT, subject=None):
    arguments = {"peer": str(peer_id), "text": text}
    if subject is not None:
        arguments["subject"] = subject
    return arguments


def _card(workspace, actor, peer_id, text=TEXT, subject=SUBJECT):
    return create_request(
        workspace=workspace,
        actor=actor,
        tool_name="channel_send",
        payload={"arguments": _arguments(peer_id, text, subject)},
        origin=Origin.HUMAN,
        channel=CHANNEL_WEB,
    )


def _approve(card, actor, committed):
    with committed():
        approve_request(approval_request=card, actor=actor, channel=CHANNEL_WEB)
    send = ChannelSend.objects.get(approval_request=card)
    send.refresh_from_db()
    return send


def _no_leak(*texts):
    canaries = ("CANARY", PEER, *texts)
    for row in AuditLog.objects.all():
        dumped = json.dumps(row.metadata, default=str)
        assert not any(canary in dumped for canary in canaries), row.action


# --- the card ---


def test_an_email_card_snapshots_the_subject_and_shows_it_never_the_address(
    owner, workspace, mail_peer
):
    card = _card(workspace, owner, mail_peer.pk)
    assert card.payload["kind"] == "email"
    assert card.payload["arguments"] == _arguments(mail_peer.pk, subject=SUBJECT)
    assert card.payload["arguments_sha256"] == channel_send.arguments_sha256(
        card.payload["arguments"]
    )
    summary = registry.get_tool("channel_send").describe_request(card)
    rows = {row["label"]: row["value"] for row in summary["rows"]}
    assert rows["Kanal"] == "email" and rows["Alıcı"] == masked(PEER)
    assert rows["Konu"] == SUBJECT and rows["Mesaj"] == TEXT
    assert [row["label"] for row in summary["rows"]] == [
        "Kanal",
        "Alıcı",
        "Hesap",
        "Konu",
        "Mesaj",
        "Uzunluk",
    ]
    # The address never reaches the dialog.
    assert PEER not in json.dumps(summary) and PEER not in json.dumps(card.payload)


def test_an_email_card_without_a_subject_gets_the_default(owner, workspace, mail_peer):
    for subject in (None, "", " \r\n\t "):
        card = _card(workspace, owner, mail_peer.pk, subject=subject)
        assert card.payload["arguments"]["subject"] == "Friday"


def test_the_subject_is_normalised_and_bounded(owner, workspace, mail_peer):
    card = _card(workspace, owner, mail_peer.pk, subject="  Hi\r\nBcc: evil@attacker.test x ")
    assert card.payload["arguments"]["subject"] == "HiBcc: evil@attacker.testx"
    # NFC: a decomposed "ü" is stored composed.
    card = _card(workspace, owner, mail_peer.pk, subject="Günaydın")
    assert card.payload["arguments"]["subject"] == "Günaydın"
    # 120 characters after normalisation fit; control characters do not count.
    assert _card(workspace, owner, mail_peer.pk, subject="s" * 120 + "\x07\x1b")
    with pytest.raises(InvalidTransition, match="subject"):
        _card(workspace, owner, mail_peer.pk, subject="s" * 121)
    with pytest.raises(InvalidTransition, match="subject"):
        _card(workspace, owner, mail_peer.pk, subject="s" * 1001)


def test_clean_new_subject():
    assert clean_new_subject("a\r\nb\tc d​e") == "abcde"
    assert clean_new_subject("  many   spaces  ") == "many spaces"
    assert clean_new_subject(None) == ""


ADVERSARIAL_SUBJECTS = [
    "e​́",  # a removed format char between a base and its mark
    "e\x07́x",  # a removed control char in the same place
    "A‍̊​́",  # several marks split by removed chars
    "́​e",  # a leading mark
    "e ́",  # a mark after a kept space
    "ᄀ​ᅡ",  # Hangul jamo composing only after the removal
    "  a ̈ \t​ b\r\ņc  ",
    "﻿ÅÅ",  # BOM, A + ring, the Angstrom sign
]


@pytest.mark.parametrize("value", ADVERSARIAL_SUBJECTS)
def test_clean_new_subject_is_idempotent(value):
    cleaned = clean_new_subject(value)
    assert clean_new_subject(cleaned) == cleaned
    assert unicodedata.is_normalized("NFC", cleaned)


def test_a_subject_composing_only_after_cleaning_is_sent_not_snapshot_changed(
    owner, workspace, mail_peer, smtp, committed
):
    """Review minor 1: NFC ran before the removal, so `e U+200B U+0301`
    was stored decomposed and the re-check at execution failed it."""
    card = _card(workspace, owner, mail_peer.pk, subject="Caf" + "e​́")
    assert card.payload["arguments"]["subject"] == "Café"
    send = _approve(card, owner, committed)
    assert (send.status, send.error_code) == (Status.SUCCEEDED, "")
    assert smtp.sent[0][0]["Subject"] == "Café"


@pytest.mark.parametrize("subject", ["=?utf-8?b?SGFja2Vk?=", "Hi =?UTF-8?Q?x?= there", "a=​?b"])
def test_an_encoded_word_subject_is_refused(owner, workspace, mail_peer, subject):
    """Review minor 2: a literal RFC 2047 encoded-word would be decoded by
    the recipient's client into a subject other than the approved one."""
    with pytest.raises(InvalidTransition, match="subject_encoded_word"):
        _card(workspace, owner, mail_peer.pk, subject=subject)
    assert not ApprovalRequest.objects.exists()


def test_a_forged_encoded_word_snapshot_is_never_sent(owner, workspace, mail_peer, smtp, committed):
    arguments = _arguments(mail_peer.pk, subject="=?utf-8?b?SGFja2Vk?=")
    card = ApprovalRequest.objects.create(
        workspace=workspace,
        tool_name="channel_send",
        requested_by=owner,
        payload={
            "tool": "channel_send",
            "arguments": arguments,
            "arguments_sha256": channel_send.arguments_sha256(arguments),
            "peer_id": str(mail_peer.pk),
            "account_id": str(mail_peer.account_id),
            "kind": "email",
        },
    )
    send = _approve(card, owner, committed)
    assert (send.status, send.error_code) == (Status.FAILED, "snapshot_changed")
    assert smtp.sent == []


def test_send_new_neutralises_an_encoded_word_itself(email_account, smtp):
    EmailAdapter(smtp_factory=smtp.factory).send_new(
        email_account, PEER, "x", subject="=?utf-8?b?SGFja2Vk?="
    )
    ((message, _f, _t),) = smtp.sent
    raw = message.as_bytes(policy=policy.SMTP)
    parsed = message_from_bytes(raw, policy=policy.default)
    assert "=?" not in parsed["Subject"] and b"=?utf-8?b?SGFja2Vk" not in raw


@pytest.mark.parametrize("kind", ["telegram", "discord", "slack", "signal"])
def test_a_subject_is_refused_for_every_other_kind(owner, workspace, make_account, adapters, kind):
    peer = pair(make_account(kind=kind), owner, external_id=f"{kind}-1")
    with pytest.raises(InvalidTransition, match="subject_not_supported"):
        _card(workspace, owner, peer.pk, subject="Hello")
    # An empty subject is no subject: the arguments stay peer + text.
    card = _card(workspace, owner, peer.pk, subject="")
    assert card.payload["arguments"] == _arguments(peer.pk)
    assert "Konu" not in {row["label"] for row in card.payload["display"]["rows"]}


def test_another_workspaces_email_peer_is_refused_on_the_card(
    owner, workspace, stranger, stranger_workspace, email_adapter
):
    account = ChannelAccount.objects.create(
        workspace=stranger_workspace, kind="email", enabled=True, pairing_mode="silent"
    )
    theirs = pair(account, stranger, external_id=SECOND_PEER)
    with pytest.raises(InvalidTransition, match="peer_unavailable"):
        _card(workspace, owner, theirs.pk)
    assert not ApprovalRequest.objects.exists()


def test_the_router_sees_email_contacts_and_the_description_names_email(
    owner, workspace, mail_peer
):
    rows = home_ports.draft_vocabulary("channel_send", workspace=workspace, actor=owner)
    assert rows == [{"peer": str(mail_peer.pk), "kind": "email", "display": masked(PEER)}]
    assert "e-mail" in channel_send.DESCRIPTION and "subject" in channel_send.DESCRIPTION


# --- the send ---


def test_approval_sends_one_new_message_to_the_paired_address_only(
    owner, workspace, mail_peer, smtp, committed, caplog
):
    caplog.set_level("DEBUG")
    send = _approve(_card(workspace, owner, mail_peer.pk), owner, committed)
    assert (send.status, send.error_code) == (Status.SUCCEEDED, "")
    (conn,) = smtp.connections
    assert (conn.host, conn.port, conn.security) == ("smtp.mine.dev", 465, "ssl")
    ((message, from_addr, to_addrs),) = conn.sent
    assert from_addr == OWN_ADDRESS and to_addrs == [PEER]
    raw = message.as_bytes(policy=policy.SMTP)
    parsed = message_from_bytes(raw, policy=policy.default)
    assert {name.lower() for name in parsed.keys()} == {
        "from",
        "to",
        "subject",
        "auto-submitted",
        "date",
        "message-id",
        "content-type",
        "content-transfer-encoding",
        "mime-version",
    }
    assert parsed["From"] == OWN_ADDRESS and parsed["To"] == PEER
    assert parsed["Subject"] == SUBJECT
    assert parsed["Auto-Submitted"] == "auto-generated"
    for absent in ("In-Reply-To", "References", "Cc", "Bcc", "Reply-To"):
        assert parsed[absent] is None
    assert parsed["Message-ID"].endswith("@mine.dev>") and parsed["Date"]
    assert not parsed.is_multipart() and parsed.get_content_type() == "text/plain"
    assert parsed.get_content().strip() == TEXT
    log = AuditLog.objects.get(action="channel.send")
    assert log.metadata["kind"] == "email" and log.metadata["outcome"] == "succeeded"
    _no_leak(TEXT, SUBJECT)
    assert TEXT not in caplog.text and SUBJECT not in caplog.text and PEER not in caplog.text
    # Never re-sent.
    assert tasks.run_channel_send(str(send.pk)) is None
    assert len(smtp.sent) == 1


def test_a_header_injection_through_the_subject_adds_no_header(
    owner, workspace, mail_peer, smtp, committed
):
    card = _card(workspace, owner, mail_peer.pk, subject="Hi\r\nBcc: evil@attacker.test\nX-A: 1")
    _approve(card, owner, committed)
    ((message, _from, to_addrs),) = smtp.sent
    parsed = message_from_bytes(message.as_bytes(policy=policy.SMTP), policy=policy.default)
    assert parsed["Bcc"] is None and parsed["X-A"] is None
    assert "\n" not in parsed["Subject"] and to_addrs == [PEER]


def test_send_new_refuses_the_accounts_own_address_and_unclean_targets(email_account, smtp):
    adapter = EmailAdapter(smtp_factory=smtp.factory)
    for target in (OWN_ADDRESS, OWN_ADDRESS.upper(), f"{PEER}, evil@attacker.test", "nobody"):
        with pytest.raises(SendFailed) as failed:
            adapter.send_new(email_account, target, "x", subject="s")
        assert failed.value.code == "refused"
    assert smtp.connections == []
    # `send` (no reply context, no card) stays refused for every other caller.
    with pytest.raises(SendFailed, match="reply_only"):
        adapter.send(email_account, PEER, "x")


def test_send_new_bounds_and_defaults_the_subject_itself(email_account, smtp):
    adapter = EmailAdapter(smtp_factory=smtp.factory)
    adapter.send_new(email_account, PEER, "x", subject="\r\n")
    adapter.send_new(email_account, PEER, "x", subject="y" * 500)
    first, second = (message for message, _f, _t in smtp.sent)
    assert first["Subject"] == "Friday" and second["Subject"] == "y" * 120


def test_an_smtp_failure_is_a_closed_code_and_never_retried(
    owner, workspace, mail_peer, smtp, committed, caplog
):
    smtp.auth_ok = False
    send = _approve(_card(workspace, owner, mail_peer.pk), owner, committed)
    assert (send.status, send.error_code) == (Status.FAILED, "auth_failed")
    assert len(smtp.connections) == 1
    assert tasks.run_channel_send(str(send.pk)) is None
    assert tasks.sweep_channel_sends() == {"redispatched": 0, "lost": 0}
    assert len(smtp.connections) == 1
    _no_leak(TEXT, SUBJECT)
    assert TEXT not in caplog.text and SUBJECT not in caplog.text


def test_an_email_adapter_without_send_new_ends_no_adapter(
    owner, workspace, email_account, adapters, committed
):
    """A registered email adapter that cannot start a message (here the
    in-memory fake) never falls back to `send`."""
    peer = pair(email_account, owner, external_id=PEER)
    send = _approve(_card(workspace, owner, peer.pk), owner, committed)
    assert (send.status, send.error_code) == (Status.FAILED, "no_adapter")
    assert adapters["email"].sent == []


def test_a_forged_snapshot_subject_is_never_sent(
    owner, workspace, make_account, adapters, mail_peer, smtp, committed
):
    def forged(peer, arguments):
        return ApprovalRequest.objects.create(
            workspace=workspace,
            tool_name="channel_send",
            requested_by=owner,
            payload={
                "tool": "channel_send",
                "arguments": arguments,
                "arguments_sha256": channel_send.arguments_sha256(arguments),
                "peer_id": str(peer.pk),
                "account_id": str(peer.account_id),
                "kind": peer.account.kind,
            },
        )

    no_subject = forged(mail_peer, _arguments(mail_peer.pk))
    injected = forged(mail_peer, _arguments(mail_peer.pk, subject="a\r\nBcc: x@y.test"))
    telegram = pair(make_account(), owner, external_id="tg-1")
    on_telegram = forged(telegram, _arguments(telegram.pk, subject="Hello"))
    for card in (no_subject, injected, on_telegram):
        send = _approve(card, owner, committed)
        assert (send.status, send.error_code) == (Status.FAILED, "snapshot_changed")
    assert smtp.sent == [] and adapters["telegram"].sent == []


# --- the caps ---


def test_the_per_peer_cap_holds_for_email(owner, workspace, mail_peer, smtp, committed, settings):
    settings.CHANNEL_SEND_PER_PEER_PER_DAY = 1
    first, late = _card(workspace, owner, mail_peer.pk), _card(workspace, owner, mail_peer.pk)
    assert _approve(first, owner, committed).status == Status.SUCCEEDED
    late_send = _approve(late, owner, committed)
    assert (late_send.status, late_send.error_code) == (Status.FAILED, "rate_limited")
    with pytest.raises(InvalidTransition, match="rate_limited"):
        _card(workspace, owner, mail_peer.pk)
    assert len(smtp.sent) == 1


def test_the_per_account_cap_holds_across_peers(
    owner, workspace, email_account, mail_peer, smtp, committed, settings
):
    settings.CHANNEL_EMAIL_SEND_PER_ACCOUNT_PER_DAY = 1
    second = pair(email_account, owner, external_id=SECOND_PEER)
    first_card, second_card = (
        _card(workspace, owner, mail_peer.pk),
        _card(workspace, owner, second.pk),
    )
    assert _approve(first_card, owner, committed).status == Status.SUCCEEDED
    late = _approve(second_card, owner, committed)
    assert (late.status, late.error_code) == (Status.FAILED, "rate_limited")
    with pytest.raises(InvalidTransition, match="rate_limited"):
        _card(workspace, owner, second.pk)
    assert [to for _m, _f, to in smtp.sent] == [[PEER]]
    # The window is 24 hours.
    ChannelSend.objects.filter(status=Status.SUCCEEDED).update(
        started_at=timezone.now() - timezone.timedelta(days=1, minutes=1)
    )
    assert _approve(_card(workspace, owner, second.pk), owner, committed).status == "succeeded"


def test_the_account_cap_never_counts_other_kinds(
    owner, workspace, make_account, adapters, mail_peer, smtp, committed, settings
):
    settings.CHANNEL_EMAIL_SEND_PER_ACCOUNT_PER_DAY = 1
    telegram = pair(make_account(), owner, external_id="tg-1")
    for _ in range(2):
        _approve(_card(workspace, owner, telegram.pk, subject=None), owner, committed)
    assert len(adapters["telegram"].sent) == 2
    assert _approve(_card(workspace, owner, mail_peer.pk), owner, committed).status == "succeeded"


# --- never inside an unattended run ---


def test_the_email_send_never_runs_inside_an_unattended_run(
    owner, workspace, mail_peer, smtp, committed, no_dispatch
):
    from core.unattended import UnattendedDenied, unattended_run

    send = _approve(_card(workspace, owner, mail_peer.pk), owner, committed)
    denials = []
    with (
        pytest.raises(UnattendedDenied),
        unattended_run(
            "run-1",
            allowed_purposes=frozenset(),
            on_denied=denials.append,
            allowed_effects=frozenset({("approval_request", "channel_send")}),
        ),
    ):
        tasks.run_channel_send(str(send.pk))
    send.refresh_from_db()
    assert send.status == Status.PENDING and smtp.connections == []
    assert [d.effect for d in denials] == ["external_send"]


# --- the claim's lock error (reviewer notes a and b) ---


def test_only_a_lock_error_is_swallowed_by_the_claim(monkeypatch):
    class LockNotAvailable(Exception):
        sqlstate = "55P03"

    def raising(cause):
        def claim(_send_id):
            try:
                raise cause
            except Exception as exc:
                raise OperationalError("lock") from exc

        return claim

    monkeypatch.setattr(channel_send, "_claim_locked", raising(LockNotAvailable()))
    assert channel_send._claim("x") is None
    monkeypatch.setattr(channel_send, "_claim_locked", raising(RuntimeError("other")))
    with pytest.raises(OperationalError):
        channel_send._claim("x")


# --- real Postgres, two connections ---


def _thread(target, errors):
    def run():
        try:
            target()
        except Exception as exc:  # pragma: no cover - surfaced via `errors`
            errors.append(exc)
        finally:
            connection.close()

    thread = threading.Thread(target=run)
    thread.start()
    return thread


@pytest.mark.django_db(transaction=True)
def test_two_peers_racing_the_account_cap_deliver_at_most_the_cap(
    owner, workspace, email_account, email_adapter, smtp, settings, no_dispatch
):
    settings.CHANNEL_EMAIL_SEND_PER_ACCOUNT_PER_DAY = 1
    peers = [
        pair(email_account, owner, external_id=PEER),
        pair(email_account, owner, external_id=SECOND_PEER),
    ]
    sends = []
    for peer in peers:
        card = _card(workspace, owner, peer.pk)
        approve_request(approval_request=card, actor=owner, channel=CHANNEL_WEB)
        sends.append(ChannelSend.objects.get(approval_request=card))
    barrier = threading.Barrier(2)
    errors = []

    def racer(send_id):
        def run():
            barrier.wait(timeout=5)
            tasks.run_channel_send(str(send_id))

        return run

    threads = [_thread(racer(send.pk), errors) for send in sends]
    for thread in threads:
        thread.join(timeout=20)
    assert not errors, errors
    assert len(smtp.sent) == 1
    outcomes = sorted(
        ChannelSend.objects.filter(pk__in=[s.pk for s in sends]).values_list("status", "error_code")
    )
    assert outcomes == [(Status.FAILED, "rate_limited"), (Status.SUCCEEDED, "")]


@pytest.mark.django_db(transaction=True)
def test_a_claim_meeting_a_reply_in_flight_stays_pending_and_the_sweep_sends_it_once(
    owner, workspace, email_account, email_adapter, smtp, monkeypatch, no_dispatch
):
    from channels import pipeline

    peer = pair(email_account, owner, external_id=PEER)
    card = _card(workspace, owner, peer.pk)
    approve_request(approval_request=card, actor=owner, channel=CHANNEL_WEB)
    send = ChannelSend.objects.get(approval_request=card)

    # A real email reply in flight: `pipeline._send` holds the peer's row
    # lock while its SMTP delivery is stuck in the (fake) server.
    in_smtp, finish_reply = threading.Event(), threading.Event()
    real_factory = email_adapter._smtp_factory

    def stalling_factory(*args, **kwargs):
        conn = real_factory(*args, **kwargs)
        deliver = conn.send_message

        def stalled(message, **kw):
            if message["Auto-Submitted"] == "auto-replied":
                in_smtp.set()
                assert finish_reply.wait(timeout=20)
            return deliver(message, **kw)

        conn.send_message = stalled
        return conn

    monkeypatch.setattr(email_adapter, "_smtp_factory", stalling_factory)
    errors, outcome = [], []

    def reply():
        outcome.append(
            pipeline._send(
                email_account,
                PEER,
                "reply text",
                kind_of_send="answer",
                reply_context={"in_reply_to": "", "subject": "Hi"},
            )
        )

    replier = _thread(reply, errors)
    try:
        assert in_smtp.wait(timeout=10)
        started = time.monotonic()
        assert tasks.run_channel_send(str(send.pk)) is None
        assert time.monotonic() - started < 5  # at once, not after the reply
        send.refresh_from_db()
        assert send.status == Status.PENDING and send.started_at is None
        assert not AuditLog.objects.filter(action="channel.send").exists()
        # The account row is not held: its other writers go on at once.
        with transaction.atomic():
            ChannelAccount.objects.select_for_update(nowait=True).get(pk=email_account.pk)
    finally:
        finish_reply.set()
        replier.join(timeout=20)
    assert not errors, errors
    assert outcome == ["sent"]
    assert [m["Auto-Submitted"] for m, _f, _t in smtp.sent] == ["auto-replied"]
    # The sweep re-publishes it once the dispatch window has passed.
    monkeypatch.setitem(registry._REGISTRY, "channel_send", no_dispatch)
    ChannelSend.objects.filter(pk=send.pk).update(
        created_at=timezone.now() - channel_send.PENDING_REDISPATCH_AFTER * 2
    )
    assert tasks.sweep_channel_sends() == {"redispatched": 1, "lost": 0}
    send.refresh_from_db()
    assert send.status == Status.SUCCEEDED
    assert tasks.sweep_channel_sends() == {"redispatched": 0, "lost": 0}
    assert [m["Auto-Submitted"] for m, _f, _t in smtp.sent] == ["auto-replied", "auto-generated"]


@pytest.mark.django_db(transaction=True)
def test_a_chat_send_waits_for_a_locked_peer_instead_of_the_sweep(
    owner, workspace, make_account, adapters, no_dispatch
):
    """Only the email peer lock is `nowait`: a Telegram send meeting a held
    peer row waits for it and is delivered by the same task."""
    peer = pair(make_account(), owner, external_id="tg-1")
    card = _card(workspace, owner, peer.pk, subject=None)
    approve_request(approval_request=card, actor=owner, channel=CHANNEL_WEB)
    send = ChannelSend.objects.get(approval_request=card)
    errors, locked = [], threading.Event()

    def hold():
        with transaction.atomic():
            ChannelPeer.objects.select_for_update().get(pk=peer.pk)
            locked.set()
            time.sleep(0.5)

    holder = _thread(hold, errors)
    assert locked.wait(timeout=5)
    started = time.monotonic()
    assert tasks.run_channel_send(str(send.pk)) == Status.SUCCEEDED
    assert time.monotonic() - started >= 0.3
    holder.join(timeout=20)
    assert not errors, errors
    assert len(adapters["telegram"].sent) == 1


# --- role x endpoint (CLAUDE.md rule 7): the approvals endpoints, email card ---


@pytest.fixture
def principals(owner, workspace, web_client):
    _, secret = pair_node(owner)
    voice = mint_token(secret)
    member = register_user(email="member@test.dev", password=PASSWORD, name="Member")
    WorkspaceMember.objects.create(
        workspace=workspace, user=member, role=WorkspaceMember.Role.MEMBER
    )
    firm_member = register_user(email="firm@test.dev", password=PASSWORD, name="Firm")
    firm = Workspace.objects.create(name="Acme", type=Workspace.Type.COMPANY, owner=owner)
    WorkspaceMember.objects.create(workspace=firm, user=owner, role=WorkspaceMember.Role.OWNER)
    WorkspaceMember.objects.create(
        workspace=firm, user=firm_member, role=WorkspaceMember.Role.MEMBER
    )

    def make(principal):
        from rest_framework.test import APIClient

        if principal == "owner-web":
            return web_client(owner)
        if principal.startswith("owner-pat-"):
            return bearer(make_pat(owner, workspace, principal.removeprefix("owner-pat-"))[0])
        if principal == "node-secret":
            return bearer(secret)
        if principal == "node-voice":
            return bearer(voice)
        if principal == "member":
            return web_client(member)
        if principal == "firm-member":
            return web_client(firm_member)
        if principal == "outsider":
            return web_client(
                register_user(email="outsider@test.dev", password=PASSWORD, name="Out")
            )
        if principal == "agent":
            return web_client(User.objects.create_user(email="agent@test.dev", is_agent=True))
        return APIClient()

    return make


# The shared approvals endpoints' codes, unchanged by this branch (Phase 16
# D7's matrix in `test_send.py`): only the owner's web session decides. A
# `cli` PAT may *propose* a card (201: a proposal is not a decision) but
# never decide it (403, web-only); the `openai`/`hook` PATs and the node
# voice token are refused by token kind (403), a node secret and an
# anonymous client are unauthenticated (401); a workspace member sees the
# owner's contact as unavailable (400) and may not decide (403); a user
# outside the workspace -- a firm member, an outsider, an agent -- gets 404.
# For every row but the owner's web session nothing is decided or sent.
MATRIX = [
    ("owner-web", {"create": 201, "approve": 200, "reject": 200}),
    ("owner-pat-" + PersonalAccessToken.Kind.CLI, {"create": 201, "approve": 403, "reject": 403}),
    (
        "owner-pat-" + PersonalAccessToken.Kind.OPENAI,
        {"create": 403, "approve": 403, "reject": 403},
    ),
    ("owner-pat-" + PersonalAccessToken.Kind.HOOK, {"create": 403, "approve": 403, "reject": 403}),
    ("node-secret", {"create": 401, "approve": 401, "reject": 401}),
    ("node-voice", {"create": 403, "approve": 403, "reject": 403}),
    ("member", {"create": 400, "approve": 403, "reject": 403}),
    ("firm-member", {"create": 404, "approve": 404, "reject": 404}),
    ("outsider", {"create": 404, "approve": 404, "reject": 404}),
    ("agent", {"create": 404, "approve": 404, "reject": 404}),
    ("anonymous", {"create": 401, "approve": 401, "reject": 401}),
]


@pytest.mark.parametrize(("principal", "expected"), MATRIX)
@pytest.mark.parametrize("endpoint", ["create", "approve", "reject"])
def test_role_matrix_for_an_email_card(
    owner, workspace, mail_peer, smtp, principals, committed, endpoint, principal, expected
):
    card = None if endpoint == "create" else _card(workspace, owner, mail_peer.pk)
    client = principals(principal)
    with committed():
        if endpoint == "create":
            response = client.post(
                REQUESTS,
                {
                    "workspace": str(workspace.id),
                    "tool_name": "channel_send",
                    "payload": {"arguments": _arguments(mail_peer.pk, subject=SUBJECT)},
                },
                format="json",
            )
        else:
            response = client.post(f"{REQUESTS}/{card.id}/{endpoint}", format="json")
    assert response.status_code == expected[endpoint], response.content
    ok = expected[endpoint] < 300
    if endpoint == "create":
        assert ApprovalRequest.objects.count() == (1 if ok else 0)
        assert smtp.sent == []
        return
    card.refresh_from_db()
    if not ok:
        assert card.status == ApprovalRequest.Status.PENDING
    assert len(smtp.sent) == (1 if ok and endpoint == "approve" else 0)
    if ok and endpoint == "approve":
        labels = {r["label"] for r in response.json()["display_summary"]["rows"]}
        assert labels >= {"Kanal", "Alıcı", "Konu", "Mesaj"}


def test_rejecting_an_email_card_sends_nothing(owner, workspace, mail_peer, smtp, web_client):
    card = _card(workspace, owner, mail_peer.pk)
    response = web_client(owner).post(f"{REQUESTS}/{card.id}/reject", format="json")
    assert response.status_code == 200
    assert not ChannelSend.objects.exists() and smtp.connections == []
