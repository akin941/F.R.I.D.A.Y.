"""Phase 22 D5: the model call in its helper thread -- real threads and
committed rows (`transaction=True`), but no real waiting: the one blocking
read is patched, and the model double answers when the test lets it."""

# ruff: noqa: F811 -- the fixtures are imported by name

import queue
import threading

import pytest
from django.db import connections

from assistant import attachment_turns
from assistant.models import Message
from assistant.tests.attachment_fixtures import (  # noqa: F401 -- fixtures
    ANSWER,
    answer_usage,
    conversation,
    events,
    make_row,
    models,
    reference,
    send,
)
from attachments.tests.conftest import add, add_text, owner, workspace  # noqa: F401 -- fixtures
from memory.models import MemoryExtractionJob

pytestmark = pytest.mark.django_db(transaction=True)

# Only so that a broken test ends; no passing test waits for it.
GUARD = 20


class SlowModel:
    """Answers once `release` is set; keeps the helper thread's connection."""

    def __init__(self, models):
        self.started, self.release = threading.Event(), threading.Event()
        self.connection = None
        self.request_id = None
        models.before_answer = self._wait

    def _wait(self, call):
        from core.context import request_id_var

        self.connection = connections["default"]
        self.request_id = request_id_var.get()
        self.started.set()
        assert self.release.wait(GUARD)

    def finish(self):
        self.release.set()
        for thread in threading.enumerate():
            if thread.name == attachment_turns.THREAD_NAME:
                thread.join(GUARD)
                assert not thread.is_alive()
        assert self.connection is not connections["default"]
        assert self.connection.connection is None  # closed by the thread


@pytest.fixture
def slow(models):
    make_row("local-eye", local=True)
    return SlowModel(models)


@pytest.mark.parametrize(("limit", "ends_with"), [(180, "done"), (30, "error")])
def test_a_slow_local_model(
    owner,
    workspace,
    conversation,
    web_client,
    models,
    slow,
    settings,
    monkeypatch,
    limit,
    ends_with,
):
    """The model needs 70 s: enough under 180 s, too long under the ordinary
    60 s (AI_TIMEOUT_READ wins over a shorter setting)."""
    settings.ATTACHMENT_VISION_TIMEOUT_READ = limit
    needs, clock = 70, [0]

    def next_item(items, timeout):
        assert timeout == 15
        if slow.release.is_set():
            return items.get(timeout=GUARD)
        assert slow.started.wait(GUARD)
        if clock[0] + timeout < min(needs, models.calls[0]["read_timeout"]):
            clock[0] += timeout
            raise queue.Empty
        if models.calls[0]["read_timeout"] < needs:
            models.errors["local-eye"] = "timeout"
        slow.release.set()
        return items.get(timeout=GUARD)

    monkeypatch.setattr(attachment_turns, "_next_item", next_item)
    response = send(web_client(owner), conversation, reference(add(owner, workspace)))
    sent = events(response)
    slow.finish()
    statuses = [e for e in sent if e == {"type": "status", "state": "waiting_model"}]
    assert sent[0] in statuses
    assert len(statuses) == (5 if ends_with == "done" else 4)  # at once, then every 15 s
    assert sent[-1]["type"] == ends_with
    if ends_with == "error":
        assert sent[-1]["error_type"] == "timeout"
    assert len(models.calls) == 1
    usage = answer_usage().get()
    assert usage.success is (ends_with == "done")
    # The request's context went along.
    assert slow.request_id and usage.request_id == slow.request_id
    assert Message.objects.get(role="assistant").model_usage_id == usage.pk


def test_leaving_during_a_picture_lets_the_call_finish(
    owner, workspace, conversation, web_client, slow
):
    response = send(web_client(owner), conversation, reference(add(owner, workspace)))
    next(iter(response.streaming_content))
    assert slow.started.wait(GUARD)
    response.close()
    reply = Message.objects.get(role="assistant")  # stored without waiting for the model
    assert (reply.status, reply.content) == ("failed", "")
    assert not answer_usage().exists()
    slow.finish()
    usage = answer_usage().get()
    assert (usage.purpose, usage.success, usage.is_final) == ("chat.vision", True, True)


def test_leaving_never_leaves_the_helper_waiting_on_a_full_queue(
    owner, workspace, conversation, web_client, models, slow, monkeypatch
):
    monkeypatch.setattr(attachment_turns, "QUEUE_SIZE", 1)
    monkeypatch.setattr(attachment_turns, "PUT_POLL_SECONDS", 0.01)
    models.answer = " ".join(["parça"] * 50)
    slow.release.set()
    # With consent: the conversation stays open to memory extraction.
    response = send(web_client(owner), conversation, reference(add_text(owner, workspace), True))
    body = iter(response.streaming_content)
    assert b"status" in next(body) and b"chunk" in next(body)
    response.close()
    reply = Message.objects.get(role="assistant")
    assert reply.status == "partial" and reply.content
    # No extraction reads what did arrive: no job, and the next one starts later.
    conversation.refresh_from_db()
    assert not conversation.private and conversation.last_extracted_message == reply
    assert not MemoryExtractionJob.objects.exists()
    slow.finish()  # the thread ended although nobody reads
    usage = answer_usage().get()
    assert (usage.error_type, usage.is_final) == ("client_disconnect", True)


def test_a_failure_nobody_reads_is_logged_without_content(
    owner, workspace, conversation, web_client, slow, monkeypatch, caplog
):
    def crash(self, **kwargs):
        slow._wait(None)
        raise RuntimeError("SECRET")

    monkeypatch.setattr(attachment_turns.InferenceGateway, "complete", crash)
    response = send(web_client(owner), conversation, reference(add(owner, workspace)))
    next(iter(response.streaming_content))
    assert slow.started.wait(GUARD)
    response.close()
    slow.finish()
    assert "attachment turn failed unread: RuntimeError" in caplog.text
    assert "SECRET" not in caplog.text


def test_an_answer_arrives_whole(owner, workspace, conversation, web_client, slow):
    slow.release.set()
    sent = events(send(web_client(owner), conversation, reference(add(owner, workspace))))
    slow.finish()
    assert [e["text"] for e in sent if e["type"] == "chunk"] == [ANSWER]
