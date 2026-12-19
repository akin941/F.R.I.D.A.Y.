"""Phase 16 D7 e2e (across `channels` and `flows`, so it lives in `ops`):
an approved flow's approval step proposes a `channel_send` card, the run
waits, nothing is sent until the owner approves the card over the web, and
then exactly the snapshotted text goes to the paired peer once (ADR-019:
a flow never executes the send unattended). Against the in-memory
FakeAdapter only."""

import json

import pytest

from accounts.services import register_user
from approvals.models import ApprovalRequest
from approvals.services import approve_request, reject_request
from assistant.services import create_conversation
from audit.models import AuditLog
from channels.adapters import get_adapter, register_adapter, unregister_adapter
from channels.adapters.fake import FakeAdapter
from channels.models import ChannelAccount, ChannelPeer, ChannelSend
from channels.services import pair_linked_peer
from core.channels import CHANNEL_WEB
from flows import services as flow_services
from flows.models import FlowRun
from memory.ingestion.scrubber import scrub_text
from workspaces.models import Workspace

pytestmark = pytest.mark.django_db

RAW_ID = "tg-chat-CANARY-31337"
TEXT = "Günaydın Ayşe, bugünkü toplantı 10:00'da."


@pytest.fixture
def owner(db):
    user = register_user(email="owner@test.dev", password="Str0ngDevPass!42", name="Owner")
    user.is_owner = True
    user.save()
    return user


@pytest.fixture
def workspace(owner):
    return Workspace.objects.get(owner=owner, type=Workspace.Type.PERSONAL)


@pytest.fixture
def committed(django_capture_on_commit_callbacks):
    def _committed():
        return django_capture_on_commit_callbacks(execute=True)

    return _committed


@pytest.fixture
def telegram():
    fake = FakeAdapter("telegram")
    real = get_adapter("telegram")
    unregister_adapter("telegram")
    register_adapter(fake)
    yield fake
    unregister_adapter("telegram")
    if real is not None:
        register_adapter(real)


@pytest.fixture
def peer(owner, workspace):
    account = ChannelAccount.objects.create(
        workspace=workspace, kind="telegram", enabled=True, pairing_mode="reply"
    )
    conversation = create_conversation(
        workspace=workspace, actor=owner, private=True, channel="telegram"
    )
    return pair_linked_peer(
        account=account, external_id=RAW_ID, user=owner, conversation=conversation, display="Ayşe"
    )


def _flow(owner, workspace, steps, trigger=None):
    return flow_services.create_flow(
        actor=owner,
        workspace=workspace,
        channel=CHANNEL_WEB,
        name="Sabah mesajı",
        definition={
            "schema": 1,
            "trigger": trigger or {"kind": "schedule", "every_minutes": 60},
            "steps": steps,
        },
    )


def _approved_flow(owner, workspace, steps):
    flow = _flow(owner, workspace, steps)
    version = flow.versions.get()
    preview = flow_services.preview_version(version)
    assert preview["problems"] == [], preview["problems"]
    flow_services.approve_version(
        version,
        actor=owner,
        channel=CHANNEL_WEB,
        sha256=preview["sha256"],
        allowlist_hash=preview["allowlist_hash"],
    )
    flow.refresh_from_db()
    return flow


def _step(peer_value, text=TEXT):
    return {
        "id": "say",
        "kind": "approval",
        "tool": "channel_send",
        # The dashed UUID survives the flow scrubber (bare 32 hex would not).
        "args": {"peer": peer_value, "text": text},
    }


def _run_once(flow, committed):
    with committed():
        assert flow_services.run_due_schedules(now=flow.next_run_at) == 1
    return FlowRun.objects.get(flow=flow)


def test_a_flow_proposes_channel_send_waits_and_sends_only_after_approval(
    owner, workspace, peer, telegram, committed
):
    flow = _approved_flow(owner, workspace, [_step(str(peer.pk))])
    run = _run_once(flow, committed)
    assert run.status == "waiting", run.error_code
    assert telegram.sent == [] and not ChannelSend.objects.exists()
    card = ApprovalRequest.objects.get(pk=run.waiting_request_id)
    assert card.origin == ApprovalRequest.Origin.FLOW and card.tool_name == "channel_send"
    rows = {r["label"]: r["value"] for r in card.payload["display"]["rows"]}
    assert rows["Kanal"] == "telegram" and rows["Alıcı"] == "Ayşe" and rows["Mesaj"] == TEXT
    with committed():
        approve_request(approval_request=card, actor=owner, channel=CHANNEL_WEB)
    assert telegram.sent == [(peer.account_id, RAW_ID, TEXT)]
    assert ChannelSend.objects.get(approval_request=card).status == "succeeded"
    run.refresh_from_db()
    assert run.status == "succeeded", run.error_code
    for row in AuditLog.objects.all():
        dumped = json.dumps(row.metadata, default=str)
        assert RAW_ID not in dumped and TEXT not in dumped


def test_a_peer_id_that_looks_like_a_phone_number_reaches_the_card_whole(
    owner, workspace, peer, telegram, committed
):
    pk = "0e6c2a4e-7c1d-4b5a-9f3e-5321234567ab"
    assert scrub_text(pk).hits
    ChannelPeer.objects.filter(pk=peer.pk).update(id=pk)
    flow = _approved_flow(owner, workspace, [_step(pk)])
    run = _run_once(flow, committed)
    assert run.status == "waiting", run.error_code
    card = ApprovalRequest.objects.get(pk=run.waiting_request_id)
    arguments = card.payload["arguments"]
    assert arguments["peer"] == pk and card.payload["peer_id"] == pk
    # The card's binding holds at execution: the approved message goes out.
    with committed():
        approve_request(approval_request=card, actor=owner, channel=CHANNEL_WEB)
    assert telegram.sent == [(peer.account_id, RAW_ID, TEXT)]
    run.refresh_from_db()
    assert run.status == "succeeded", run.error_code


def test_a_rejected_card_sends_nothing(owner, workspace, peer, telegram, committed):
    flow = _approved_flow(owner, workspace, [_step(str(peer.pk))])
    run = _run_once(flow, committed)
    card = ApprovalRequest.objects.get(pk=run.waiting_request_id)
    with committed():
        reject_request(approval_request=card, actor=owner, channel=CHANNEL_WEB)
    assert telegram.sent == [] and not ChannelSend.objects.exists()


def test_a_peer_revoked_while_the_flow_waits_is_never_sent_to(
    owner, workspace, peer, telegram, committed
):
    from django.utils import timezone

    flow = _approved_flow(owner, workspace, [_step(str(peer.pk))])
    run = _run_once(flow, committed)
    card = ApprovalRequest.objects.get(pk=run.waiting_request_id)
    peer.revoked_at = timezone.now()
    peer.save()
    with committed():
        approve_request(approval_request=card, actor=owner, channel=CHANNEL_WEB)
    send = ChannelSend.objects.get(approval_request=card)
    assert (send.status, send.error_code) == ("failed", "peer_unavailable")
    assert telegram.sent == []


def test_a_flow_cannot_derive_the_recipient(owner, workspace, peer):
    flow = _flow(
        owner,
        workspace,
        [_step("{{ input.peer }}", text="{{ input.text }}")],
        trigger={"kind": "webhook"},
    )
    problems = flow_services.preview_version(flow.versions.get())["problems"]
    assert {"path": "steps[0].args.peer", "code": "unpinned_destination"} in problems
    # The text is not a destination: a derived message body is allowed.
    assert not [p for p in problems if p["path"] == "steps[0].args.text"]


def test_a_bare_hex_peer_is_redacted_and_the_card_refused(
    owner, workspace, peer, telegram, committed
):
    flow = _approved_flow(owner, workspace, [_step(peer.pk.hex)])
    run = _run_once(flow, committed)
    assert (run.status, run.error_code) == ("failed", "card_refused")
    assert telegram.sent == [] and not ApprovalRequest.objects.exists()


@pytest.mark.parametrize("which", ["not-a-uuid", "foreign"])
def test_a_non_uuid_or_foreign_peer_is_refused_at_runtime(
    owner, workspace, peer, telegram, committed, which
):
    """Review fix 3: past the definition's own checks, `create_request`
    refuses the card at run time -- `card_refused`, nothing sent."""
    if which == "foreign":
        stranger = register_user(
            email="stranger@test.dev", password="Str0ngDevPass!42", name="Stranger"
        )
        theirs_ws = Workspace.objects.get(owner=stranger, type=Workspace.Type.PERSONAL)
        account = ChannelAccount.objects.create(
            workspace=theirs_ws, kind="telegram", enabled=True, pairing_mode="reply"
        )
        conversation = create_conversation(
            workspace=theirs_ws, actor=stranger, private=True, channel="telegram"
        )
        theirs = pair_linked_peer(
            account=account,
            external_id="their-chat",
            user=stranger,
            conversation=conversation,
            display="Theirs",
        )
        value = str(theirs.pk)
    else:
        value = "ayse"
    flow = _approved_flow(owner, workspace, [_step(value)])
    run = _run_once(flow, committed)
    assert (run.status, run.error_code) == ("failed", "card_refused")
    assert telegram.sent == [] and not ApprovalRequest.objects.exists()
    assert not ChannelSend.objects.exists()
