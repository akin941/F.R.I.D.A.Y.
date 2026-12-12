"""Phase 18 D7: every journey action delegates to the owning service and is
reversible -- skill forget = archive (restore brings it back), memory
forget = archive, fact forget = trash, intent forget = cancel (trash); no
row is ever hard-deleted from here; edits go through the owner services (a
fact edit is a new version); a skill is edited in the `/skills` editor;
nothing runs inside an unattended context."""

import pytest

from audit.models import AuditLog
from core.unattended import UnattendedDenied, unattended_run
from intents.models import StandingIntent
from journey import services
from journey.tests.conftest import BASE
from memory.models import Memory, MemoryFact
from skills.models import InstructionSkill, InstructionSkillVersion

pytestmark = pytest.mark.django_db


def _counts():
    return (
        InstructionSkill.objects.count(),
        InstructionSkillVersion.objects.count(),
        Memory.objects.count(),
        MemoryFact.all_objects.count(),
        StandingIntent.all_objects.count(),
    )


def _ids(items):
    return {
        "skill": items["skill"].current_version_id,
        "memory": items["memory"].pk,
        "fact": items["fact"].pk,
        "intent": items["intent"].pk,
    }


EXPECTED_FORGOTTEN = {
    "skill": "archived",
    "memory": "forgotten",
    "fact": "trashed",
    "intent": "trashed",
}
EXPECTED_BACK = {"skill": "active", "memory": "active", "fact": "active", "intent": "active"}


@pytest.mark.parametrize("kind", ["skill", "memory", "fact", "intent"])
def test_forget_and_restore_round_trip(owner, items, web_client, kind):
    client = web_client(owner)
    before = _counts()
    row_id = _ids(items)[kind]
    forgotten = client.post(f"{BASE}/{kind}/{row_id}/forget")
    assert forgotten.status_code == 200, forgotten.content
    assert forgotten.data["state"] == EXPECTED_FORGOTTEN[kind]
    assert forgotten.data["actions"] == ["restore"]
    assert _counts() == before  # nothing hard-deleted
    listed = {i["id"]: i for i in client.get(f"{BASE}?kind={kind}").data["items"]}
    assert listed[str(row_id)]["state"] == EXPECTED_FORGOTTEN[kind]
    restored = client.post(f"{BASE}/{kind}/{row_id}/restore")
    assert restored.status_code == 200, restored.content
    assert restored.data["state"] == EXPECTED_BACK[kind]
    assert _counts() == before


def test_the_delegated_services_did_the_writes(owner, items, web_client):
    client = web_client(owner)
    ids = _ids(items)
    for kind in ("skill", "memory", "fact", "intent"):
        assert client.post(f"{BASE}/{kind}/{ids[kind]}/forget").status_code == 200
    actions = set(AuditLog.objects.values_list("action", flat=True))
    assert {
        "skills.skill.archived",
        "memory.forgotten",
        "memory.graph.fact_trashed",
        "intent.trashed",
    } <= actions
    items["skill"].refresh_from_db()
    assert items["skill"].status == InstructionSkill.Status.ARCHIVED
    assert Memory.objects.get(pk=ids["memory"]).status == Memory.Status.ARCHIVED
    assert MemoryFact.all_objects.get(pk=ids["fact"]).deleted_at is not None
    intent = StandingIntent.all_objects.get(pk=ids["intent"])
    assert intent.status == "cancelled" and intent.deleted_at is not None


def test_a_second_forget_is_a_conflict(owner, items, web_client):
    client = web_client(owner)
    fact_id = items["fact"].pk
    assert client.post(f"{BASE}/fact/{fact_id}/forget").status_code == 200
    again = client.post(f"{BASE}/fact/{fact_id}/forget")
    assert again.status_code == 409 and again.data["code"] == "memory.invalid_transition"
    skill_version = items["skill"].current_version_id
    assert client.post(f"{BASE}/skill/{skill_version}/forget").status_code == 200
    second = client.post(f"{BASE}/skill/{skill_version}/forget")
    assert second.status_code == 409 and second.data["code"] == "skill.invalid_state"


def test_edits_go_through_the_owner_services(owner, items, web_client):
    client = web_client(owner)
    memory = client.patch(
        f"{BASE}/memory/{items['memory'].pk}",
        {"title": "Kahve: sade", "content": "Şekersiz."},
        format="json",
    )
    assert memory.status_code == 200 and memory.data["title"] == "Kahve: sade"
    assert Memory.objects.get(pk=items["memory"].pk).content == "Şekersiz."

    fact = client.patch(
        f"{BASE}/fact/{items['fact'].pk}", {"statement": "API Hetzner'de duruyor"}, format="json"
    )
    assert fact.status_code == 200, fact.content
    # A new version supersedes the old one; the timeline shows the new one.
    assert fact.data["id"] != str(items["fact"].pk)
    assert fact.data["title"] == "API Hetzner'de duruyor"
    old = MemoryFact.all_objects.get(pk=items["fact"].pk)
    assert old.valid_to is not None and old.superseded_by_id is not None
    facts = client.get(f"{BASE}?kind=fact").data["items"]
    assert [item["title"] for item in facts] == ["API Hetzner'de duruyor"]

    intent = client.patch(
        f"{BASE}/intent/{items['intent'].pk}",
        {"label": "Rapor bitti mi", "ttl_hours": 5},
        format="json",
    )
    assert intent.status_code == 200 and intent.data["title"] == "Rapor bitti mi"


def test_a_skill_is_edited_in_the_skills_editor(owner, items, web_client):
    response = web_client(owner).patch(
        f"{BASE}/skill/{items['skill'].current_version_id}", {"title": "x"}, format="json"
    )
    assert response.status_code == 400 and response.data["reason"] == "edit_in_skills"


def test_edit_refuses_foreign_fields(owner, items, web_client):
    client = web_client(owner)
    response = client.patch(
        f"{BASE}/fact/{items['fact'].pk}", {"title": "yanlış alan"}, format="json"
    )
    assert response.status_code == 400 and response.data["reason"] == "fields_invalid"
    blank = client.patch(f"{BASE}/memory/{items['memory'].pk}", {"content": "  "}, format="json")
    assert blank.status_code == 400


def test_a_restore_of_a_skill_by_its_id_works_too(owner, items, web_client):
    client = web_client(owner)
    skill = items["skill"]
    assert client.post(f"{BASE}/skill/{skill.current_version_id}/forget").status_code == 200
    restored = client.post(f"{BASE}/skill/{skill.pk}/restore")
    assert restored.status_code == 200 and restored.data["state"] == "active"


def test_nothing_runs_inside_an_unattended_context(owner, items):
    from core.channels import CHANNEL_WEB

    denials = []
    with unattended_run("run-1", allowed_purposes=frozenset(), on_denied=denials.append):
        for action in (services.forget, services.restore):
            with pytest.raises(UnattendedDenied):
                action(actor=owner, channel=CHANNEL_WEB, kind="memory", row=items["memory"])
        with pytest.raises(UnattendedDenied):
            services.edit(
                actor=owner,
                channel=CHANNEL_WEB,
                kind="memory",
                row=items["memory"],
                fields={"title": "x"},
            )
    assert [d.effect for d in denials] == ["journey_write"] * 3
    assert Memory.objects.get(pk=items["memory"].pk).status == Memory.Status.APPROVED


def test_the_service_refuses_a_non_web_channel(owner, items):
    with pytest.raises(services.JourneyPermissionDenied):
        services.forget(actor=owner, channel="cli", kind="memory", row=items["memory"])
    assert Memory.objects.get(pk=items["memory"].pk).status == Memory.Status.APPROVED
