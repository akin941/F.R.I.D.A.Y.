from django.urls import path

from flows.views import (
    FlowDetailView,
    FlowListView,
    FlowRunCancelView,
    FlowRunDetailView,
    FlowRunListView,
    FlowVersionListView,
)

urlpatterns = [
    path("flows", FlowListView.as_view(), name="flows"),
    path("flows/runs/<uuid:run_id>", FlowRunDetailView.as_view(), name="flow-run-detail"),
    path("flows/runs/<uuid:run_id>/cancel", FlowRunCancelView.as_view(), name="flow-run-cancel"),
    path("flows/<uuid:flow_id>", FlowDetailView.as_view(), name="flow-detail"),
    path("flows/<uuid:flow_id>/versions", FlowVersionListView.as_view(), name="flow-versions"),
    path("flows/<uuid:flow_id>/runs", FlowRunListView.as_view(), name="flow-runs"),
]
