"""Phase 14: the HUD `flows` section -- counts, the next start and the
latest run's status and code, `for_actor()`-scoped to the stream's
workspace; never a flow name or output."""

import json
from datetime import timedelta

import pytest
from django.utils import timezone

from core.channels import CHANNEL_WEB
from flows import services as flow_services
from flows.models import FlowRun
from hud import services
from workspaces.models import Workspace, WorkspaceMember

pytestmark = pytest.mark.django_db

DEFINITION = {
    "schema": 1,
    "trigger": {"kind": "manual"},
    "steps": [{"id": "hi", "kind": "notify", "text": "gizli çıktı"}],
}


def _flow(owner, workspace, name):
    return flow_services.create_flow(
        actor=owner, workspace=workspace, channel=CHANNEL_WEB, name=name, definition=DEFINITION
    )


def _run(owner, flow, status, **fields):
    return FlowRun.objects.create(
        workspace=flow.workspace,
        flow=flow,
        version=flow.versions.get(),
        trigger_kind="manual",
        requested_by=owner,
        status=status,
        **fields,
    )


def test_an_empty_workspace(owner, workspace):
    assert "flows" in services.SECTIONS
    assert services.build_sections(owner, workspace)["flows"] == {
        "enabled": 0,
        "next_run_at": None,
        "running": 0,
        "waiting": 0,
        "failed_recent": 0,
        "last_run": None,
    }


def test_counts_scoped_and_without_content(owner, workspace):
    firm = Workspace.objects.create(name="Acme", type=Workspace.Type.COMPANY, owner=owner)
    WorkspaceMember.objects.create(workspace=firm, user=owner, role=WorkspaceMember.Role.OWNER)
    mine = _flow(owner, workspace, "Gizli akış adı")
    other = _flow(owner, firm, "Firma akışı")
    off = _flow(owner, workspace, "Kapalı")
    flow_services.update_flow(off, actor=owner, channel=CHANNEL_WEB, fields={"enabled": False})
    now = timezone.now()
    _run(owner, mine, FlowRun.Status.WAITING)
    _run(owner, mine, FlowRun.Status.QUEUED)
    _run(owner, mine, FlowRun.Status.FAILED, error_code="read_refused", finished_at=now)
    _run(
        owner,
        mine,
        FlowRun.Status.FAILED,
        error_code="timeout",
        finished_at=now - timedelta(days=3),
    )
    _run(owner, other, FlowRun.Status.FAILED, error_code="internal", finished_at=now)

    section = services.flows_section(owner, workspace)
    assert section["enabled"] == 1
    assert (section["running"], section["waiting"], section["failed_recent"]) == (1, 1, 1)
    assert section["last_run"]["status"] == "failed"
    assert section["last_run"]["error_code"] == "read_refused"
    body = json.dumps(section)
    assert "Gizli akış adı" not in body and "gizli çıktı" not in body
    assert services.flows_section(owner, firm)["last_run"]["error_code"] == "internal"
