# ruff: noqa: F811 -- pytest fixtures imported from the chat-read and fetch tests are redefined
"""Phase 18 D4: `/öğren <url>` end to end against the fake web of
`test_web_fetch` (no network) and the real chat view.

- `ToolCallContext.result_max_chars` reaches the `web_fetch` bridge only
  through the learn opt-in: `_fit` honours it (capped at
  `SKILLS_LEARN_SOURCE_MAX_CHARS`), `perform_read` skips its 8000 cut and
  returns the structured result, and the `connector.read` audit row records
  the real size.
- The turn makes no gateway call at all (no router, no chat completion):
  the page text never reaches a chat prompt; only the extracted `text` is
  stored in the learn job, with its sha256.
- Rule (a) only: a URL a page listed earlier in the conversation is not
  admitted; binding off, voice, no URL and too many URLs get Friday's
  templates and nothing is fetched."""

import json

import pytest

from assistant import learn as chat_learn
from assistant.models import Message
from audit.models import AuditLog
from connectors import web_provenance
from connectors.bridges import web_fetch
from connectors.models import WebSeenUrl
from connectors.tests.test_chat_reads import (  # noqa: F401 -- pytest fixtures
    _post,
    ai,
    calls,
    conversation,
    local_provider,
)
from connectors.tests.test_web_fetch import PAGE_URL, net, on  # noqa: F401 -- pytest fixtures
from core.channels import CHANNEL_WEB
from skills import ports
from skills.models import SkillLearnJob
from tools.registry import ToolCallContext, get_read_tool

pytestmark = pytest.mark.django_db

BIG_URL = "https://example.org/big"


@pytest.fixture
def big_page(net):
    paragraphs = "".join(f"<p>{'kelime ' * 150} {i}</p>" for i in range(80))
    net.page("example.org", "/big", f"<html><body><article><h1>Uzun</h1>{paragraphs}</article>")
    return BIG_URL


def _learn_fetch(workspace, owner, url, *, max_chars):
    return get_read_tool("web_fetch").execute(
        workspace=workspace,
        actor=owner,
        args={"url": url},
        channel=CHANNEL_WEB,
        context=ToolCallContext(source_text=url, result_max_chars=max_chars),
    )


# --- the plumbing ------------------------------------------------------------------


def test_the_opt_in_returns_the_structured_result_uncut(on, workspace, owner, big_page, settings):
    result = _learn_fetch(workspace, owner, big_page, max_chars=40000)
    assert result.text == ""
    data = result.structured
    assert len(data["text"]) > settings.CONNECTOR_RESULT_MAX_CHARS
    serialized = json.dumps(data, ensure_ascii=False, sort_keys=True, default=str)
    assert len(serialized) <= 40000
    assert result.size == len(serialized)
    row = AuditLog.objects.filter(action="connector.read").latest("created_at")
    assert row.metadata["size"] == len(serialized) and row.metadata["learn"] is True
    assert row.metadata["outcome"] == "ok"
    assert big_page not in json.dumps(row.metadata)


def test_the_opt_in_is_capped_at_the_learn_source_limit(on, workspace, owner, big_page, settings):
    settings.SKILLS_LEARN_SOURCE_MAX_CHARS = 12000
    result = _learn_fetch(workspace, owner, big_page, max_chars=10**6)
    serialized = json.dumps(result.structured, ensure_ascii=False, sort_keys=True, default=str)
    assert len(serialized) <= 12000 and result.structured["truncated"] is True
    assert result.truncated is True


def test_without_the_opt_in_the_read_is_unchanged(on, workspace, owner, big_page, settings):
    result = get_read_tool("web_fetch").execute(
        workspace=workspace,
        actor=owner,
        args={"url": big_page},
        channel=CHANNEL_WEB,
        context=ToolCallContext(source_text=big_page),
    )
    assert result.structured is None
    assert len(result.text) <= settings.CONNECTOR_RESULT_MAX_CHARS


def test_result_limit_defaults_to_the_connector_cap(settings):
    assert web_fetch.result_limit(None) == settings.CONNECTOR_RESULT_MAX_CHARS
    assert web_fetch.result_limit(ToolCallContext()) == settings.CONNECTOR_RESULT_MAX_CHARS
    assert web_fetch.result_limit(ToolCallContext(result_max_chars=50000)) == 40000


# --- the chat turn -------------------------------------------------------------------


def test_learn_turn_reads_the_page_and_starts_a_job_with_no_model_call(
    on, owner, local_provider, calls, conversation, web_client, net
):
    events = _post(web_client(owner), conversation, content=f"/öğren {PAGE_URL}")

    assert events[-1]["type"] == "done"
    # No router, no argument call, no chat completion: nothing reached a model.
    assert calls == []
    assert [r.headers["host"] for r in net.requests] == ["example.org"]
    job = SkillLearnJob.objects.get()
    (text,) = job.source_texts
    # Only the extracted text: no links, no JSON.
    assert "Ankara Kalesi" in text and "example.net/more" not in text
    assert not text.lstrip().startswith("{")
    (meta,) = job.sources
    assert meta["url"] == PAGE_URL and meta["label"] == PAGE_URL
    assert meta["sha256"] == ports.text_sha256(text)
    reply = Message.objects.get(role="assistant")
    assert reply.content == chat_learn.REPLY_STARTED
    assert reply.route == chat_learn.LEARN_ROUTE
    assert reply.connector_reads[0]["tool"] == "web_fetch"
    assert reply.connector_reads[0]["mode"] == "learn"
    user = Message.objects.get(role="user")
    assert user.intent == Message.Intent.CONNECTOR_READ
    assert user.intent_payload["learn"] is True and user.intent_payload["outcome"] == "started"
    assert user.intent_payload["learn_job"] == str(job.pk)
    # Rule (a) only: nothing is recorded as "seen" for later turns.
    assert not WebSeenUrl.objects.exists()


def test_the_alias_and_up_to_three_urls(
    on, owner, local_provider, calls, conversation, web_client, net
):
    net.page("example.org", "/b", "<html><body><p>İkinci sayfa metni.</p></body></html>")
    _post(
        web_client(owner),
        conversation,
        content=f"/learn {PAGE_URL} https://example.org/b",
    )
    job = SkillLearnJob.objects.get()
    assert [s["url"] for s in job.sources] == [PAGE_URL, "https://example.org/b"]
    assert calls == []


def test_a_page_listed_link_is_not_admitted(on, workspace, owner, conversation, net):
    # A web result of this conversation listed the link (rule (b)) ...
    web_provenance.remember_urls(
        workspace,
        ["https://example.net/more"],
        ToolCallContext(conversation_id=str(conversation.id)),
        source="fetch",
    )
    # ... but the owner's message does not carry it: refused, nothing fetched.
    turn = chat_learn.run_learn_turn(
        conversation,
        actor=owner,
        content="/öğren şu linki",
        rest="https://example.net/more",
        channel=CHANNEL_WEB,
        input_mode=Message.InputMode.TEXT,
    )
    assert turn.outcome == "url_not_provided"
    assert turn.reply == web_provenance.NOT_PROVIDED_REPLY
    assert net.requests == []
    assert not SkillLearnJob.objects.exists()


@pytest.mark.parametrize(
    ("content", "reply", "outcome"),
    [
        ("/öğren", chat_learn.REPLY_NO_URL, "no_url"),
        (
            "/öğren https://example.org/1 https://example.org/2 https://example.org/3 "
            "https://example.org/4",
            chat_learn.REPLY_TOO_MANY,
            "too_many_urls",
        ),
    ],
)
def test_templates_without_a_fetch(
    on, owner, local_provider, calls, conversation, web_client, net, content, reply, outcome
):
    _post(web_client(owner), conversation, content=content)
    assert Message.objects.get(role="assistant").content == reply
    assert Message.objects.get(role="user").intent_payload["outcome"] == outcome
    assert net.requests == [] and calls == []
    assert not SkillLearnJob.objects.exists()


def test_with_the_binding_off_the_reply_says_where_to_enable_it(
    owner, local_provider, calls, conversation, web_client, net
):
    _post(web_client(owner), conversation, content=f"/öğren {PAGE_URL}")
    assert Message.objects.get(role="assistant").content == chat_learn.REPLY_WEB_OFF
    assert net.requests == [] and calls == []
    assert not SkillLearnJob.objects.exists()


def test_a_voice_turn_reads_nothing(on, owner, conversation, net):
    turn = chat_learn.run_learn_turn(
        conversation,
        actor=owner,
        content=f"/öğren {PAGE_URL}",
        rest=PAGE_URL,
        channel=CHANNEL_WEB,
        input_mode=Message.InputMode.VOICE,
    )
    assert turn.reply == chat_learn.REPLY_WEB_ONLY
    assert net.requests == [] and not SkillLearnJob.objects.exists()


def test_a_non_web_channel_reads_nothing(on, owner, conversation, net):
    turn = chat_learn.run_learn_turn(
        conversation,
        actor=owner,
        content=f"/öğren {PAGE_URL}",
        rest=PAGE_URL,
        channel="cli",
        input_mode=Message.InputMode.TEXT,
    )
    assert turn.reply == chat_learn.REPLY_WEB_ONLY
    assert net.requests == [] and not SkillLearnJob.objects.exists()


def test_the_daily_cap_is_checked_before_any_fetch(
    on, owner, local_provider, conversation, web_client, net, settings
):
    settings.SKILLS_LEARN_PER_DAY = 1
    client = web_client(owner)
    _post(client, conversation, content=f"/öğren {PAGE_URL}")
    _post(client, conversation, content=f"/öğren {PAGE_URL}")
    assert len(net.requests) == 1
    replies = list(
        Message.objects.filter(role="assistant")
        .order_by("created_at")
        .values_list("content", flat=True)
    )
    assert replies == [chat_learn.REPLY_STARTED, chat_learn.REPLY_DAILY_CAP]


def test_split_learn_prefix():
    assert chat_learn.split_learn_prefix("/öğren https://a.example") == (True, "https://a.example")
    assert chat_learn.split_learn_prefix("/LEARN  x") == (True, "x")
    assert chat_learn.split_learn_prefix("/ogren") == (True, "")
    assert chat_learn.split_learn_prefix("/öğrenci var") == (False, "/öğrenci var")
    assert chat_learn.split_learn_prefix("bunu /öğren") == (False, "bunu /öğren")
