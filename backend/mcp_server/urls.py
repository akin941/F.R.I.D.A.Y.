from django.urls import path

from mcp_server.views import McpEndpointView

# Phase 17 D9: one path on the existing web port (127.0.0.1:8001). No
# trailing-slash variant and no GET/SSE stream.
urlpatterns = [
    path("mcp", McpEndpointView.as_view(), name="mcp-endpoint"),
]
