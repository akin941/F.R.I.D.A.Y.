"""Phase 7 closeout (branch 4): the Workshop end to end over the owner's web
API, with a mocked gateway adapter only (the suite's network guard stays
on; no real provider is ever reached).

One story: the owner types -> `auto` with no open build skips classify ->
build (v1) -> change (v2) -> an invalid change (no v3; the failed call is on
the receipt) -> revert to v1 (v3, zero model calls) -> save to the shelf ->
reopen (zero ModelUsage rows) -> STL and JSON export -> trash -> restore.
Then a second build reaches its cap (`workshop_build_cap`, no model call).

Every `POST calls` runs its task the way production does: the dispatch is
an on-commit callback, the test settings run Celery eagerly, and the
mocked adapter answers inside the task."""

import json
import struct
from decimal import Decimal

import pytest

from ai_core.models import ModelUsage
from apps.modules.workshop.models import WorkshopBuild, WorkshopCall, WorkshopVersion
from apps.modules.workshop.tests.builder_helpers import (
    adapter,
    adapters,
    cloud,
    gateway_env_fixture,  # noqa: F401 -- the `gateway_env` fixture
    ok,
    patch_text,
    spec_text,
)
from apps.modules.workshop.tests.conftest import BASE, clock_spec, part

pytestmark = pytest.mark.django_db


@pytest.fixture
def cheap(gateway_env):
    return cloud("cheap", priority=10)


@pytest.fixture
def client(owner, web_client):
    return web_client(owner)


def _post_call(client, django_capture_on_commit_callbacks, answer, **body):
    """`POST calls`, then the after-commit dispatch runs the task (eager)
    with `answer` from the mocked adapter. Returns `(response, call)`."""
    fake = adapter(*answer) if answer else adapter()
    with adapters({"cheap": fake}):
        with django_capture_on_commit_callbacks(execute=True):
            response = client.post(f"{BASE}/calls", body, format="json")
    if response.status_code != 202:
        return response, None, fake
    detail = client.get(f"{BASE}/calls/{response.data['call']['id']}")
    assert detail.status_code == 200
    return response, detail.data, fake


def _versions(client, build_id):
    return client.get(f"{BASE}/builds/{build_id}/versions").data


def test_the_workshop_story_end_to_end(
    client,
    owner,
    workspace,
    cheap,
    settings,
    django_capture_on_commit_callbacks,
):
    # 1. The owner types; `auto` with no open build is a build, no classify.
    posted, call, _ = _post_call(
        client,
        django_capture_on_commit_callbacks,
        [ok(spec_text(), cost="0.04")],
        text="iki dişlili basit bir saat mekanizması",
        mode="auto",
    )
    assert posted.status_code == 202 and posted.data["call"]["kind"] == "build"
    assert (call["status"], call["result_version"], call["routed_by"]) == ("succeeded", 1, None)
    assert not WorkshopCall.objects.filter(kind=WorkshopCall.Kind.CLASSIFY).exists()
    build_id = call["build"]
    assert ModelUsage.objects.filter(purpose="workshop.build").count() == 1
    assert not ModelUsage.objects.filter(purpose="workshop.classify").exists()

    # 2. A change: v2.
    _, change, _ = _post_call(
        client,
        django_capture_on_commit_callbacks,
        [ok(patch_text(), cost="0.02")],
        text="bir yelkovan mili ekle",
        mode="change",
        build=build_id,
    )
    assert (change["kind"], change["status"], change["result_version"]) == (
        "change",
        "succeeded",
        2,
    )
    v2 = client.get(f"{BASE}/builds/{build_id}/versions/2").data
    assert "minute_shaft" in [row["id"] for row in v2["spec"]["parts"]]

    # 3. An invalid change (a cycle): no v3; the failed call is on the receipt.
    cycle = [
        {"op": "update", "id": "base_plate", "set": {"parent": "hour_gear"}},
    ]
    _, invalid, _ = _post_call(
        client,
        django_capture_on_commit_callbacks,
        [ok(patch_text(ops=cycle), cost="0.01")],
        text="tabanı dişliye bağla",
        mode="change",
        build=build_id,
    )
    assert invalid["status"] == "invalid_output" and invalid["result_version"] is None
    assert invalid["error_code"] == "workshop_invalid_output"
    listed = _versions(client, build_id)
    assert (listed["current_number"], len(listed["versions"])) == (2, 2)
    receipt = client.get(f"{BASE}/builds/{build_id}/receipt").data
    by_call = {group["call"]: group for group in receipt["calls"]}
    assert by_call[invalid["id"]]["status"] == "invalid_output"
    assert by_call[invalid["id"]]["error_code"] == "workshop_invalid_output"
    assert Decimal(receipt["total_usd"]) == Decimal("0.07")
    assert len(receipt["calls"]) == 3

    # 4. Revert to v1: v3, zero model calls.
    usage_before = ModelUsage.objects.count()
    reverted = client.post(f"{BASE}/builds/{build_id}/versions/1/revert")
    assert reverted.status_code == 201
    assert (reverted.data["version"]["number"], reverted.data["version"]["origin"]) == (
        3,
        "revert",
    )
    v3 = client.get(f"{BASE}/builds/{build_id}/versions/3").data
    v1 = client.get(f"{BASE}/builds/{build_id}/versions/1").data
    assert v3["spec"] == v1["spec"]
    assert ModelUsage.objects.count() == usage_before

    # 5. Save to the shelf; 6. reopen: zero rows.
    shelved = client.patch(f"{BASE}/builds/{build_id}", {"on_shelf": True}, format="json")
    assert shelved.status_code == 200 and shelved.data["on_shelf"] is True
    listing = client.get(f"{BASE}/builds").data
    assert build_id in [row["id"] for row in listing["builds"] if row["on_shelf"]]
    reopened = client.get(f"{BASE}/builds/{build_id}").data
    assert reopened["current_version"]["number"] == 3
    assert client.get(f"{BASE}/builds/{build_id}/versions/3/mesh").status_code == 200
    assert ModelUsage.objects.count() == usage_before

    # 7. STL and JSON export.
    stl = client.get(f"{BASE}/builds/{build_id}/versions/3/export.stl")
    assert stl.status_code == 200 and stl["Content-Type"] == "model/stl"
    assert "attachment;" in stl["Content-Disposition"]
    data = stl.content
    (triangles,) = struct.unpack_from("<I", data, 80)
    assert triangles > 0 and len(data) == 84 + 50 * triangles
    exported = client.get(f"{BASE}/builds/{build_id}/versions/3/export.json")
    assert exported.status_code == 200
    assert json.loads(exported.content.decode("utf-8")) == v1["spec"]
    assert ModelUsage.objects.count() == usage_before

    # 8. Trash, then restore.
    assert client.post(f"{BASE}/builds/{build_id}/trash").status_code == 200
    assert client.get(f"{BASE}/builds/{build_id}").status_code == 404
    trash = client.get(f"{BASE}/builds/trash").data
    assert build_id in [row["id"] for row in trash["builds"]]
    restored = client.post(f"{BASE}/builds/{build_id}/restore")
    assert restored.status_code == 200 and restored.data["deleted_at"] is None
    back = client.get(f"{BASE}/builds/{build_id}").data
    assert (back["on_shelf"], back["version_count"]) == (True, 3)
    assert ModelUsage.objects.count() == usage_before
    assert WorkshopVersion.objects.filter(build_id=build_id).count() == 3


def test_a_second_build_reaches_its_cap(
    client,
    owner,
    workspace,
    cheap,
    settings,
    django_capture_on_commit_callbacks,
):
    _, first, _ = _post_call(
        client,
        django_capture_on_commit_callbacks,
        [ok(spec_text(), cost="0.05")],
        text="bir saat",
        mode="new",
    )
    assert first["status"] == "succeeded"
    # The second build spends its whole cap on its first call.
    spec = clock_spec()
    spec["parts"].append(
        part("pendulum", kind="cylinder", params={"radius": 2, "height": 40}, parent="base_plate")
    )
    _, second, _ = _post_call(
        client,
        django_capture_on_commit_callbacks,
        [ok(spec_text(spec), cost=str(settings.WORKSHOP_BUILD_CAP_USD))],
        text="bir sarkaçlı saat",
        mode="new",
    )
    assert second["status"] == "succeeded" and second["build"] != first["build"]
    before = ModelUsage.objects.count()
    refused, _, fake = _post_call(
        client,
        django_capture_on_commit_callbacks,
        [],
        text="sarkacı uzat",
        mode="change",
        build=second["build"],
    )
    assert (refused.status_code, refused.data["code"]) == (429, "workshop_build_cap")
    fake.complete.assert_not_called()
    assert ModelUsage.objects.count() == before
    # The first build is not affected by the second's cap.
    _, again, _ = _post_call(
        client,
        django_capture_on_commit_callbacks,
        [ok(patch_text(), cost="0.01")],
        text="bir yelkovan mili ekle",
        mode="change",
        build=first["build"],
    )
    assert again["status"] == "succeeded" and again["result_version"] == 2
    assert WorkshopBuild.objects.count() == 2
