"""Phase 23 D13 (ADR-023): `ModelProvider.allowed_purposes` -- the purposes a
row may serve, enforced before every ordering -- the audited command that sets
it, the seeded `apple-local` row and the refusal of the Mac's own model.

The real adapter runs over an `httpx.MockTransport`: no network, no key, no
model."""

import json
from decimal import Decimal
from importlib import import_module
from types import SimpleNamespace

import httpx
import pytest
from django.contrib.admin import site as admin_site
from django.core.management import call_command
from django.core.management.base import CommandError

from accounts.services import register_user
from ai_core import purposes
from ai_core.adapters.openai_compat import OpenAICompatibleAdapter
from ai_core.exceptions import GatewayError, NoProviderAvailable
from ai_core.gateway import InferenceGateway
from ai_core.models import ModelProvider, ModelTier, ModelUsage
from audit.models import AuditLog

pytestmark = pytest.mark.django_db

KEY_ENV = "FRIDAY_TEST_PURPOSES_KEY"
LOOPBACK = "http://host.docker.internal:8007/v1"
CLOUD_URL = "https://cloud.example.test/v1"
MESSAGES = [{"role": "user", "content": "merhaba"}]
EXTRACT = "memory.extraction"
DIGEST = "proactive.digest"
PREFLIGHT = "ops.preflight"
MALFORMED = [
    None,
    "",
    EXTRACT,
    {EXTRACT: True},
    [1],
    [""],
    ["Memory.Extraction"],
    ["memory extraction"],
    [EXTRACT, EXTRACT],
    [EXTRACT, "chat"],
    [f"{'a' * 60}.b"],
    [f"p.x{n}" for n in range(51)],
]


@pytest.fixture(autouse=True)
def ai_settings(settings, monkeypatch):
    settings.AI_FAKE_PROVIDER = False
    settings.AI_RETRY_BACKOFF_SECONDS = 0
    settings.AI_ROUTING_CHAINS = {}
    settings.AI_ROUTING_HINTS = {}
    monkeypatch.setenv(KEY_ENV, "placeholder-key")
    monkeypatch.setenv(purposes.APPLE_LOCAL_KEY_ENV, "placeholder-token")
    return settings


@pytest.fixture
def workspace():
    user = register_user(email="purposes@test.dev", password="Str0ngDevPass!42", name="P")
    return user.owned_workspaces.first()


@pytest.fixture
def measured(monkeypatch):
    """As if ADR-023 had accepted two purposes for the Mac's own model."""
    monkeypatch.setattr(
        purposes, "APPLE_LOCAL_PURPOSES", frozenset({PREFLIGHT, EXTRACT, "router.intent"})
    )


def row(name, allowed=(), *, local=False, **fields):
    defaults = {
        "provider_type": ModelProvider.ProviderType.OPENAI_COMPATIBLE,
        "capability": ModelProvider.Capability.CHAT,
        "model_id": f"{name}-m",
        "base_url": LOOPBACK if local else CLOUD_URL,
        "locality": "local" if local else "cloud",
        "api_key_env_var": KEY_ENV,
        "priority": 10,
        "input_price_per_mtok": Decimal("0") if local else Decimal("1"),
        "output_price_per_mtok": Decimal("0") if local else Decimal("2"),
        "max_output_tokens": 100,
        "personal_data_allowed": True,
        "allowed_purposes": list(allowed) if isinstance(allowed, tuple) else allowed,
    }
    return ModelProvider.objects.create(name=name, **{**defaults, **fields})


def apple(allowed=(PREFLIGHT, EXTRACT), **fields):
    fields = {
        "local": True,
        "priority": 1,
        "api_key_env_var": purposes.APPLE_LOCAL_KEY_ENV,
        **fields,
    }
    return row(purposes.APPLE_LOCAL_NAME, allowed, **fields)


def selected(purpose, **kwargs):
    rows = InferenceGateway()._select_providers(purpose=purpose, **kwargs)
    return [p.name for p in rows]


@pytest.fixture
def wire(monkeypatch):
    """Requests by host; `wire.apple` / `wire.cloud` are `(status, body)`."""

    def answer(text="tamam", **choice):
        message = {"role": "assistant", "content": text, **choice.pop("message", {})}
        return 200, {
            "id": "x",
            "object": "chat.completion",
            "created": 1,
            "model": "m",
            "choices": [{"index": 0, "finish_reason": "stop", "message": message, **choice}],
            "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
        }

    state = SimpleNamespace(sent=[], apple=answer(), cloud=answer("buluttan"), answer=answer)

    def handler(request):
        mine = request.url.host == "host.docker.internal"
        state.sent.append("apple" if mine else "cloud")
        status, body = state.apple if mine else state.cloud
        return httpx.Response(status, content=json.dumps(body))

    monkeypatch.setattr(OpenAICompatibleAdapter, "http_transport", httpx.MockTransport(handler))
    return state


# --- the rule ----------------------------------------------------------------


def test_an_empty_list_serves_everything_as_before():
    provider = row("any")
    for purpose in ("chat", EXTRACT, PREFLIGHT, "something.new", ""):
        assert purposes.serves(provider, purpose)


def test_a_list_serves_only_what_it_names():
    provider = row("some", (EXTRACT,))
    assert purposes.serves(provider, EXTRACT)
    for purpose in ("chat", "memory", "memory.extraction2", "", DIGEST):
        assert not purposes.serves(provider, purpose)


@pytest.mark.parametrize("stored", MALFORMED)
def test_a_malformed_list_serves_nothing(stored):
    provider = SimpleNamespace(name="x", api_key_env_var="", allowed_purposes=stored)
    assert purposes.list_error(stored)
    assert not purposes.serves(provider, EXTRACT)
    assert not purposes.serves(provider, "chat")


def test_the_macs_own_model_serves_only_what_was_measured():
    # The measurement of 2026-12-24 accepted no product purpose.
    assert purposes.APPLE_LOCAL_PURPOSES == {PREFLIGHT}
    provider = apple((PREFLIGHT, EXTRACT))
    assert purposes.serves(provider, PREFLIGHT)
    assert not purposes.serves(provider, EXTRACT)
    provider.allowed_purposes = []
    assert not purposes.serves(provider, PREFLIGHT)
    assert not purposes.serves(provider, "chat")


@pytest.mark.parametrize(
    "fields",
    [
        {"name": "renamed", "api_key_env_var": "APPLE_LOCAL_API_KEY", "api_key_env_vars": []},
        {"name": "pooled", "api_key_env_var": "X_KEY", "api_key_env_vars": ["APPLE_LOCAL_API_KEY"]},
        {"name": "apple-local", "api_key_env_var": "X_KEY", "api_key_env_vars": []},
    ],
)
def test_another_row_for_the_macs_own_model_is_held_to_the_same_rule(fields):
    provider = SimpleNamespace(allowed_purposes=[], **fields)
    assert purposes.is_apple_local(provider)
    assert not purposes.serves(provider, "chat")


# --- selection ---------------------------------------------------------------


@pytest.mark.parametrize("personal", [False, True])
def test_neither_primary_nor_fallback_for_an_unlisted_purpose(personal):
    row("limited", (EXTRACT,), local=True, priority=1)
    row("cloud-a", priority=5)
    assert selected("chat", personal_data=personal) == ["cloud-a"]
    row("cloud-b", priority=9)
    assert selected("chat", personal_data=personal) == ["cloud-a", "cloud-b"]


def test_only_a_limited_row_is_no_provider(workspace, wire):
    row("limited", (EXTRACT,))
    assert selected("chat") == []
    with pytest.raises(NoProviderAvailable):
        InferenceGateway().complete(messages=MESSAGES, purpose="chat", workspace=workspace)
    assert wire.sent == []


def test_it_does_serve_a_listed_purpose_and_l2_still_holds():
    row("limited", (EXTRACT,), local=True, priority=1)
    row("cloud-a", priority=5)
    # L2: a personal call whose first row is local never reaches the cloud.
    assert selected(EXTRACT, personal_data=True) == ["limited"]
    assert selected(EXTRACT) == ["limited", "cloud-a"]


def test_no_ordering_brings_it_back(settings):
    limited = row("limited", (EXTRACT,), priority=1)
    row("cloud-a", priority=5)
    ModelTier.objects.create(tier="cheap", provider=limited)
    settings.AI_PURPOSE_TIERS = {"chat": "cheap"}
    assert selected("chat") == ["cloud-a"]
    settings.AI_ROUTING_HINTS = {"chat": "cost"}
    assert selected("chat") == ["cloud-a"]
    assert selected("chat", preferred="limited", preferred_reason="route") == ["cloud-a"]
    settings.AI_ROUTING_CHAINS = {"chat": ["limited", "cloud-a"]}
    assert selected("chat") == ["cloud-a"]
    assert selected("chat", only_provider="limited") == []


def test_the_owners_choices_leave_it_out_too():
    row("limited", (EXTRACT,), priority=1)
    row("cloud-a", priority=5)
    names = [p.name for p in InferenceGateway().eligible_providers(purpose="chat")]
    assert names == ["cloud-a"]


# --- a refusal is an error, never an answer ------------------------------------

DECLINED = [
    (422, {"error": {"message": "refusal", "type": "x", "code": "refusal"}}),
    (422, {"error": {"message": "guardrail", "type": "x", "code": "guardrail"}}),
]


def _declined_answers(wire):
    return [
        wire.answer("Bu konuda yardımcı olamam.", finish_reason="content_filter"),
        wire.answer("x", message={"refusal": "Bu konuda yardımcı olamam."}),
    ]


@pytest.mark.parametrize("which", range(4))
def test_a_refusal_goes_to_the_cloud_only_without_personal_data(workspace, wire, measured, which):
    apple()
    row("cloud-a", priority=5)
    wire.apple = [*DECLINED, *_declined_answers(wire)][which]
    result = InferenceGateway().complete(messages=MESSAGES, purpose=EXTRACT, workspace=workspace)
    assert result.text == "buluttan"
    # Final for the row: asked once, never retried.
    assert wire.sent == ["apple", "cloud"]
    failed = ModelUsage.objects.get(provider__name=purposes.APPLE_LOCAL_NAME)
    assert failed.error_type == "refused"

    wire.sent.clear()
    with pytest.raises(GatewayError) as caught:
        InferenceGateway().complete(
            messages=MESSAGES, purpose=EXTRACT, workspace=workspace, personal_data=True
        )
    assert wire.sent == ["apple"]
    assert "yardımcı" not in str(caught.value)


@pytest.mark.parametrize(
    ("status", "code"), [(413, "context_full"), (408, "timeout"), (422, "language"), (422, "empty")]
)
def test_the_helpers_other_final_answers_also_move_on_at_once(
    workspace, wire, measured, status, code
):
    apple()
    row("cloud-a", priority=5)
    wire.apple = (status, {"error": {"message": code, "type": "x", "code": code}})
    result = InferenceGateway().complete(messages=MESSAGES, purpose=EXTRACT, workspace=workspace)
    assert result.text == "buluttan" and wire.sent == ["apple", "cloud"]


def test_the_same_code_from_another_provider_keeps_its_own_meaning(workspace, wire):
    row("cloud-a")
    wire.cloud = DECLINED[0]
    with pytest.raises(GatewayError):
        InferenceGateway().complete(messages=MESSAGES, purpose=EXTRACT, workspace=workspace)
    assert ModelUsage.objects.get().error_type != "refused"


# --- the command -------------------------------------------------------------


def audit_rows():
    return list(
        AuditLog.objects.filter(action="ai_core.provider_purposes_set")
        .order_by("created_at")
        .values_list("metadata", flat=True)
    )


def test_the_command_sets_clears_and_audits(capsys):
    provider = row("ollama-x", local=True)
    call_command("set_provider_purposes", "ollama-x", EXTRACT, DIGEST)
    assert "without ops.preflight" in capsys.readouterr().out
    provider.refresh_from_db()
    assert provider.allowed_purposes == [EXTRACT, DIGEST]
    call_command("set_provider_purposes", "ollama-x", EXTRACT, DIGEST)
    assert "unchanged" in capsys.readouterr().out
    call_command("set_provider_purposes", "ollama-x", "--clear")
    provider.refresh_from_db()
    assert provider.allowed_purposes == []
    rows = audit_rows()
    assert [r["changed"] for r in rows] == [True, False, True]
    assert rows[0] == {
        "via": "management_command",
        "provider": "ollama-x",
        "previous": [],
        "requested": [EXTRACT, DIGEST],
        "changed": True,
        "refused": False,
    }


@pytest.mark.parametrize(
    "args",
    [
        ("ollama-x",),
        ("ollama-x", EXTRACT, "--clear"),
        ("ollama-x", "chat"),
        ("ollama-x", EXTRACT, EXTRACT),
        ("ollama-x", "Not A Purpose"),
        ("nobody", EXTRACT),
    ],
)
def test_malformed_input_touches_and_audits_nothing(args):
    provider = row("ollama-x", local=True)
    with pytest.raises(CommandError):
        call_command("set_provider_purposes", *args)
    provider.refresh_from_db()
    assert provider.allowed_purposes == [] and audit_rows() == []


@pytest.mark.parametrize(
    ("args", "words"),
    [
        (("ollama-x", "memory.extractoin"), "unknown purposes"),
        (("ollama-x", "memory.retrieval"), "not purposes of a chat row"),
        (("apple-local", EXTRACT), "not measured"),
        (("apple-local", PREFLIGHT, EXTRACT), "not measured"),
        (("apple-local", "--clear"), "always has a list"),
    ],
)
def test_a_refused_request_is_audited_and_changes_nothing(args, words):
    row("ollama-x", local=True)
    apple((PREFLIGHT,))
    before = dict(ModelProvider.objects.values_list("name", "allowed_purposes"))
    with pytest.raises(CommandError, match=words):
        call_command("set_provider_purposes", *args)
    assert dict(ModelProvider.objects.values_list("name", "allowed_purposes")) == before
    (entry,) = audit_rows()
    assert entry["refused"] is True and entry["changed"] is False


def test_the_admin_only_shows_it():
    model_admin = admin_site._registry[ModelProvider]
    assert "allowed_purposes" in model_admin.readonly_fields
    assert "allowed_purposes" in model_admin.list_display


# --- seed and migration ----------------------------------------------------------


def test_the_seeded_row_is_off_local_and_limited(monkeypatch):
    call_command("seed_ai_defaults")
    provider = ModelProvider.objects.get(name=purposes.APPLE_LOCAL_NAME)
    assert provider.is_active is False and provider.personal_data_allowed is False
    assert provider.allowed_purposes == [PREFLIGHT]
    assert provider.locality == "local" and provider.base_url == LOOPBACK
    assert provider.max_output_tokens == 1024 and not provider.tiers.exists()
    # A second seed never undoes the owner's change.
    ModelProvider.objects.filter(pk=provider.pk).update(is_active=True, priority=3)
    call_command("seed_ai_defaults")
    provider.refresh_from_db()
    assert provider.is_active is True and provider.priority == 3


def test_no_token_no_row(monkeypatch):
    monkeypatch.delenv(purposes.APPLE_LOCAL_KEY_ENV)
    call_command("seed_ai_defaults")
    assert not ModelProvider.objects.filter(name=purposes.APPLE_LOCAL_NAME).exists()


def test_the_migration_leaves_every_existing_row_unlimited():
    migration = import_module("ai_core.migrations.0029_provider_allowed_purposes").Migration
    (operation,) = migration.operations
    assert operation.name == "allowed_purposes" and operation.field.default is list
