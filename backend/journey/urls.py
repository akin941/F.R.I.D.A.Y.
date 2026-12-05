from django.urls import path

from journey.views import JourneyForgetView, JourneyItemView, JourneyListView, JourneyRestoreView

# `kind` is checked against the closed set in the view (an unknown kind is a 404).
urlpatterns = [
    path("journey", JourneyListView.as_view(), name="journey-list"),
    path("journey/<slug:kind>/<uuid:item_id>", JourneyItemView.as_view(), name="journey-item"),
    path(
        "journey/<slug:kind>/<uuid:item_id>/forget",
        JourneyForgetView.as_view(),
        name="journey-forget",
    ),
    path(
        "journey/<slug:kind>/<uuid:item_id>/restore",
        JourneyRestoreView.as_view(),
        name="journey-restore",
    ),
]
