# ruff: noqa: F811 -- pytest fixtures imported from the views test module are redefined
"""Phase 18 D4: "Dosyadan öğren" and the learn jobs' status --
`GET/POST /api/v1/skills/learn` -- role x endpoint over the Phase 4
principals and every PAT kind (only the owner's web session), the file
rules (UTF-8 `.md`/`.txt`, <= 1 MB) and the daily cap; the job list never
carries the text. A learned version is then decided like any other."""

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile

from accounts.models import PersonalAccessToken
from skills import learn
from skills.models import SkillLearnJob
from skills.tests.helpers import BASE
from skills.tests.learn_helpers import (  # noqa: F401
    PAGE_TEXT,
    answer,
    fake_provider,
    learn_prompt,
    learned_version,
    learner_answer,
)
from skills.tests.test_views import (  # noqa: F401
    firm,
    member,
    owner,
    principals,
    workspace,
)

pytestmark = pytest.mark.django_db

LEARN = f"{BASE}/learn"

MATRIX = [
    ("owner-web", 200),
    ("kill-switched-owner", 200),
    ("owner-pat-" + PersonalAccessToken.Kind.CLI, 401),
    ("owner-pat-" + PersonalAccessToken.Kind.OPENAI, 401),
    ("owner-pat-" + PersonalAccessToken.Kind.HOOK, 401),
    ("node-secret", 401),
    ("node-voice", 401),
    ("non-owner", 403),
    ("agent", 403),
    ("anonymous", 401),
]


def _file(name="notlar.md", data=None):
    return SimpleUploadedFile(
        name, (PAGE_TEXT.encode() if data is None else data), content_type="text/markdown"
    )


ENDPOINTS = {
    "list": lambda c: c.get(LEARN),
    "upload": lambda c: c.post(LEARN, {"file": _file()}, format="multipart"),
}


@pytest.mark.parametrize("endpoint", sorted(ENDPOINTS))
@pytest.mark.parametrize(("principal", "expected"), MATRIX)
def test_role_matrix(principals, endpoint, principal, expected):
    response = ENDPOINTS[endpoint](principals(principal))
    if expected == 200:
        assert response.status_code in (200, 202), response.content
    else:
        assert response.status_code == expected, response.content
        assert not SkillLearnJob.objects.exists()


def test_a_firm_member_cannot_learn_in_the_firm(principals, firm):
    client = principals("firm-member")
    response = client.post(f"{LEARN}?workspace={firm.pk}", {"file": _file()}, format="multipart")
    assert response.status_code == 403
    assert client.get(f"{LEARN}?workspace={firm.pk}").status_code == 403
    assert not SkillLearnJob.objects.exists()


def test_the_owner_upload_starts_a_file_job(owner, web_client, workspace):
    response = web_client(owner).post(LEARN, {"file": _file()}, format="multipart")
    assert response.status_code == 202, response.content
    job = SkillLearnJob.objects.get()
    assert job.kind == "file" and job.workspace_id == workspace.pk
    assert job.sources[0]["label"] == "notlar.md" and "url" not in job.sources[0]
    assert job.source_texts == [PAGE_TEXT]
    assert response.data["status"] == "queued"
    assert "source_texts" not in response.data and PAGE_TEXT not in str(response.data)


@pytest.mark.parametrize(
    ("name", "data"),
    [
        ("notlar.pdf", PAGE_TEXT.encode()),
        ("notlar.html", PAGE_TEXT.encode()),
        ("notlar.md", "çok güzel".encode("latin-1")),
        ("notlar.md", b"abc\x00def"),
        ("notlar.md", b"   \n"),
        ("notlar.md", b"a" * (1024 * 1024 + 1)),
    ],
)
def test_unsupported_files_are_refused(owner, web_client, name, data):
    response = web_client(owner).post(LEARN, {"file": _file(name, data)}, format="multipart")
    assert response.status_code == 400, response.content
    assert response.data["code"] == "skill.learn_unsupported_file"
    assert not SkillLearnJob.objects.exists()


def test_a_long_file_is_cut_to_the_source_cap(owner, web_client, settings):
    settings.SKILLS_LEARN_SOURCE_MAX_CHARS = 1000
    response = web_client(owner).post(
        LEARN, {"file": _file("uzun.txt", ("k" * 5000).encode())}, format="multipart"
    )
    assert response.status_code == 202
    job = SkillLearnJob.objects.get()
    assert len(job.source_texts[0]) == 1000 and job.sources[0]["truncated"] is True


def test_the_daily_cap_is_429(owner, web_client, settings):
    settings.SKILLS_LEARN_PER_DAY = 1
    client = web_client(owner)
    assert client.post(LEARN, {"file": _file()}, format="multipart").status_code == 202
    response = client.post(LEARN, {"file": _file()}, format="multipart")
    assert response.status_code == 429
    assert response.data["code"] == "skill.learn_limit"
    assert SkillLearnJob.objects.count() == 1


def test_the_job_list_shows_status_and_the_proposal_never_the_text(
    owner, web_client, learn_prompt, fake_provider, learner_answer
):
    client = web_client(owner)
    client.post(LEARN, {"file": _file()}, format="multipart")
    learner_answer(answer())
    learn.build(SkillLearnJob.objects.get().pk)
    data = client.get(LEARN).data
    (job,) = data["jobs"]
    version = learned_version()
    assert job["outcome"] == "proposed" and job["status"] == "done"
    assert job["version_id"] == str(version.pk) and job["skill_id"] == str(version.skill_id)
    assert job["text_deleted"] is True and job["references"] == 1
    assert PAGE_TEXT not in str(data)
    detail = client.get(f"{BASE}/{version.skill_id}").data
    assert detail["origin"] == "learn"
    assert detail["versions"][0]["untrusted_references"] == ["references/part-01.md"]
