"""Phase 12 D8: `/api/v1/assistant/wake-routes`; Phase 17 D6:
`/api/v1/assistant/search` (mounted by `config.urls`)."""

from django.urls import path

from assistant.search_views import SessionSearchView
from assistant.wake_views import WakeAliasCreateView, WakeAliasDetailView, WakeRouteListView

urlpatterns = [
    path("search", SessionSearchView.as_view(), name="assistant-session-search"),
    path("wake-routes", WakeRouteListView.as_view(), name="assistant-wake-routes"),
    path("wake-routes/aliases", WakeAliasCreateView.as_view(), name="assistant-wake-aliases"),
    path(
        "wake-routes/aliases/<uuid:alias_id>",
        WakeAliasDetailView.as_view(),
        name="assistant-wake-alias-detail",
    ),
]
