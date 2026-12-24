"""Phase 19 D7 test fixtures: the owner and their personal workspace, a firm
with a member, the fake image row (the gateway's deterministic PNG -- no
network, no model), helpers that create and decide `image_generate` cards
through the real approval services, and stored images for the view tests."""

import hashlib
from datetime import timedelta

import pytest
from django.utils import timezone
from rest_framework.test import APIClient

from accounts import devices
from accounts.models import PersonalAccessToken, User
from accounts.services import register_user
from accounts.tests.node_voice_helpers import bearer, make_pat, mint_token, pair_node
from ai_core.images import make_png
from ai_core.models import ModelProvider
from approvals.models import ApprovalRequest
from approvals.services import approve_request, create_request
from core.channels import CHANNEL_WEB
from media.models import GeneratedImage, ImageJob
from workspaces.models import Workspace, WorkspaceMember

PASSWORD = "Str0ngDevPass!42"
BASE = "/api/v1/media"
REQUESTS = "/api/v1/approvals/requests"
PROMPT = "CANARY-PROMPT a lighthouse at dusk, watercolour"


@pytest.fixture(autouse=True)
def fake_image_provider(db, settings):
    settings.AI_FAKE_PROVIDER = True
    settings.AI_RETRY_BACKOFF_SECONDS = 0
    return ModelProvider.objects.create(
        name="fake-image-local",
        provider_type=ModelProvider.ProviderType.FAKE,
        capability=ModelProvider.Capability.IMAGE,
        model_id="fake-image-1",
        personal_data_allowed=True,
        locality=ModelProvider.Locality.LOCAL,
        priority=0,
    )


@pytest.fixture
def owner(db):
    user = register_user(email="owner@test.dev", password=PASSWORD, name="Owner")
    user.is_owner = True
    user.save()
    return user


@pytest.fixture
def workspace(owner):
    return Workspace.objects.get(owner=owner, type=Workspace.Type.PERSONAL)


@pytest.fixture
def member(db):
    return register_user(email="member@test.dev", password=PASSWORD, name="Member")


@pytest.fixture
def member_workspace(member):
    return Workspace.objects.get(owner=member, type=Workspace.Type.PERSONAL)


@pytest.fixture
def firm(owner, member):
    firm = Workspace.objects.create(name="Acme", type=Workspace.Type.COMPANY, owner=owner)
    WorkspaceMember.objects.create(workspace=firm, user=owner, role=WorkspaceMember.Role.OWNER)
    WorkspaceMember.objects.create(workspace=firm, user=member, role=WorkspaceMember.Role.MEMBER)
    return firm


@pytest.fixture
def committed(django_capture_on_commit_callbacks):
    def _committed():
        return django_capture_on_commit_callbacks(execute=True)

    return _committed


def arguments(prompt=PROMPT, size="512x512", provider_class=None):
    args = {"prompt": prompt, "size": size}
    if provider_class is not None:
        args["provider_class"] = provider_class
    return args


def card(workspace, actor, args=None, origin=ApprovalRequest.Origin.HUMAN, channel=CHANNEL_WEB):
    return create_request(
        workspace=workspace,
        actor=actor,
        tool_name="image_generate",
        payload={"arguments": arguments() if args is None else args},
        origin=origin,
        channel=channel,
    )


def approve(request, actor, committed, channel=CHANNEL_WEB):
    with committed():
        approve_request(approval_request=request, actor=actor, channel=channel)
    return ImageJob.objects.get(approval_request=request)


def store_image(workspace, owner, *, kept=False, deleted=False, age_days=0, png=None):
    """A stored image with its own approved card and job (no gateway)."""
    request = ApprovalRequest.objects.create(
        workspace=workspace,
        tool_name="image_generate",
        payload={"tool": "image_generate", "arguments": arguments()},
        status=ApprovalRequest.Status.APPROVED,
        requested_by=owner,
    )
    job = ImageJob.objects.create(
        workspace=workspace,
        approval_request=request,
        size="512x512",
        status=ImageJob.Status.SUCCEEDED,
        outcome="done",
        provider="fake-image-local",
    )
    data = png or make_png(512, 512, (1, 2, 3))
    image = GeneratedImage.objects.create(
        workspace=workspace,
        job=job,
        image=data,
        content_type="image/png",
        width=512,
        height=512,
        size=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        provider="fake-image-local",
        kept=kept,
    )
    updates = {}
    if age_days:
        updates["created_at"] = timezone.now() - timedelta(days=age_days)
    if deleted:
        updates["deleted_at"] = timezone.now()
    if updates:
        GeneratedImage.all_objects.filter(pk=image.pk).update(**updates)
    return GeneratedImage.all_objects.get(pk=image.pk)


@pytest.fixture
def principals(owner, workspace, member, web_client):
    _, secret = pair_node(owner)
    voice = mint_token(secret)

    def make(principal):
        if principal == "owner-web":
            return web_client(owner)
        if principal.startswith("owner-pat-"):
            return bearer(make_pat(owner, workspace, principal.removeprefix("owner-pat-"))[0])
        if principal == "node-secret":
            return bearer(secret)
        if principal == "node-voice":
            return bearer(voice)
        if principal == "non-owner":
            return web_client(member)
        if principal == "agent":
            return web_client(User.objects.create_user(email="agent@test.dev", is_agent=True))
        if principal == "kill-switched-owner":
            devices.engage_node_kill_switch(owner=owner, via="test")
            return web_client(owner)
        return APIClient()

    return make


MATRIX = [
    ("owner-web", 200),
    ("kill-switched-owner", 200),
    ("owner-pat-" + PersonalAccessToken.Kind.CLI, 401),
    ("owner-pat-" + PersonalAccessToken.Kind.OPENAI, 401),
    ("owner-pat-" + PersonalAccessToken.Kind.HOOK, 401),
    ("owner-pat-" + PersonalAccessToken.Kind.MCP, 401),
    ("node-secret", 401),
    ("node-voice", 401),
    ("non-owner", 403),
    ("agent", 403),
    ("anonymous", 401),
]
