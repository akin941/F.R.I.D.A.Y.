from django.urls import path

from intents.views import (
    IntentCancelView,
    IntentDetailView,
    IntentKindsView,
    IntentListView,
    IntentRestoreView,
)

urlpatterns = [
    path("intents", IntentListView.as_view(), name="intent-list"),
    path("intents/kinds", IntentKindsView.as_view(), name="intent-kinds"),
    path("intents/<uuid:intent_id>", IntentDetailView.as_view(), name="intent-detail"),
    path("intents/<uuid:intent_id>/cancel", IntentCancelView.as_view(), name="intent-cancel"),
    path("intents/<uuid:intent_id>/restore", IntentRestoreView.as_view(), name="intent-restore"),
]
