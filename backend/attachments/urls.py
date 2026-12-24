from django.urls import path

from attachments.views import (
    AttachmentDetailView,
    AttachmentImageView,
    AttachmentListView,
    AttachmentRestoreView,
    AttachmentStatusView,
    AttachmentToKnowledgeView,
    AttachmentTrashListView,
)

urlpatterns = [
    path("attachments", AttachmentListView.as_view(), name="attachment-list"),
    path("attachments/status", AttachmentStatusView.as_view(), name="attachment-status"),
    path("attachments/trash", AttachmentTrashListView.as_view(), name="attachment-trash-list"),
    path(
        "attachments/<uuid:attachment_id>",
        AttachmentDetailView.as_view(),
        name="attachment-detail",
    ),
    path(
        "attachments/<uuid:attachment_id>/image",
        AttachmentImageView.as_view(),
        name="attachment-image",
    ),
    path(
        "attachments/<uuid:attachment_id>/restore",
        AttachmentRestoreView.as_view(),
        name="attachment-restore",
    ),
    path(
        "attachments/<uuid:attachment_id>/to-knowledge",
        AttachmentToKnowledgeView.as_view(),
        name="attachment-to-knowledge",
    ),
]
