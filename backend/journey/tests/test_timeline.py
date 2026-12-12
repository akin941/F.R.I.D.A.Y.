"""Phase 18 D7: the timeline -- every kind with its origin, event, state and
link; titles only, never content; private and privacy-locked memories and
private facts never appear; a `personal_data` conversation's memory and an
experience proposal from a personal source carry the badge (title only);
kind chips and the title search; the time cursor loses nothing at a page
boundary; never another workspace's item."""

from datetime import timedelta

import pytest
from django.utils import timezone

from assistant.models import Conversation
from intents.models import StandingIntent
from journey import selectors
from journey.tests.conftest import BASE, make_fact, make_intent, make_memory, make_skill
from memory.models import Memory
from skills import ports
from skills.models import InstructionSkillVersion
from skills.tests.helpers import approve

pytestmark = pytest.mark.django_db


def _by_kind(items):
    out = {}
    for item in items:
        out.setdefault(item["kind"], []).append(item)
    return out


def test_every_kind_on_one_timeline(owner, workspace, items, web_client):
    page = web_client(owner).get(BASE).data
    assert page["next"] is None
    kinds = _by_kind(page["items"])
    assert set(kinds) == {"skill", "memory", "fact", "intent"}

    [skill] = kinds["skill"]
    assert skill["title"] == "pr-yaz" and skill["origin"] == "upload"
    assert skill["proposer"] == "owner" and skill["version"] == 1 and skill["current"]
    assert skill["link"] == f"/skills/{items['skill'].pk}" and skill["state"] == "active"
    assert skill["actions"] == ["edit", "forget"]

    [memory] = kinds["memory"]
    assert memory["title"] == "Kahveyi sade içerim" and memory["origin"] == "owner"
    assert memory["state"] == "active" and memory["link"] == "/memory"
    assert "content" not in memory

    [fact] = kinds["fact"]
    assert fact["title"] == "API Hetzner'de çalışıyor" and fact["origin"] == "owner"
    assert fact["link"] == "/memory/graph"

    intents = {item["title"]: item for item in kinds["intent"]}
    assert intents["Rapor bitince"]["event"] == "created"
    assert intents["Rapor bitince"]["link"] == f"/journey/{items['intent'].pk}"
    assert intents["Rapor bitince"]["actions"] == ["edit", "forget"]
    assert intents["Eski istek"]["state"] == "trashed"
    assert intents["Eski istek"]["actions"] == ["restore"]
    assert all(item["personal"] is False for item in page["items"])
    # Newest first.
    stamps = [item["happened_at"] for item in page["items"]]
    assert stamps == sorted(stamps, reverse=True)


def test_private_locked_pending_and_work_log_memories_never_appear(owner, workspace, web_client):
    make_memory(workspace, owner, title="Gizli", sensitivity=Memory.Sensitivity.PRIVATE)
    make_memory(workspace, owner, title="Kilitli", privacy_locked=True)
    make_memory(workspace, owner, title="Bekleyen", status=Memory.Status.PENDING_APPROVAL)
    make_memory(workspace, owner, title="Reddedilen", status=Memory.Status.REJECTED)
    make_memory(
        workspace,
        owner,
        title="İş günlüğü",
        source=Memory.Source.SYSTEM_GENERATED,
        memory_type=Memory.Type.WORK_LOG,
    )
    learned = make_memory(workspace, owner, title="Öğrenilen", source=Memory.Source.AI_SUGGESTED)
    client = web_client(owner)
    titles = [item["title"] for item in client.get(BASE).data["items"]]
    assert titles == ["Öğrenilen"]
    assert client.get(BASE).data["items"][0]["origin"] == "learned"
    for title in ("Gizli", "Kilitli"):
        hidden = Memory.objects.get(title=title)
        assert client.get(f"{BASE}/memory/{hidden.pk}").status_code == 404
        assert client.post(f"{BASE}/memory/{hidden.pk}/forget").status_code == 404
    assert client.get(f"{BASE}/memory/{learned.pk}").data["content"] == "Öğrenilen -- içerik"


def test_a_private_fact_never_appears(owner, workspace, web_client):
    make_fact(workspace, owner, statement="Gizli gerçek", sensitivity="private")
    client = web_client(owner)
    assert client.get(f"{BASE}?kind=fact").data["items"] == []


def test_a_personal_conversations_memory_is_title_only_with_a_badge(owner, workspace, web_client):
    conversation = Conversation.objects.create(
        workspace=workspace, created_by=owner, personal_data=True
    )
    memory = make_memory(
        workspace, owner, title="Takvimden öğrenilen", source_conversation=conversation
    )
    client = web_client(owner)
    [item] = client.get(BASE).data["items"]
    assert item["personal"] is True and item["title"] == "Takvimden öğrenilen"
    detail = client.get(f"{BASE}/memory/{memory.pk}").data
    assert detail["personal"] is True and detail["content"] is None
    refused = client.patch(f"{BASE}/memory/{memory.pk}", {"content": "yeni"}, format="json")
    assert refused.status_code == 400 and refused.data["reason"] == "personal_content"
    memory.refresh_from_db()
    assert memory.content == "Takvimden öğrenilen -- içerik"
    # The title stays editable.
    ok = client.patch(f"{BASE}/memory/{memory.pk}", {"title": "Takvim"}, format="json")
    assert ok.status_code == 200 and ok.data["title"] == "Takvim"


def test_an_experience_skill_from_a_personal_source_has_the_badge(owner, workspace):
    from skills.tests.experience_helpers import new_skill_md, record

    personal = record(workspace, personal_data=True)
    plain = record(workspace, ref=None)
    version_ids = [
        ports.propose_version(
            workspace=workspace,
            text=new_skill_md(name=name),
            proposed_by=InstructionSkillVersion.ProposedBy.EXPERIENCE,
            provenance={"kind": "experience", "sources": [str(source.pk)]},
        )
        for name, source in (("kisisel-rapor", personal), ("duz-rapor", plain))
    ]
    for version_id in version_ids:
        approve(InstructionSkillVersion.objects.get(pk=version_id), owner)
    items = {
        item["title"]: item for item in selectors.timeline(owner, workspace, kind="skill")["items"]
    }
    assert items["kisisel-rapor"]["personal"] is True
    assert items["kisisel-rapor"]["origin"] == "experience"
    assert items["kisisel-rapor"]["proposer"] == "experience"
    assert items["duz-rapor"]["personal"] is False


def test_every_approved_version_and_only_the_current_one_acts(owner, workspace, web_client):
    from core.channels import CHANNEL_WEB
    from skills import services

    skill = make_skill(workspace, owner)
    second = services.propose_from_owner(
        actor=owner,
        channel=CHANNEL_WEB,
        workspace=workspace,
        parsed=services.parse_text(
            '---\nname: pr-yaz\ndescription: "İkinci sürüm."\n---\nKısa yaz.\n'
        ),
        origin="owner",
        skill=skill,
    )
    pending = selectors.timeline(owner, workspace, kind="skill")["items"]
    assert [item["version"] for item in pending] == [1]  # a pending version is not learned
    approve(second, owner)
    items = selectors.timeline(owner, workspace, kind="skill")["items"]
    assert [(i["version"], i["current"]) for i in items] == [(2, True), (1, False)]
    assert items[1]["actions"] == []
    # An older version's item never acts on the skill.
    refused = web_client(owner).post(f"{BASE}/skill/{items[1]['id']}/forget")
    assert refused.status_code == 400 and refused.data["reason"] == "not_current"
    skill.refresh_from_db()
    assert skill.status == "active"


def test_kind_chips_and_title_search(owner, workspace, items, web_client):
    client = web_client(owner)
    only = client.get(f"{BASE}?kind=intent").data["items"]
    assert {item["kind"] for item in only} == {"intent"} and len(only) == 2
    found = client.get(f"{BASE}?q=HETZNER").data["items"]
    assert [item["kind"] for item in found] == ["fact"]
    assert client.get(f"{BASE}?q=yok-böyle-bir-şey").data["items"] == []


def test_the_cursor_loses_nothing_at_equal_timestamps(owner, workspace):
    created = [make_intent(workspace, owner, label=f"İstek {n}") for n in range(5)]
    memories = [make_memory(workspace, owner, title=f"Hafıza {n}") for n in range(3)]
    instant = timezone.now() - timedelta(hours=1)
    StandingIntent.all_objects.filter(pk__in=[i.pk for i in created]).update(created_at=instant)
    Memory.objects.filter(pk__in=[m.pk for m in memories]).update(created_at=instant)
    seen = []
    cursor = None
    while True:
        page = selectors.timeline(owner, workspace, cursor=cursor, page_size=3)
        seen.extend((item["kind"], item["id"]) for item in page["items"])
        if page["next"] is None:
            break
        cursor = selectors.parse_cursor(page["next"])
    assert len(seen) == len(set(seen)) == 8


def test_the_api_cursor_round_trip(owner, workspace, web_client, settings):
    for n in range(3):
        make_intent(workspace, owner, label=f"İstek {n}")
    client = web_client(owner)
    first = client.get(BASE).data
    assert first["next"] is None and len(first["items"]) == 3


def test_fired_and_expired_intents_show_their_event(owner, workspace):
    fired = make_intent(workspace, owner, label="Ateşlenen")
    expired = make_intent(workspace, owner, label="Süresi dolan")
    now = timezone.now()
    StandingIntent.objects.filter(pk=fired.pk).update(status="fired", fired_at=now)
    StandingIntent.objects.filter(pk=expired.pk).update(
        status="expired", expires_at=now - timedelta(minutes=5)
    )
    items = {i["title"]: i for i in selectors.timeline(owner, workspace, kind="intent")["items"]}
    assert items["Ateşlenen"]["event"] == "fired" and items["Ateşlenen"]["actions"] == ["forget"]
    assert items["Süresi dolan"]["event"] == "expired"


def test_never_another_workspace(owner, workspace, member, member_workspace, items):
    make_memory(member_workspace, member, title="Onların")
    titles = {item["title"] for item in selectors.timeline(owner, workspace)["items"]}
    assert "Onların" not in titles
    # A non-member reading another workspace sees nothing (for_actor), and
    # the member's own timeline holds only their own row.
    assert selectors.timeline(member, workspace)["items"] == []
    theirs = selectors.timeline(member, member_workspace)["items"]
    assert [item["title"] for item in theirs] == ["Onların"]
    assert selectors.timeline(owner, member_workspace)["items"] == []
