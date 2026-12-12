from django.urls import path

from media.views import (
    ImageDetailView,
    ImageKeepView,
    ImageListView,
    ImageRestoreView,
    ImageTrashView,
    MediaOptionsView,
    ReferenceDetailView,
)

urlpatterns = [
    path("media/images", ImageListView.as_view(), name="media-image-list"),
    path("media/options", MediaOptionsView.as_view(), name="media-options"),
    path("media/images/<uuid:image_id>", ImageDetailView.as_view(), name="media-image-detail"),
    path("media/images/<uuid:image_id>/keep", ImageKeepView.as_view(), name="media-image-keep"),
    path("media/images/<uuid:image_id>/trash", ImageTrashView.as_view(), name="media-image-trash"),
    path(
        "media/images/<uuid:image_id>/restore",
        ImageRestoreView.as_view(),
        name="media-image-restore",
    ),
    # Phase 7b D10: a reference picture's bytes, for the image card.
    path(
        "media/references/<uuid:reference_id>",
        ReferenceDetailView.as_view(),
        name="media-reference-detail",
    ),
]
