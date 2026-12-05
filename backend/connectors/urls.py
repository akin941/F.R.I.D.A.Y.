from django.urls import path

from connectors.views import (
    BrowserCaptureView,
    BrowserHostDetailView,
    BrowserHostListView,
    BrowserHostRestoreView,
    ConnectorBindingDetailView,
    ConnectorBindingListView,
    ConnectorRecentReadsView,
    CredentialDetailView,
    CredentialListView,
    CredentialRestoreView,
    CredentialRotateView,
    FeedDetailView,
    FeedListView,
    FeedRestoreView,
    HomeDirectCallsView,
    HomeDirectSettingsView,
    HomeEntityCandidatesView,
    HomeEntityDetailView,
    HomeEntityListView,
)

urlpatterns = [
    path("connectors/bindings", ConnectorBindingListView.as_view(), name="connector-binding-list"),
    path("connectors/reads", ConnectorRecentReadsView.as_view(), name="connector-recent-reads"),
    # Phase 15 D4: the owner's feed list.
    path("connectors/feeds", FeedListView.as_view(), name="connector-feeds"),
    path("connectors/feeds/<uuid:feed_id>", FeedDetailView.as_view(), name="connector-feed-detail"),
    path(
        "connectors/feeds/<uuid:feed_id>/restore",
        FeedRestoreView.as_view(),
        name="connector-feed-restore",
    ),
    # Phase 17 D4: the browser allowlist and the screenshots.
    path("connectors/browser/hosts", BrowserHostListView.as_view(), name="connector-browser-hosts"),
    path(
        "connectors/browser/hosts/<uuid:host_id>",
        BrowserHostDetailView.as_view(),
        name="connector-browser-host-detail",
    ),
    path(
        "connectors/browser/hosts/<uuid:host_id>/restore",
        BrowserHostRestoreView.as_view(),
        name="connector-browser-host-restore",
    ),
    path(
        "connectors/browser/captures/<uuid:capture_id>",
        BrowserCaptureView.as_view(),
        name="connector-browser-capture",
    ),
    # Phase 15 D2: the credential vault.
    path("connectors/credentials", CredentialListView.as_view(), name="connector-credentials"),
    path(
        "connectors/credentials/<uuid:credential_id>",
        CredentialDetailView.as_view(),
        name="connector-credential-detail",
    ),
    path(
        "connectors/credentials/<uuid:credential_id>/rotate",
        CredentialRotateView.as_view(),
        name="connector-credential-rotate",
    ),
    path(
        "connectors/credentials/<uuid:credential_id>/restore",
        CredentialRestoreView.as_view(),
        name="connector-credential-restore",
    ),
    path(
        "connectors/bindings/<str:connector>",
        ConnectorBindingDetailView.as_view(),
        name="connector-binding-detail",
    ),
    # Phase 13 D11: the owner's Home Assistant entity allowlist.
    path(
        "connectors/home-assistant/entities",
        HomeEntityListView.as_view(),
        name="ha-entity-list",
    ),
    path(
        "connectors/home-assistant/entities/<uuid:entity_pk>",
        HomeEntityDetailView.as_view(),
        name="ha-entity-detail",
    ),
    path(
        "connectors/home-assistant/candidates",
        HomeEntityCandidatesView.as_view(),
        name="ha-entity-candidates",
    ),
    # Phase 13b D6/D11 (ADR-018): the direct media class's owner settings
    # and its call log.
    path(
        "connectors/home-assistant/direct",
        HomeDirectSettingsView.as_view(),
        name="ha-direct-settings",
    ),
    path(
        "connectors/home-assistant/direct/calls",
        HomeDirectCallsView.as_view(),
        name="ha-direct-calls",
    ),
]
