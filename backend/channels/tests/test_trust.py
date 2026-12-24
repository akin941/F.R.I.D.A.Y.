"""Every channel kind is low trust (Phase 16 D1, N5): present in
`Message.Channel`, `ApprovalRequest.RequestedChannel` and the no-read set;
refused by the approvals service for a decision; refused by the read-tool
registry; no channel module imports `approvals`."""

import pytest

from approvals.models import ApprovalRequest
from approvals.services import ApprovalChannelForbidden, approve_request, reject_request
from assistant.models import Message
from channels.kinds import CREDENTIAL_NAMES, KINDS, VAULT_CONNECTOR
from core.channels import CHANNEL_KINDS
from tools.registry import (
    NO_READ_CHANNELS,
    READ_CHANNELS,
    ReadToolSpec,
    list_read_tools,
    register_read_tool,
)

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("kind", CHANNEL_KINDS)
def test_every_kind_is_a_message_and_request_channel_and_never_reads(kind):
    assert kind in Message.Channel.values
    assert kind in ApprovalRequest.RequestedChannel.values
    assert kind in NO_READ_CHANNELS
    assert all(kind not in allowed for allowed in READ_CHANNELS.values())


@pytest.mark.parametrize("kind", CHANNEL_KINDS)
@pytest.mark.parametrize("decide", [approve_request, reject_request])
def test_the_approvals_service_refuses_every_channel_kind(kind, decide, owner, workspace):
    card = ApprovalRequest.objects.create(
        workspace=workspace, tool_name="some_gated_tool", requested_by=owner
    )
    with pytest.raises(ApprovalChannelForbidden):
        decide(approval_request=card, actor=owner, channel=kind)
    card.refresh_from_db()
    assert card.status == ApprovalRequest.Status.PENDING


@pytest.mark.parametrize("kind", CHANNEL_KINDS)
def test_a_read_tool_can_never_list_a_channel_kind(kind, workspace):
    spec = ReadToolSpec(
        name="channel_probe_read",
        description="probe",
        argument_serializer=None,
        data_class="firm",
        channels=frozenset({"web", kind}),
        execute=lambda **kwargs: None,
        is_available=lambda workspace: True,
    )
    with pytest.raises(ValueError):
        register_read_tool(spec)
    assert list_read_tools(workspace=workspace, channel=kind) == []


def test_the_kind_tables_cover_every_kind():
    assert set(KINDS) == set(CHANNEL_KINDS)
    assert set(CREDENTIAL_NAMES) == set(VAULT_CONNECTOR) == set(KINDS)
