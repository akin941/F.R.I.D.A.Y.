from django.urls import path

from flows.views import (
    FlowDetailView,
    FlowDraftView,
    FlowEventKindsView,
    FlowListView,
    FlowPollResetView,
    FlowRestoreView,
    FlowRunCancelView,
    FlowRunDetailView,
    FlowRunListView,
    FlowSubflowTargetsView,
    FlowTrashListView,
    FlowVersionApproveView,
    FlowVersionListView,
    FlowVersionRetireView,
    FlowVersionReviewView,
    FlowWebhookSecretView,
    FlowWebhookView,
)

urlpatterns = [
    path("flows", FlowListView.as_view(), name="flows"),
    path("flows/draft", FlowDraftView.as_view(), name="flow-draft"),
    path("flows/trash", FlowTrashListView.as_view(), name="flow-trash"),
    path("flows/event-kinds", FlowEventKindsView.as_view(), name="flow-event-kinds"),
    path("flows/subflow-targets", FlowSubflowTargetsView.as_view(), name="flow-subflow-targets"),
    path("flows/<uuid:flow_id>/restore", FlowRestoreView.as_view(), name="flow-restore"),
    path("flows/runs/<uuid:run_id>", FlowRunDetailView.as_view(), name="flow-run-detail"),
    path("flows/hooks/<uuid:flow_id>", FlowWebhookView.as_view(), name="flow-webhook"),
    path(
        "flows/<uuid:flow_id>/webhook-secret",
        FlowWebhookSecretView.as_view(),
        name="flow-webhook-secret",
    ),
    path("flows/<uuid:flow_id>/poll/reset", FlowPollResetView.as_view(), name="flow-poll-reset"),
    path("flows/runs/<uuid:run_id>/cancel", FlowRunCancelView.as_view(), name="flow-run-cancel"),
    path("flows/<uuid:flow_id>", FlowDetailView.as_view(), name="flow-detail"),
    path("flows/<uuid:flow_id>/versions", FlowVersionListView.as_view(), name="flow-versions"),
    path("flows/<uuid:flow_id>/runs", FlowRunListView.as_view(), name="flow-runs"),
    path(
        "flows/<uuid:flow_id>/versions/<uuid:version_id>/review",
        FlowVersionReviewView.as_view(),
        name="flow-version-review",
    ),
    path(
        "flows/<uuid:flow_id>/versions/<uuid:version_id>/approve",
        FlowVersionApproveView.as_view(),
        name="flow-version-approve",
    ),
    path(
        "flows/<uuid:flow_id>/versions/<uuid:version_id>/retire",
        FlowVersionRetireView.as_view(),
        name="flow-version-retire",
    ),
]
