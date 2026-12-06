from django.urls import path

from channels import views

urlpatterns = [
    path("channels/accounts", views.AccountListView.as_view(), name="channel-accounts"),
    path(
        "channels/accounts/<uuid:account_id>",
        views.AccountDetailView.as_view(),
        name="channel-account-detail",
    ),
    path(
        "channels/accounts/<uuid:account_id>/email-pairing",
        views.EmailPairingStartView.as_view(),
        name="channel-email-pairing",
    ),
    path("channels/peers", views.PeerListView.as_view(), name="channel-peers"),
    path(
        "channels/peers/<uuid:peer_id>/revoke",
        views.PeerRevokeView.as_view(),
        name="channel-peer-revoke",
    ),
    path("channels/pairing", views.PairingListView.as_view(), name="channel-pairing"),
    path(
        "channels/pairing/<uuid:request_id>/approve",
        views.PairingApproveView.as_view(),
        name="channel-pairing-approve",
    ),
    path(
        "channels/pairing/<uuid:request_id>/deny",
        views.PairingDenyView.as_view(),
        name="channel-pairing-deny",
    ),
]
