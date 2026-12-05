"""The email adapter (Phase 16 D6, N4) on a fake IMAP mailbox and a fake
SMTP server: TLS only, a read-only folder, the (UIDVALIDITY, UID) cursor
that never answers the backlog, the loop guard, unpaired silence, the
Authentication-Results check, dedupe, body extraction, replies only to the
paired address with safe headers, and closed error codes."""

import ssl
from email import message_from_bytes, policy

import pytest

from audit.models import AuditLog
from channels.adapters.base import ChannelError, SendFailed
from channels.adapters.mail import (
    BODY_MAX_CHARS,
    EmailAdapter,
    auth_verdict,
    body_excerpt,
    parse,
    reply_subject,
)
from channels.email_config import (
    STATE_AUTH_ABSENT,
    STATE_LAST_UID,
    STATE_SETTINGS,
    STATE_UIDVALIDITY,
    SettingsInvalid,
    clean_settings,
)
from channels.models import ChannelPeer, InboundMessage, PairingRequest
from channels.tests.email_fakes import (
    GOOD_AUTH,
    IMAP_PASSWORD,
    OWN_ADDRESS,
    PEER,
    SETTINGS,
    SMTP_PASSWORD,
    build_mail,
)
from channels.tests.helpers import pair

pytestmark = pytest.mark.django_db


@pytest.fixture
def adapter(mailbox, smtp):
    return EmailAdapter(imap_factory=mailbox.factory, smtp_factory=smtp.factory)


@pytest.fixture
def paired(email_account, owner):
    return pair(email_account, owner, external_id=PEER)


@pytest.fixture
def baselined(adapter, email_account, mailbox, paired):
    """An account whose cursor sits at the folder's end (one old mail)."""
    mailbox.add(build_mail(message_id="<old@example.com>"))
    assert adapter.poll_once(email_account) == 0
    return email_account


def _poll(adapter, account, django_capture_on_commit_callbacks, *, execute=False):
    with django_capture_on_commit_callbacks(execute=execute):
        return adapter.poll_once(account)


# --- the receive side ---


def test_the_first_poll_only_baselines_the_cursor(adapter, email_account, mailbox, paired):
    for n in range(3):
        mailbox.add(build_mail(message_id=f"<old{n}@example.com>"))
    assert adapter.poll_once(email_account) == 0
    email_account.refresh_from_db()
    assert email_account.state[STATE_UIDVALIDITY] == 7
    assert email_account.state[STATE_LAST_UID] == 3
    assert not InboundMessage.objects.exists()
    conn = mailbox.connections[0]
    assert conn.host == "imap.mine.dev" and conn.port == 993
    # TLS with certificate and host name checks; the folder read-only.
    assert isinstance(conn.ssl_context, ssl.SSLContext)
    assert conn.ssl_context.verify_mode == ssl.CERT_REQUIRED
    assert conn.ssl_context.check_hostname is True
    assert conn.selected == ('"Friday Inbox"', True)
    assert conn.logins == [("friday-user", IMAP_PASSWORD)]
    assert conn.logged_out


def test_new_mail_from_a_paired_peer_is_stored_then_the_cursor_moves(
    adapter, baselined, mailbox, django_capture_on_commit_callbacks
):
    uid = mailbox.add(
        build_mail(
            subject="Lunch?",
            body="Are you free at noon?",
            message_id="<new@example.com>",
            attachment=b"ATTACHMENT-CANARY",
        )
    )
    assert _poll(adapter, baselined, django_capture_on_commit_callbacks) == 1
    row = InboundMessage.objects.get()
    assert row.external_id == PEER and row.is_direct
    assert row.message_id == "<new@example.com>"
    assert row.subject == "Lunch?"
    assert row.text == "Are you free at noon?"
    assert "ATTACHMENT-CANARY" not in row.text
    assert row.display == "p…@example.com"
    baselined.refresh_from_db()
    assert baselined.state[STATE_LAST_UID] == uid
    assert baselined.state[STATE_AUTH_ABSENT] is False
    # Only BODY.PEEK (nothing is marked read), and only the head of the mail.
    assert all("BODY.PEEK[]<0." in spec for _, spec in mailbox.connections[-1].fetches)


@pytest.mark.parametrize(
    "headers",
    [
        [("Auto-Submitted", "auto-replied")],
        [("Auto-Submitted", "auto-generated; owner-email=x@example.com")],
        [("Precedence", "bulk")],
        [("Precedence", "List")],
        [("Precedence", "junk")],
        [("List-Id", "<news.example.com>")],
    ],
)
def test_the_loop_guard_drops_automated_and_list_mail(
    adapter, baselined, mailbox, headers, django_capture_on_commit_callbacks
):
    uid = mailbox.add(build_mail(headers=headers))
    assert _poll(adapter, baselined, django_capture_on_commit_callbacks) == 1
    assert not InboundMessage.objects.exists()
    baselined.refresh_from_db()
    assert baselined.state[STATE_LAST_UID] == uid  # dropped, and moved past


def test_auto_submitted_no_is_a_person(
    adapter, baselined, mailbox, django_capture_on_commit_callbacks
):
    mailbox.add(build_mail(headers=[("Auto-Submitted", "no")]))
    _poll(adapter, baselined, django_capture_on_commit_callbacks)
    assert InboundMessage.objects.count() == 1


def test_mail_from_the_accounts_own_address_is_dropped(
    adapter, email_account, owner, mailbox, django_capture_on_commit_callbacks
):
    pair(email_account, owner, external_id=OWN_ADDRESS)
    adapter.poll_once(email_account)
    mailbox.add(build_mail(sender=OWN_ADDRESS, auth=None))
    _poll(adapter, email_account, django_capture_on_commit_callbacks)
    assert not InboundMessage.objects.exists()


def test_unpaired_and_revoked_senders_are_dropped_silently(
    adapter, baselined, mailbox, paired, smtp, django_capture_on_commit_callbacks
):
    mailbox.add(build_mail(sender="stranger@example.com"))
    _poll(adapter, baselined, django_capture_on_commit_callbacks)
    assert not InboundMessage.objects.exists()
    assert not PairingRequest.objects.exists()
    ChannelPeer.objects.filter(pk=paired.pk).update(revoked_at=paired.paired_at)
    mailbox.add(build_mail(message_id="<after-revoke@example.com>"))
    _poll(adapter, baselined, django_capture_on_commit_callbacks)
    assert not InboundMessage.objects.exists()
    assert smtp.connections == []


def test_several_or_no_from_addresses_are_dropped(
    adapter, baselined, mailbox, django_capture_on_commit_callbacks
):
    raw = build_mail().replace(
        b"From: Peer Person <peer@example.com>", b"From: peer@example.com, other@example.com"
    )
    mailbox.add(raw)
    mailbox.add(build_mail().replace(b"From: Peer Person <peer@example.com>\n", b""))
    _poll(adapter, baselined, django_capture_on_commit_callbacks)
    assert not InboundMessage.objects.exists()


@pytest.mark.parametrize(
    "auth",
    [
        "mx.mine.dev; dkim=fail header.d=example.com; spf=softfail smtp.mailfrom=peer@example.com",
        "mx.mine.dev; dkim=pass header.d=evil.test; spf=pass smtp.mailfrom=x@evil.test",
        "mx.mine.dev; dkim=none; spf=none",
        "mx.mine.dev; dkim=pass header.d=com",
    ],
)
def test_n4_mail_without_an_aligned_pass_is_dropped_and_audited(
    adapter, baselined, mailbox, auth, django_capture_on_commit_callbacks
):
    mailbox.add(build_mail(auth=auth))
    _poll(adapter, baselined, django_capture_on_commit_callbacks)
    assert not InboundMessage.objects.exists()
    row = AuditLog.objects.get(action="channel.email.auth_failed")
    assert set(row.metadata) == {"kind", "peer"} and PEER not in str(row.metadata)


def test_n4_a_forged_lower_header_does_not_count(
    adapter, baselined, mailbox, django_capture_on_commit_callbacks
):
    """Only the receiving provider's (topmost) header is read: a pass the
    sender wrote further down changes nothing."""
    forged = build_mail(
        auth="mx.mine.dev; dkim=fail header.d=example.com",
        headers=[("Authentication-Results", "mx.mine.dev; dkim=pass header.d=example.com")],
    )
    assert auth_verdict(parse(forged), "example.com") == "fail"
    mailbox.add(forged)
    _poll(adapter, baselined, django_capture_on_commit_callbacks)
    assert not InboundMessage.objects.exists()


def test_n4_the_configured_authserv_id_picks_the_header(email_account):
    message = parse(
        build_mail(
            auth="attacker.test; dkim=pass header.d=example.com",
            headers=[("Authentication-Results", "mx.mine.dev; spf=pass smtp.mailfrom=example.com")],
        )
    )
    assert auth_verdict(message, "example.com", "mx.mine.dev") == "pass"
    assert auth_verdict(message, "example.com", "other.mine.dev") == "fail"


def test_n4_alignment_accepts_subdomains_and_spf(email_account):
    for auth in (
        "mx; dkim=pass (good) header.d=mail.example.com",
        "mx; spf=pass smtp.mailfrom=bounce@example.com",
        "mx; dkim=pass header.i=@example.com",
    ):
        assert auth_verdict(parse(build_mail(auth=auth)), "example.com") == "pass", auth


def test_n4_a_missing_header_is_accepted_and_flagged_for_preflight(
    adapter, baselined, mailbox, django_capture_on_commit_callbacks
):
    """The flag drives the `channels_email_auth` preflight row
    (ops/tests/test_preflight_channels.py; channels never imports ops)."""
    mailbox.add(build_mail(auth=None))
    _poll(adapter, baselined, django_capture_on_commit_callbacks)
    assert InboundMessage.objects.count() == 1
    baselined.refresh_from_db()
    assert baselined.state[STATE_AUTH_ABSENT] is True
    # A later verified mail clears the flag.
    mailbox.add(build_mail(message_id="<verified@example.com>"))
    _poll(adapter, baselined, django_capture_on_commit_callbacks)
    baselined.refresh_from_db()
    assert baselined.state[STATE_AUTH_ABSENT] is False


def test_a_redelivered_message_id_is_stored_once_and_uid_is_the_fallback(
    adapter, baselined, mailbox, django_capture_on_commit_callbacks
):
    mailbox.add(build_mail(message_id="<same@example.com>"))
    mailbox.add(build_mail(message_id="<same@example.com>"))
    uid = mailbox.add(build_mail(message_id=None))
    mailbox.add(build_mail(message_id="not a message id"))
    _poll(adapter, baselined, django_capture_on_commit_callbacks)
    keys = sorted(InboundMessage.objects.values_list("message_id", flat=True))
    assert keys == ["<same@example.com>", f"uid:7:{uid}", f"uid:7:{uid + 1}"]


def test_a_new_uidvalidity_rebaselines_without_answering(
    adapter, baselined, mailbox, django_capture_on_commit_callbacks
):
    mailbox.add(build_mail(message_id="<a@example.com>"))
    mailbox.uidvalidity = 8
    assert _poll(adapter, baselined, django_capture_on_commit_callbacks) == 0
    assert not InboundMessage.objects.exists()
    baselined.refresh_from_db()
    assert baselined.state[STATE_UIDVALIDITY] == 8 and baselined.state[STATE_LAST_UID] == 2


def test_the_cursor_stays_when_storing_fails(adapter, baselined, mailbox, monkeypatch):
    mailbox.add(build_mail(message_id="<a@example.com>"))

    def broken(account, envelope):
        raise RuntimeError("database down")

    monkeypatch.setattr("channels.ingest.accept_envelope", broken)
    with pytest.raises(ChannelError):
        adapter.poll_once(baselined)
    baselined.refresh_from_db()
    assert baselined.state[STATE_LAST_UID] == 1  # re-read next time


def test_a_settings_change_wins_over_a_running_poll(
    adapter, baselined, mailbox, monkeypatch, django_capture_on_commit_callbacks
):
    """The owner edits the settings while a poll runs: the poll's cursor
    write is refused, so the next poll baselines the new folder."""
    from channels.models import ChannelAccount

    mailbox.add(build_mail(message_id="<a@example.com>"))
    original = adapter._ingest

    def edit_then_ingest(*args):
        state = dict(ChannelAccount.objects.get(pk=baselined.pk).state)
        state[STATE_SETTINGS] = {**SETTINGS, "folder": "Other"}
        state.pop(STATE_LAST_UID)
        ChannelAccount.objects.filter(pk=baselined.pk).update(state=state)
        return original(*args)

    monkeypatch.setattr(adapter, "_ingest", edit_then_ingest)
    _poll(adapter, baselined, django_capture_on_commit_callbacks)
    baselined.refresh_from_db()
    assert STATE_LAST_UID not in baselined.state


def test_html_only_mail_is_stripped_and_the_body_is_bounded():
    message = parse(
        build_mail(
            html="<html><head><style>p{}</style><script>evil()</script></head>"
            "<body><p>Hello &amp; welcome</p><div>line two</div></body></html>"
        )
    )
    text = body_excerpt(message)
    assert "Hello & welcome" in text and "line two" in text
    assert "evil()" not in text and "<p>" not in text
    long = parse(build_mail(body="x" * 10000))
    assert len(body_excerpt(long)) == BODY_MAX_CHARS


@pytest.mark.parametrize(
    ("setup", "code"),
    [
        (lambda box, acc: setattr(box, "login_ok", False), "auth_failed"),
        (lambda box, acc: setattr(box, "folder_ok", False), "folder_missing"),
    ],
)
def test_receive_failures_are_closed_codes(adapter, email_account, mailbox, setup, code, caplog):
    setup(mailbox, email_account)
    with pytest.raises(ChannelError) as raised:
        adapter.poll_once(email_account)
    assert raised.value.code == code
    assert "provider text" not in str(raised.value) and IMAP_PASSWORD not in caplog.text


def test_unconfigured_and_keyless_accounts_fail_closed(adapter, make_account, settings):
    account = make_account("email")
    with pytest.raises(ChannelError) as raised:
        adapter.poll_once(account)
    assert raised.value.code == "not_configured"
    settings.FRIDAY_CREDENTIAL_KEY = "x" * 44
    account.state = {STATE_SETTINGS: dict(SETTINGS)}
    account.save()
    with pytest.raises(ChannelError) as raised:
        adapter.poll_once(account)
    assert raised.value.code in ("credential_missing", "credential_unreadable", "vault_locked")


def test_the_default_factories_never_dial_under_test(email_account):
    """CHANNELS_BLOCK_NETWORK: an adapter built without factories refuses."""
    real = EmailAdapter()
    with pytest.raises(ChannelError) as raised:
        real.poll_once(email_account)
    assert raised.value.code == "network"
    with pytest.raises(SendFailed) as failed:
        real.send_reply(email_account, PEER, "hi", in_reply_to="", subject="x")
    assert failed.value.code == "network"


# --- settings ---


def test_settings_are_validated():
    cleaned = clean_settings(dict(SETTINGS))
    assert cleaned["smtp_security"] == "ssl" and cleaned["authserv_id"] == ""
    for bad in (
        {**SETTINGS, "imap_host": "imap.mine.dev\r\nX"},
        {**SETTINGS, "imap_port": "993"},
        {**SETTINGS, "imap_port": 0},
        {**SETTINGS, "address": "not-an-address"},
        {**SETTINGS, "folder": "In\nbox"},
        {**SETTINGS, "folder": "Gelen Kutusu ç"},
        {**SETTINGS, "smtp_security": "plain"},
        {**SETTINGS, "password": "x"},
        {k: v for k, v in SETTINGS.items() if k != "smtp_host"},
    ):
        with pytest.raises(SettingsInvalid):
            clean_settings(bad)


# --- the send side ---


def test_a_reply_goes_only_to_the_paired_address_over_tls(adapter, email_account, smtp):
    adapter.send_reply(
        email_account, PEER, "Sure, noon works.", in_reply_to="<m1@example.com>", subject="Lunch?"
    )
    (conn,) = smtp.connections
    assert (conn.host, conn.port, conn.security) == ("smtp.mine.dev", 465, "ssl")
    assert conn.ssl_context.verify_mode == ssl.CERT_REQUIRED
    assert ("login", "friday-user", SMTP_PASSWORD) in conn.steps
    ((message, from_addr, to_addrs),) = conn.sent
    assert from_addr == OWN_ADDRESS and to_addrs == [PEER]
    assert message["To"] == PEER and message["From"] == OWN_ADDRESS
    assert message["Cc"] is None and message["Bcc"] is None
    assert message["Subject"] == "Re: Lunch?"
    assert message["Auto-Submitted"] == "auto-replied"
    assert message["In-Reply-To"] == "<m1@example.com>"
    assert message["References"] == "<m1@example.com>"
    assert message["Message-ID"].endswith("@mine.dev>")
    assert message.get_content().strip() == "Sure, noon works."


def test_starttls_is_required_and_comes_before_login(adapter, email_account, smtp):
    email_account.state = {
        STATE_SETTINGS: {**SETTINGS, "smtp_port": 587, "smtp_security": "starttls"}
    }
    email_account.save()
    adapter.send_reply(email_account, PEER, "hi", in_reply_to="", subject="x")
    steps = smtp.connections[0].steps
    starttls = next(i for i, s in enumerate(steps) if isinstance(s, tuple) and s[0] == "starttls")
    login = next(i for i, s in enumerate(steps) if isinstance(s, tuple) and s[0] == "login")
    assert starttls < login
    assert steps[starttls][1].verify_mode == ssl.CERT_REQUIRED

    smtp.starttls_offered = False
    with pytest.raises(SendFailed) as failed:
        adapter.send_reply(email_account, PEER, "hi", in_reply_to="", subject="x")
    assert failed.value.code == "tls_unavailable"
    assert smtp.connections[-1].sent == []
    assert not any(isinstance(s, tuple) and s[0] == "login" for s in smtp.connections[-1].steps)


def test_header_injection_is_impossible(adapter, email_account, smtp):
    adapter.send_reply(
        email_account,
        PEER,
        "body",
        in_reply_to="<x@example.com>\r\nBcc: evil@attacker.test",
        subject="Hi\r\nBcc: evil@attacker.test\nX-Injected: 1",
    )
    ((message, _from, to_addrs),) = smtp.sent
    raw = message.as_bytes(policy=policy.SMTP)
    parsed = message_from_bytes(raw, policy=policy.default)
    assert parsed["Bcc"] is None and parsed["X-Injected"] is None
    assert parsed["In-Reply-To"] is None  # malformed: dropped, not repaired
    assert "\n" not in parsed["Subject"] and parsed["Subject"].startswith("Re: Hi")
    assert to_addrs == [PEER]
    for bad_target in (f"{PEER}\r\nBcc: evil@attacker.test", f"{PEER}, evil@attacker.test"):
        with pytest.raises(SendFailed) as failed:
            adapter.send_reply(email_account, bad_target, "x", in_reply_to="", subject="x")
        assert failed.value.code == "refused"
    assert len(smtp.sent) == 1


def test_reply_subjects():
    assert reply_subject("Re: plan") == "Re: plan"
    assert reply_subject("") == "Re: (no subject)"
    assert reply_subject("a‮b\x00c") == "Re: abc"
    assert len(reply_subject("y" * 1000)) <= 204


def test_send_without_a_reply_context_is_refused(adapter, email_account, smtp):
    """Mail Friday would start itself is D7's gated `channel_send`."""
    with pytest.raises(SendFailed) as failed:
        adapter.send(email_account, PEER, "hello")
    assert failed.value.code == "reply_only"
    assert smtp.connections == []


def test_smtp_failures_are_closed_codes(adapter, email_account, smtp, caplog):
    smtp.auth_ok = False
    with pytest.raises(SendFailed) as failed:
        adapter.send_reply(email_account, PEER, "x", in_reply_to="", subject="x")
    assert failed.value.code == "auth_failed"
    assert "provider text" not in str(failed.value) and SMTP_PASSWORD not in caplog.text


def test_good_auth_constant_is_a_pass():
    assert auth_verdict(parse(build_mail(auth=GOOD_AUTH)), "example.com") == "pass"
