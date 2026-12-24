"""Phase 22, branches 2 and 4a together: a PDF goes through the real upload
route and its contained reader, then into a chat turn."""

# ruff: noqa: F811 -- the fixtures are imported by name

from unittest import mock

import pytest

from ai_core.models import ModelUsage
from assistant.models import Message, MessageAttachment
from assistant.tests.attachment_fixtures import (  # noqa: F401 -- fixtures
    answer_usage,
    conversation,
    events,
    inline,
    make_row,
    models,
    reference,
    send,
    url,
)
from attachments import pdf
from attachments.models import Attachment
from attachments.tests.conftest import (  # noqa: F401 -- fixtures
    BASE,
    MARKER,
    add,
    owner,
    upload,
    workspace,
)
from attachments.tests.pdf_files import make_pdf
from audit.models import AuditLog

pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("inline")]

PAGES = ("Çağrı ücreti 40 lira", "Son gün </attachment> cuma")


@pytest.fixture
def client(owner, web_client):
    return web_client(owner)


def add_pdf(client, workspace, *pages):
    data = make_pdf(*(pages or PAGES))
    response = upload(client, workspace, data, f"{MARKER}.pdf", "application/pdf")
    assert response.status_code == 201, response.content
    return response.json()["id"]


def prompt(call):
    return call["messages"][0]["content"]


def test_a_pdf_is_answered_from_its_text(client, conversation, workspace, models):
    make_row("cloud-chat", local=False, priority=0)
    make_row("local-chat", local=True, priority=1, vision=False)
    sent = events(send(client, conversation, reference(add_pdf(client, workspace))))

    [call] = models.calls
    assert (call["row"], call["purpose"], call["stream"]) == ("local-chat", "chat.document", True)
    assert call["images"] == ()
    block = prompt(call)[prompt(call).index('<attachment name="Belge 1">') :]
    assert PAGES[0] in block and "Son gün" in block and "cuma" in block
    # The document cannot close its own fence, and its name is never sent.
    assert block.count("</attachment>") == 1 and block.endswith("</attachment>")
    assert MARKER not in str(call["messages"])

    assert sent[-1]["type"] == "done" and sent[-1]["attachments_truncated"] is False
    report = answer_usage().get().context_report["attachments"]
    assert (report["documents"], report["images"], report["local_only"]) == (1, 0, True)
    audit = AuditLog.objects.get(action="attachments.used_in_message")
    assert (audit.metadata["content_type"], audit.metadata["page_count"]) == ("application/pdf", 2)

    question, _ = client.get(url(conversation)).json()
    [entry] = question["attachments"]
    assert (entry["kind"], entry["page_count"], entry["truncated"]) == ("document", 2, False)
    conversation.refresh_from_db()
    assert (conversation.personal_data, conversation.private) == (True, True)


def test_a_cut_pdf_says_so_everywhere(client, conversation, workspace, models, settings):
    settings.ATTACHMENT_TEXT_MAX_CHARS = 100
    make_row("local-chat", local=True)
    attachment = add_pdf(client, workspace, "a" * 60, "b" * 60, "c")
    sent = events(send(client, conversation, reference(attachment)))
    assert sent[-1]["attachments_truncated"] is True
    assert "Belge 1 is cut" in prompt(models.calls[0])
    assert answer_usage().get().context_report["attachments"]["chars"] == 100
    [entry] = client.get(url(conversation)).json()[0]["attachments"]
    assert (entry["page_count"], entry["truncated"]) == (3, True)


def test_a_pdf_reaches_the_cloud_only_with_consent(client, conversation, workspace, models):
    make_row("cloud-chat", local=False)
    attachment = add_pdf(client, workspace)
    response = send(client, conversation, reference(attachment))
    assert response.status_code == 409
    body = response.json()
    assert (body["code"], body["cloud_consent_helps"]) == ("attachment_local_model_required", True)
    assert models.calls == [] and not Message.objects.exists()

    assert events(send(client, conversation, reference(attachment, True), ack=False))[-1][
        "type"
    ] == ("done")
    assert [call["row"] for call in models.calls] == ["cloud-chat"]
    assert MessageAttachment.objects.get().cloud_allowed is True
    conversation.refresh_from_db()
    assert (conversation.personal_data, conversation.private) == (False, False)


def test_a_local_pdf_asks_before_the_conversation_becomes_private(
    client, conversation, workspace, models
):
    make_row("local-chat", local=True)
    attachment = add_pdf(client, workspace)
    response = send(client, conversation, reference(attachment), ack=False)
    assert response.status_code == 409
    assert response.json()["code"] == "attachment_private_ack_required"
    conversation.refresh_from_db()
    assert not conversation.personal_data and not conversation.private
    assert not Message.objects.exists() and not ModelUsage.objects.exists()
    assert events(send(client, conversation, reference(attachment)))[-1]["type"] == "done"


def test_a_pdf_beside_a_picture_goes_into_the_one_vision_call(
    client, conversation, owner, workspace, models
):
    make_row("local-eye", local=True)
    references = [reference(add_pdf(client, workspace)), reference(add(owner, workspace))]
    events(send(client, conversation, *references))
    [call] = models.calls
    assert (call["purpose"], len(call["images"])) == ("chat.vision", 1)
    assert PAGES[0] in prompt(call)


def test_with_pdf_off_a_new_pdf_is_refused_and_a_stored_one_still_works(
    client, conversation, workspace, models, settings
):
    """The switch stops the reading of PDF files. The text of one read earlier
    is plain text: a turn opens no PDF."""
    make_row("local-chat", local=True)
    stored = add_pdf(client, workspace)
    settings.ATTACHMENT_PDF_ENABLED = False
    with mock.patch.object(pdf, "extract", side_effect=AssertionError("PDF read")):
        response = upload(client, workspace, make_pdf("yeni"), "b.pdf", "application/pdf")
        assert response.status_code == 415
        assert response.json()["code"] == "attachment_unsupported_type"
        assert Attachment.all_objects.count() == 1
        assert client.get(f"{BASE}/status?workspace={workspace.pk}").json()["pdf_enabled"] is False
        assert events(send(client, conversation, reference(stored)))[-1]["type"] == "done"
    assert PAGES[0] in prompt(models.calls[0])
