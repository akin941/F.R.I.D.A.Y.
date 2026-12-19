"""Phase 22 branch 5 (brief D9, ADR-028 decision 8): a document's text into the
knowledge base. Private text must reach no model call at all, so these tests
look at what the gateway was asked to embed. The fence test, which needs a chat
turn, is in `assistant/tests/test_attachment_knowledge.py`."""

import json
import logging
from unittest import mock

import pytest
from django.db import OperationalError, connections, transaction

from ai_core.gateway import InferenceGateway
from ai_core.models import ModelProvider, ModelUsage
from attachments import pdf, services
from attachments.models import Attachment
from attachments.tests.conftest import BASE, MARKER, add, add_text, trash
from attachments.tests.pdf_files import make_pdf
from attachments.tests.test_error_reports import report
from audit.models import AuditLog
from core.channels import CHANNEL_TELEGRAM, CHANNEL_WEB
from core.owner_web import OwnerWebRequired
from core.unattended import UnattendedDenied, unattended_run
from knowledge.context import select_context_chunks
from knowledge.models import KnowledgeChunk, KnowledgeDocument
from knowledge.services import delete_document, restore_document
from knowledge.tasks import process_knowledge_document, recover_stale_knowledge_documents

pytestmark = pytest.mark.django_db

TEXT = "Kombi bakım sözleşmesi: yılda bir kez, ekim ayında."


@pytest.fixture(autouse=True)
def embedder(settings):
    settings.AI_FAKE_PROVIDER = True
    settings.AI_RETRY_BACKOFF_SECONDS = 0
    return ModelProvider.objects.create(
        name="fake-embedding-local",
        provider_type=ModelProvider.ProviderType.FAKE,
        capability=ModelProvider.Capability.EMBEDDING,
        model_id="fake-embedding-1",
        priority=0,
    )


@pytest.fixture
def embedded():
    """Every text the gateway was asked to embed, with its purpose."""
    seen = []
    real = InferenceGateway.embed

    def embed(self, *, purpose, texts, **kwargs):
        seen.append((purpose, list(texts)))
        return real(self, purpose=purpose, texts=texts, **kwargs)

    with mock.patch.object(InferenceGateway, "embed", embed):
        yield seen


@pytest.fixture
def post(owner, workspace, web_client, django_capture_on_commit_callbacks):
    """The request, and then the ingestion it queued on commit."""
    client = web_client(owner)

    def call(row, body=None, **fields):
        body = {"title": "Kombi", **fields} if body is None else body
        with django_capture_on_commit_callbacks(execute=True):
            return client.post(
                f"{BASE}/{getattr(row, 'pk', row)}/to-knowledge?workspace={workspace.pk}",
                body,
                format="json",
            )

    return call


def save(owner, row, **fields):
    return services.save_to_knowledge(
        attachment=row, actor=owner, channel=CHANNEL_WEB, **{"title": "Kombi", **fields}
    )


def refused(response, status, code):
    assert (response.status_code, response.json()["code"]) == (status, code), response.content
    nothing_created()


def nothing_created():
    assert not KnowledgeDocument.all_objects.exists()
    assert not KnowledgeChunk.objects.exists()
    assert not AuditLog.objects.filter(action="attachments.saved_to_knowledge").exists()


def retrieved(owner, workspace, query):
    """Both selectors a chat turn or an agent can use."""
    return [
        chunk
        for fused in (False, True)
        for chunk in select_context_chunks(
            actor=owner, workspace=workspace, query_text=query, fused=fused
        )
    ]


# --- private: stored, never embedded, never retrieved ----------------------------------


@pytest.mark.parametrize(
    "fields", [{}, {"sensitivity": "private"}, {"sensitivity": "private", "confirm_cloud": True}]
)
def test_private_is_the_default_and_its_text_reaches_no_model(
    owner, workspace, post, embedded, fields
):
    response = post(add_text(owner, workspace, TEXT), **fields)
    document = KnowledgeDocument.objects.get()
    assert response.status_code == 201
    assert json.loads(response.content) == {"document_id": str(document.pk)}
    assert (document.sensitivity, document.status) == ("private", "ready")
    assert (document.source_type, document.title) == ("pasted_text", "Kombi")
    assert document.raw_text == TEXT and document.created_by == owner
    assert document.workspace == workspace

    # The worker, the recovery scan, and a trip through the trash.
    KnowledgeDocument.objects.update(status="pending", updated_at="2026-01-01T00:00:00Z")
    assert recover_stale_knowledge_documents() == 1
    process_knowledge_document(str(document.pk))
    delete_document(document=document, actor=owner, channel=CHANNEL_WEB)
    restore_document(document=document, actor=owner, channel=CHANNEL_WEB)
    document.refresh_from_db()
    assert (document.sensitivity, document.status) == ("private", "ready")

    assert embedded == [] and not ModelUsage.objects.exists()
    [chunk] = KnowledgeChunk.objects.all()
    assert chunk.embedding is None
    assert retrieved(owner, workspace, "Kombi bakım sözleşmesi") == []
    # Retrieval embedded the question; the document's text never.
    assert {purpose for purpose, _ in embedded} == {"knowledge.retrieval"}
    assert TEXT not in str(embedded)


# --- normal: only with the second confirmation -----------------------------------------


@pytest.mark.parametrize("fields", [{}, {"confirm_cloud": False}])
def test_normal_without_the_confirmation_creates_nothing(owner, workspace, post, embedded, fields):
    response = post(add_text(owner, workspace, TEXT), sensitivity="normal", **fields)
    refused(response, 409, "attachment_cloud_confirm_required")
    assert embedded == []


def test_normal_with_the_confirmation_is_ingested_as_usual(
    owner, workspace, post, embedded, embedder
):
    response = post(add_text(owner, workspace, TEXT), sensitivity="normal", confirm_cloud=True)
    assert response.status_code == 201
    document = KnowledgeDocument.objects.get()
    assert (document.sensitivity, document.status) == ("normal", "ready")
    assert embedded == [("knowledge.embedding", [TEXT])]
    [chunk] = document.chunks.all()
    assert chunk.embedding is not None and chunk.embedding_provider == embedder
    assert retrieved(owner, workspace, "Kombi bakım sözleşmesi") == [chunk, chunk]


@pytest.mark.parametrize("confirm", [None, 1, "true"])
def test_the_service_wants_a_real_yes(owner, workspace, confirm):
    row = add_text(owner, workspace)
    with pytest.raises(services.AttachmentCloudConfirmRequired):
        save(owner, row, sensitivity="normal", confirm_cloud=confirm)
    nothing_created()


# --- what the request must say ---------------------------------------------------------


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"title": " "},
        {"title": "x" * 256},
        {"title": "a\x00b"},
        {"title": "x", "sensitivity": "public"},
        {"title": "x", "sensitivity": None},
        {"title": "x", "confirm_cloud": "maybe"},
        {"title": "x", "confirm_cloud": None},
        ["title"],
    ],
)
def test_a_bad_request_creates_nothing_and_no_title_is_made_up(owner, workspace, post, body):
    refused(post(add_text(owner, workspace), body), 400, "invalid")


def test_another_body_type_is_refused(owner, workspace, web_client):
    url = f"{BASE}/{add_text(owner, workspace).pk}/to-knowledge?workspace={workspace.pk}"
    response = web_client(owner).post(url, {"title": "x"}, format="multipart")
    refused(response, 415, "unsupported_media_type")


# --- which attachment ------------------------------------------------------------------


def test_a_picture_is_not_a_document(owner, workspace, post):
    refused(post(add(owner, workspace)), 400, "attachment_not_a_document")


def test_a_trashed_document_is_not_found_until_it_is_restored(owner, workspace, post):
    row = trash(owner, add_text(owner, workspace))
    refused(post(row), 404, "attachment_not_found")
    refused(post(trash(owner, add(owner, workspace))), 404, "attachment_not_found")
    services.restore_attachment(attachment=row, actor=owner, channel=CHANNEL_WEB)
    assert post(row).status_code == 201


def test_a_document_someone_else_added_is_not_found(owner, workspace, other, post):
    row = add_text(owner, workspace)
    Attachment.objects.filter(pk=row.pk).update(created_by=other)
    refused(post(row), 404, "attachment_not_found")


def test_the_same_text_twice_is_one_document(owner, workspace, post):
    row = add_text(owner, workspace, TEXT)
    assert post(row).status_code == 201
    # Another file, another choice: still the same text.
    again = post(add_text(owner, workspace, f"{TEXT} \n"), sensitivity="normal", confirm_cloud=True)
    assert (again.status_code, again.json()["code"]) == (400, "knowledge.duplicate")
    document = KnowledgeDocument.objects.get()
    assert document.sensitivity == "private"
    assert AuditLog.objects.filter(action="attachments.saved_to_knowledge").count() == 1


def test_the_knowledge_size_limit_holds(owner, workspace, post, settings):
    settings.KNOWLEDGE_MAX_UPLOAD_BYTES = 10
    refused(post(add_text(owner, workspace, TEXT)), 400, "knowledge.invalid_upload")


def test_a_cut_document_is_saved_as_it_was_stored(owner, workspace, post, settings):
    settings.ATTACHMENT_TEXT_MAX_CHARS = 20
    row = add_text(owner, workspace, TEXT)
    assert row.truncated and post(row).status_code == 201
    assert KnowledgeDocument.objects.get().raw_text == TEXT[:20]
    assert AuditLog.objects.get(action="attachments.saved_to_knowledge").metadata["truncated"]


def test_a_pdf_is_saved_as_its_text(owner, workspace, post):
    row = add(
        owner, workspace, make_pdf("Birinci", "İkinci"), name="a.pdf", declared_type=services.PDF
    )
    with mock.patch.object(pdf, "_run_child", side_effect=AssertionError):  # already text
        assert post(row).status_code == 201
    document = KnowledgeDocument.objects.get()
    assert (document.raw_text, document.mime_type) == ("Birinci\n\nİkinci", "text/plain")


# --- the service is its own door -------------------------------------------------------


def test_the_service_refuses_other_callers(owner, workspace, other, settings):
    row = add_text(owner, workspace)

    def call(actor=owner, channel=CHANNEL_WEB):
        return services.save_to_knowledge(
            attachment=row, actor=actor, channel=channel, title="Kombi"
        )

    with pytest.raises(OwnerWebRequired):
        call(channel=CHANNEL_TELEGRAM)
    with pytest.raises(OwnerWebRequired):
        call(actor=other)
    denied = []
    with (
        unattended_run("run", allowed_purposes=frozenset(), on_denied=denied.append),
        pytest.raises(UnattendedDenied),
    ):
        call()
    assert len(denied) == 1
    settings.ATTACHMENTS_ENABLED = False
    with pytest.raises(services.AttachmentsDisabled):
        call()
    nothing_created()


# --- trash and purge at the same moment, and later -------------------------------------


def test_a_row_trashed_after_it_was_read_is_not_found(owner, workspace):
    row = add_text(owner, workspace)
    trash(owner, row)  # `row` still looks live
    assert row.deleted_at is None
    with pytest.raises(services.AttachmentNotFound):
        save(owner, row)
    nothing_created()


@pytest.mark.django_db(transaction=True)
def test_the_row_is_locked_until_the_copy_is_stored(owner, workspace):
    row = add_text(owner, workspace)
    second = connections.create_connection("default")

    def try_row():
        with second.cursor() as cursor:
            cursor.execute(
                "SELECT 1 FROM attachments_attachment WHERE id = %s FOR UPDATE NOWAIT", [row.pk]
            )
            return cursor.fetchone()

    def blocked(**kwargs):
        with pytest.raises(OperationalError):
            try_row()
        return real(**kwargs)

    real = services.create_pasted_text_document
    try:
        with mock.patch.object(services, "create_pasted_text_document", side_effect=blocked) as it:
            save(owner, row)
        it.assert_called_once()
        assert try_row() == (1,)
    finally:
        second.close()


def test_a_failure_after_the_copy_leaves_no_copy(owner, workspace):
    row = add_text(owner, workspace)
    with (
        mock.patch.object(services, "_audit", side_effect=RuntimeError("planted")),
        pytest.raises(RuntimeError),
    ):
        save(owner, row)
    nothing_created()


def test_the_copy_outlives_the_attachment(owner, workspace, post):
    row = add_text(owner, workspace, TEXT)
    post(row, sensitivity="normal", confirm_cloud=True)
    trash(owner, row)
    with transaction.atomic():
        gone = Attachment.all_objects.select_for_update().get(pk=row.pk)
        assert services.purge_trashed_attachment(gone, reason="retention")
    document = KnowledgeDocument.objects.get()
    assert document.raw_text == TEXT and document.status == "ready"
    assert len(retrieved(owner, workspace, "Kombi bakım")) == 2


# --- D14: nothing about the content in a record ----------------------------------------


def test_no_record_names_the_title_the_label_or_the_text(owner, workspace, post, caplog):
    row = add_text(owner, workspace, f"metin {MARKER}", name=f"{MARKER}.txt")
    with caplog.at_level(logging.DEBUG):
        assert post(row, title=f"{MARKER} 409", sensitivity="normal").status_code == 409
        assert post(
            row, title=f"{MARKER} başlık", sensitivity="normal", confirm_cloud=True
        ).status_code == 201  # fmt: skip
        assert post(row, title=f"{MARKER} yine").status_code == 400
    document = KnowledgeDocument.objects.get()
    saved = AuditLog.objects.get(action="attachments.saved_to_knowledge")
    assert saved.metadata == {
        "attachment_id": str(row.pk),
        "document_id": str(document.pk),
        "kind": "document",
        "content_type": "text/plain",
        "size": row.size,
        "sha256": row.sha256,
        "page_count": None,
        "char_count": row.char_count,
        "sensitivity": "normal",
        "cloud_allowed": True,
        "truncated": False,
    }
    assert (saved.actor, saved.workspace) == (owner, workspace)
    assert AuditLog.objects.filter(action="knowledge.uploaded").count() == 1
    records = json.dumps(list(AuditLog.objects.values_list("action", "metadata")), default=str)
    records += json.dumps(list(ModelUsage.objects.values()), default=str)
    records += "\n".join(
        record.getMessage() for record in caplog.records if record.name != "django.db.backends"
    )
    assert MARKER not in records


def test_a_crash_while_saving_reports_no_content(owner, workspace):
    row = add_text(owner, workspace, f"metin {MARKER}", name=f"{MARKER}.txt")
    with mock.patch("knowledge.services._create_chunks", side_effect=RuntimeError("planted")):
        assert MARKER not in report(lambda: save(owner, row, title=MARKER))
        # The same crash with Sentry's default: the search would find it.
        assert MARKER in report(
            lambda: save(owner, row, title=MARKER), include_local_variables=True
        )
