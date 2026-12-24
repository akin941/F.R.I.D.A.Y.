"""Mounted by the composition root under `/api/v1/workshop/` only while the
pack is installed (`config/urls.py`)."""

from django.urls import path

from apps.modules.workshop.views import (
    BuildDetailView,
    BuildListView,
    BuildRestoreView,
    BuildTrashView,
    StatusView,
    TrashListView,
    VersionDetailView,
    VersionListView,
    VersionRevertView,
)
from apps.modules.workshop.views_calls import CallDetailView, CallListView, ReceiptView

urlpatterns = [
    path("status", StatusView.as_view(), name="workshop-status"),
    path("builds", BuildListView.as_view(), name="workshop-build-list"),
    path("builds/trash", TrashListView.as_view(), name="workshop-build-trash-list"),
    path("builds/<uuid:build_id>", BuildDetailView.as_view(), name="workshop-build-detail"),
    path("builds/<uuid:build_id>/trash", BuildTrashView.as_view(), name="workshop-build-trash"),
    path(
        "builds/<uuid:build_id>/restore", BuildRestoreView.as_view(), name="workshop-build-restore"
    ),
    path(
        "builds/<uuid:build_id>/versions",
        VersionListView.as_view(),
        name="workshop-version-list",
    ),
    path(
        "builds/<uuid:build_id>/versions/<int:number>",
        VersionDetailView.as_view(),
        name="workshop-version-detail",
    ),
    path(
        "builds/<uuid:build_id>/versions/<int:number>/revert",
        VersionRevertView.as_view(),
        name="workshop-version-revert",
    ),
    path("calls", CallListView.as_view(), name="workshop-call-list"),
    path("calls/<uuid:call_id>", CallDetailView.as_view(), name="workshop-call-detail"),
    path(
        "builds/<uuid:build_id>/receipt",
        ReceiptView.as_view(),
        name="workshop-build-receipt",
    ),
]

# Branch 2b: the mesh and the exports (views_export.py).
from apps.modules.workshop.views_export import (  # noqa: E402
    VersionJsonView,
    VersionMeshView,
    VersionStlView,
)

urlpatterns += [
    path(
        "builds/<uuid:build_id>/versions/<int:number>/mesh",
        VersionMeshView.as_view(),
        name="workshop-version-mesh",
    ),
    path(
        "builds/<uuid:build_id>/versions/<int:number>/export.stl",
        VersionStlView.as_view(),
        name="workshop-version-export-stl",
    ),
    path(
        "builds/<uuid:build_id>/versions/<int:number>/export.json",
        VersionJsonView.as_view(),
        name="workshop-version-export-json",
    ),
]

# Phase 7b branch 1: the voice drafts (views_drafts.py).
from apps.modules.workshop.views_drafts import (  # noqa: E402
    DraftDetailView,
    DraftDismissView,
    DraftListView,
)

urlpatterns += [
    path("drafts", DraftListView.as_view(), name="workshop-draft-list"),
    path("drafts/<uuid:draft_id>", DraftDetailView.as_view(), name="workshop-draft-detail"),
    path(
        "drafts/<uuid:draft_id>/dismiss",
        DraftDismissView.as_view(),
        name="workshop-draft-dismiss",
    ),
]

# Phase 7b branch 3: the pictures (views_references.py).
from apps.modules.workshop.views_references import (  # noqa: E402
    ReferenceImageView,
    ReferenceListView,
    ReferenceRestoreView,
    ReferenceTrashListView,
    ReferenceTrashView,
)

urlpatterns += [
    path("references", ReferenceListView.as_view(), name="workshop-reference-list"),
    path(
        "references/trash", ReferenceTrashListView.as_view(), name="workshop-reference-trash-list"
    ),
    path(
        "references/<uuid:reference_id>/image",
        ReferenceImageView.as_view(),
        name="workshop-reference-image",
    ),
    path(
        "references/<uuid:reference_id>/trash",
        ReferenceTrashView.as_view(),
        name="workshop-reference-trash",
    ),
    path(
        "references/<uuid:reference_id>/restore",
        ReferenceRestoreView.as_view(),
        name="workshop-reference-restore",
    ),
]

# Phase 7b branch 5: the studio finish (views_finish.py) and "from the media
# library" (views_references.py).
from apps.modules.workshop.views_finish import FinishListView, FinishRequestView  # noqa: E402
from apps.modules.workshop.views_references import ReferenceFromMediaView  # noqa: E402

urlpatterns += [
    path(
        "references/from-media",
        ReferenceFromMediaView.as_view(),
        name="workshop-reference-from-media",
    ),
    path(
        "builds/<uuid:build_id>/versions/<int:number>/finish",
        FinishRequestView.as_view(),
        name="workshop-version-finish",
    ),
    path(
        "builds/<uuid:build_id>/finishes",
        FinishListView.as_view(),
        name="workshop-build-finishes",
    ),
]
