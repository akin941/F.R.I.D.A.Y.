"""Phase 16 N2: the `channel_*` manifests are vault-only stubs -- zero
tools, no binding, no row on `/connectors` or in read-tool listings -- and
the credential vault accepts their secrets."""

import dataclasses

import pytest
from cryptography.fernet import Fernet

from connectors import credentials
from connectors.manifest import STATUS_STUB, get_manifest, list_manifests, validate_manifest
from connectors.models import ConnectorBinding
from connectors.services import ConnectorInvalidTransition, set_binding_enabled
from core.channels import CHANNEL_KINDS, CHANNEL_WEB
from tools.registry import get_tool, list_read_tools, list_tool_names

pytestmark = pytest.mark.django_db

STUBS = [f"channel_{kind}" for kind in CHANNEL_KINDS]
LIST = "/api/v1/connectors/bindings"


def test_every_channel_kind_has_a_stub_with_nothing_to_call():
    for name in STUBS:
        manifest = get_manifest(name)
        assert manifest.status == STATUS_STUB and manifest.stub and manifest.blocked
        assert manifest.tools == () and manifest.read_channels == frozenset()
        assert manifest.workspace_types == frozenset({"personal"})
    stub_tools = {p.name for m in list_manifests() if m.stub for p in m.tools}
    assert stub_tools == set()
    # The one `channel_*` gated tool is D7's `channel_send`, registered by
    # the `channels` app itself -- never by a stub manifest.
    assert [n for n in list_tool_names() if n.startswith("channel_")] == ["channel_send"]
    assert get_tool("channel_send").create_execution.__module__ == "channels.send"


def test_a_stub_cannot_grow_tools_or_read_channels():
    manifest = get_manifest("channel_slack")
    with pytest.raises(ValueError):
        validate_manifest(dataclasses.replace(manifest, read_channels=frozenset({"web"})))
    other = get_manifest("ntfy")
    with pytest.raises(ValueError):
        validate_manifest(dataclasses.replace(manifest, tools=other.tools))
    with pytest.raises(ValueError):
        validate_manifest(dataclasses.replace(manifest, kind="mcp", url_env="X_URL"))


def test_stubs_never_bind_and_are_hidden_from_the_connectors_page(owner, workspace, web_client):
    for name in STUBS:
        with pytest.raises(ConnectorInvalidTransition):
            set_binding_enabled(
                workspace=workspace, actor=owner, connector=name, enabled=True, channel=CHANNEL_WEB
            )
    assert not ConnectorBinding.objects.exists()
    rows = web_client(owner).get(LIST, {"workspace": str(workspace.id)}).json()
    listed = {row["connector"] for row in rows}
    assert listed and not listed & set(STUBS)
    for channel in ("web", *CHANNEL_KINDS):
        assert not [
            s for s in list_read_tools(workspace=workspace, channel=channel) if "channel" in s.name
        ]


def test_the_vault_accepts_channel_secrets(owner, workspace, settings):
    settings.FRIDAY_CREDENTIAL_KEY = Fernet.generate_key().decode()
    assert set(STUBS) <= set(credentials.known_connectors())
    assert "external_installation" not in credentials.known_connectors()
    credentials.create_credential(
        actor=owner,
        workspace=workspace,
        channel=CHANNEL_WEB,
        connector="channel_telegram",
        name="bot_token",
        kind="bearer",
        value="123456:ABCDEF-telegram-test-token",
    )
    kind, value = credentials.credential_value(workspace, "channel_telegram", "bot_token")
    assert kind == "bearer" and value.startswith("123456:")
