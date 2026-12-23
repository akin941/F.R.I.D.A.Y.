"""Phase 19 branch 1a (ADR-023, brief D2): one `ModelUsage` row per provider
attempt, exactly one final row per gateway call. Mock adapters only -- no
SDK, no network, no provider key."""

from decimal import Decimal
from unittest import mock

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from accounts.services import register_user
from ai_core import budgets
from ai_core.adapters.base import (
    AdapterError,
    AdapterResult,
    SynthesizeAdapterResult,
)
from ai_core.exceptions import BudgetExceeded, GatewayError, NoProviderAvailable
from ai_core.gateway import InferenceGateway, record_external_usage
from ai_core.models import AIBudget, ModelProvider, ModelUsage
from ai_core.tasks import apply_cost_correction

# The cloud rows here carry no price: these tests are about calls no budget covers.
pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("no_total_budget")]

KEY_ENV = "FRIDAY_TEST_ATTEMPT_KEY"
SECRET = "sk-attempt-test-not-a-real-key-42"
MESSAGES = [{"role": "user", "content": "Merhaba"}]


@pytest.fixture(autouse=True)
def ai_settings(settings, monkeypatch):
    settings.AI_FAKE_PROVIDER = True
    settings.AI_RETRY_BACKOFF_SECONDS = 0
    settings.AI_PURPOSE_TIERS = {}
    settings.VOICE_TTS_ROUTES = {}
    settings.VOICE_TTS_PROVIDER_PARAMS = {}
    monkeypatch.setenv(KEY_ENV, SECRET)
    return settings


@pytest.fixture
def user():
    return register_user(email="attempts@test.dev", password="Str0ngDevPass!42", name="A")


@pytest.fixture
def workspace(user):
    return user.owned_workspaces.first()


def provider(name, *, priority, capability=ModelProvider.Capability.CHAT, **extra):
    defaults = {
        "provider_type": ModelProvider.ProviderType.OPENAI_COMPATIBLE,
        "model_id": f"{name}-model",
        "api_key_env_var": KEY_ENV,
        "base_url": "https://cloud.example.test/v1",
        "input_price_per_mtok": Decimal("1"),
        "output_price_per_mtok": Decimal("2"),
    }
    defaults.update(extra)
    return ModelProvider.objects.create(
        name=name, priority=priority, capability=capability, **defaults
    )


def ok(text="ok"):
    return AdapterResult(text=text, input_tokens=10, output_tokens=5, finish_reason="stop")


def adapters(mapping):
    """`get_adapter` replacement: provider name -> mock adapter."""
    return mock.patch("ai_core.gateway.get_adapter", side_effect=lambda p, **kw: mapping[p.name])


def test_one_row_per_adapter_request_and_one_final_row(user, workspace):
    """Two retries on the primary, then the fallback serves: four adapter
    requests, four rows, one final row -- returned, passed to on_usage once."""
    provider("primary", priority=1)
    provider("secondary", priority=2)
    primary = mock.Mock()
    primary.complete.side_effect = [
        AdapterError("timeout", retryable=True),
        AdapterError("timeout", retryable=True),
        AdapterError("timeout", retryable=True),
    ]
    secondary = mock.Mock()
    secondary.complete.return_value = ok()
    received = []
    with adapters({"primary": primary, "secondary": secondary}):
        result = InferenceGateway().complete(
            "chat", MESSAGES, actor=user, workspace=workspace, on_usage=received.append
        )
    rows = list(ModelUsage.objects.order_by("attempt"))
    assert [(r.attempt, r.provider.name, r.error_type, r.is_final) for r in rows] == [
        (1, "primary", "timeout", False),
        (2, "primary", "timeout", False),
        (3, "primary", "timeout", False),
        (4, "secondary", "", True),
    ]
    assert len({r.call_id for r in rows}) == 1 and rows[0].call_id is not None
    assert [r.routing_reason for r in rows] == ["priority"] * 3 + ["fallback:1"]
    final = rows[-1]
    assert result.usage == final
    assert received == [final]
    assert [a["provider"] for a in final.context_report["attempts"]] == ["primary"] * 3 + [
        "secondary"
    ]
    for row in rows[:-1]:
        assert row.estimated_cost == 0
        assert row.context_report["key_slot"] == 0
        assert row.context_report["locality"] == "cloud"
        assert "attempts" not in row.context_report
    assert ModelUsage.objects.filter(is_final=True).count() == 1


def test_total_failure_last_attempt_is_the_final_row(user, workspace):
    provider("primary", priority=1)
    provider("secondary", priority=2)
    primary = mock.Mock()
    primary.complete.side_effect = AdapterError("auth_error", retryable=False)
    secondary = mock.Mock()
    secondary.complete.side_effect = AdapterError("provider_error", retryable=False)
    received = []
    with adapters({"primary": primary, "secondary": secondary}):
        with pytest.raises(GatewayError) as excinfo:
            InferenceGateway().complete("chat", MESSAGES, on_usage=received.append)
    assert excinfo.value.error_type == "provider_error"
    rows = list(ModelUsage.objects.order_by("attempt"))
    assert [(r.provider.name, r.is_final) for r in rows] == [
        ("primary", False),
        ("secondary", True),
    ]
    assert received == [rows[1]]
    assert [a["error_type"] for a in rows[1].context_report["attempts"]] == [
        "auth_error",
        "provider_error",
    ]


def test_streaming_fallback_before_first_chunk_writes_one_row_per_attempt(user, workspace):
    provider("primary", priority=1)
    provider("secondary", priority=2)

    def failing(messages, params, **kwargs):
        raise AdapterError("auth_error", retryable=False)
        yield  # pragma: no cover

    def working(messages, params, **kwargs):
        yield "o"
        yield "k"
        return ok()

    primary = mock.Mock()
    primary.stream.side_effect = failing
    secondary = mock.Mock()
    secondary.stream.side_effect = working
    received = []
    with adapters({"primary": primary, "secondary": secondary}):
        chunks = list(
            InferenceGateway().complete("chat", MESSAGES, stream=True, on_usage=received.append)
        )
    assert chunks == ["o", "k"]
    rows = list(ModelUsage.objects.order_by("attempt"))
    assert [(r.provider.name, r.is_final, r.success) for r in rows] == [
        ("primary", False, False),
        ("secondary", True, True),
    ]
    assert received == [rows[1]]


def test_streaming_total_failure_promotes_the_last_attempt(user, workspace):
    provider("primary", priority=1)

    def failing(messages, params, **kwargs):
        raise AdapterError("provider_error", retryable=False)
        yield  # pragma: no cover

    primary = mock.Mock()
    primary.stream.side_effect = failing
    received = []
    with adapters({"primary": primary}):
        with pytest.raises(GatewayError):
            list(
                InferenceGateway().complete("chat", MESSAGES, stream=True, on_usage=received.append)
            )
    usage = ModelUsage.objects.get()
    assert usage.is_final is True and usage.error_type == "provider_error"
    assert received == [usage]


def test_budget_refusal_and_no_provider_stay_one_final_row(user, workspace, settings):
    settings.AI_FAKE_PROVIDER = False
    with pytest.raises(NoProviderAvailable):
        InferenceGateway().complete("chat", MESSAGES)
    usage = ModelUsage.objects.get()
    assert (usage.is_final, usage.attempt, usage.error_type) == (True, 1, "no_provider")
    assert usage.call_id is not None
    ModelUsage.objects.all().delete()

    provider("priced", priority=1)
    AIBudget.objects.create(name="t", purposes=["learning.x"], daily_limit_usd=Decimal("0.01"))
    ModelUsage.objects.create(purpose="learning.x", estimated_cost=Decimal("1"), success=True)
    with pytest.raises(BudgetExceeded):
        InferenceGateway().complete("learning.x", MESSAGES)
    refusal = ModelUsage.objects.get(error_type="budget_exceeded")
    assert (refusal.is_final, refusal.attempt, refusal.provider) == (True, 1, None)
    assert refusal.context_report["attempts"] == []


def test_record_external_usage_is_one_final_row(workspace):
    usage = record_external_usage(
        workspace=workspace,
        purpose="harness.run",
        backend="claude_code",
        input_tokens=1,
        output_tokens=1,
        estimated_cost=Decimal("0"),
        latency_ms=1,
        success=True,
    )
    assert (usage.is_final, usage.attempt) == (True, 1)
    assert usage.call_id is not None


def test_compression_block_is_on_the_final_row_only(user, workspace, monkeypatch):
    from ai_core import gateway as gateway_module

    block = {"applied": True, "pre_tokens": 100, "post_tokens": 40}
    monkeypatch.setattr(
        gateway_module.compression, "apply", lambda purpose, messages, **kw: (messages, block)
    )
    provider("primary", priority=1)
    primary = mock.Mock()
    primary.complete.side_effect = [AdapterError("timeout", retryable=True), ok()]
    with adapters({"primary": primary}):
        InferenceGateway().complete("chat", MESSAGES)
    failed = ModelUsage.objects.get(is_final=False)
    final = ModelUsage.objects.get(is_final=True)
    assert "compression" not in failed.context_report
    assert final.context_report["compression"] == block


def test_caller_context_is_on_every_attempt_row(user, workspace):
    """Session budgets, voice receipts and eval spend find attempt rows by
    the caller's context keys, so every row carries them."""
    provider("primary", priority=1)
    primary = mock.Mock()
    primary.complete.side_effect = [AdapterError("timeout", retryable=True), ok()]
    with adapters({"primary": primary}):
        InferenceGateway().complete(
            "chat",
            MESSAGES,
            context_report={"trace_id": "t-1", "eval_run_id": "r-1"},
            budget_session="s-1",
            personal_data=False,
        )
    for row in ModelUsage.objects.all():
        assert row.context_report["trace_id"] == "t-1"
        assert row.context_report["eval_run_id"] == "r-1"
        assert row.context_report[budgets.SESSION_KEY] == "s-1"


def test_no_key_value_in_any_row_or_exception(user, workspace):
    provider("primary", priority=1)
    provider("secondary", priority=2)
    primary = mock.Mock()
    primary.complete.side_effect = AdapterError("auth_error", retryable=False)
    secondary = mock.Mock()
    secondary.complete.side_effect = RuntimeError(f"boom {SECRET}")
    with adapters({"primary": primary, "secondary": secondary}):
        with pytest.raises(GatewayError) as excinfo:
            InferenceGateway().complete("chat", MESSAGES)
    assert SECRET not in str(excinfo.value)
    for row in ModelUsage.objects.all():
        flat = f"{row.context_report} {row.error_type} {row.routing_reason}"
        assert SECRET not in flat and KEY_ENV not in flat
        assert row.context_report["key_slot"] == 0


def test_each_attempt_row_keeps_its_own_generation_id_and_correction(
    user, workspace, django_capture_on_commit_callbacks
):
    """A configured-price audio row with a generation id schedules a
    correction for ITS OWN row id -- the served (final) row here."""
    tts = ModelProvider.Capability.TTS
    provider("tts-a", priority=1, capability=tts, personal_data_allowed=True)
    provider(
        "tts-b",
        priority=2,
        capability=tts,
        personal_data_allowed=True,
        price_per_mchar=Decimal("15"),
    )
    failing = mock.Mock()
    failing.synthesize.side_effect = AdapterError("provider_error", retryable=False)
    working = mock.Mock()
    working.synthesize.return_value = SynthesizeAdapterResult(
        audio=b"RIFF", audio_seconds=1.5, generation_id="gen-b"
    )
    with adapters({"tts-a": failing, "tts-b": working}):
        with mock.patch("ai_core.tasks.correct_usage_cost.delay") as delay:
            with django_capture_on_commit_callbacks(execute=True):
                result = InferenceGateway().synthesize("voice.tts", "x" * 100)
    final = ModelUsage.objects.get(is_final=True)
    assert result.usage == final
    assert final.context_report["generation_id"] == "gen-b"
    assert final.context_report["cost_source"] == "configured_price"
    assert final.context_report["audio_seconds"] == 1.5
    failed = ModelUsage.objects.get(is_final=False)
    assert "generation_id" not in failed.context_report
    assert "audio_seconds" not in failed.context_report
    delay.assert_called_once_with(final.pk)


def test_cost_correction_touches_only_the_row_it_was_given(monkeypatch):
    """`apply_cost_correction(usage_id)` keeps its per-row contract: other
    attempt rows of the same call are never rewritten."""
    import uuid

    import httpx

    from ai_core.adapters.openai_compat import OpenAICompatibleAdapter

    row = provider("or", priority=1, base_url="https://openrouter.test/api/v1")
    call_id = uuid.uuid4()
    failed = ModelUsage.objects.create(
        purpose="voice.tts",
        provider=row,
        call_id=call_id,
        attempt=1,
        is_final=False,
        estimated_cost=Decimal("0.0005"),
        context_report={"cost_source": "configured_price", "generation_id": "g-a"},
    )
    final = ModelUsage.objects.create(
        purpose="voice.tts",
        provider=row,
        call_id=call_id,
        attempt=2,
        is_final=True,
        success=True,
        estimated_cost=Decimal("0.0015"),
        context_report={"cost_source": "configured_price", "generation_id": "g-b"},
    )
    monkeypatch.setattr(
        OpenAICompatibleAdapter,
        "http_transport",
        httpx.MockTransport(
            lambda request: httpx.Response(200, json={"data": {"total_cost": 0.002}})
        ),
    )
    assert apply_cost_correction(final.pk) == "corrected"
    final.refresh_from_db()
    failed.refresh_from_db()
    assert final.estimated_cost == Decimal("0.002000")
    assert failed.estimated_cost == Decimal("0.000500")
    assert failed.context_report["cost_source"] == "configured_price"


def test_budget_spend_counts_every_attempt_row(user, workspace):
    """`budgets.spent` sums all rows: a failed attempt's cost is real spend."""
    budget = AIBudget.objects.create(name="t", purposes=["chat"], daily_limit_usd=Decimal("1"))
    ModelUsage.objects.create(
        purpose="chat", estimated_cost=Decimal("0.25"), is_final=False, attempt=1
    )
    ModelUsage.objects.create(purpose="chat", estimated_cost=Decimal("0.5"), attempt=2)
    assert budgets.spent(budget, "daily") == Decimal("0.75")


# --- the migration ---------------------------------------------------------

MIGRATION_BEFORE = ("ai_core", "0019_intents_draft_prompt_and_budget")
MIGRATION_AFTER = ("ai_core", "0020_attempt_rows_and_locality")


@pytest.mark.django_db(transaction=True)
def test_migration_leaves_existing_rows_final_first_attempt_without_call_id():
    executor = MigrationExecutor(connection)
    executor.migrate([MIGRATION_BEFORE])
    old_apps = executor.loader.project_state([MIGRATION_BEFORE]).apps
    OldUsage = old_apps.get_model("ai_core", "ModelUsage")
    OldProvider = old_apps.get_model("ai_core", "ModelProvider")
    local = OldProvider.objects.create(
        name="old-ollama",
        provider_type="openai_compatible",
        model_id="m",
        base_url="http://host.docker.internal:11434/v1",
    )
    cloud = OldProvider.objects.create(
        name="old-openrouter",
        provider_type="openai_compatible",
        model_id="m",
        base_url="https://openrouter.ai/api/v1",
    )
    old = OldUsage.objects.create(purpose="chat", success=True, provider_id=local.pk)
    try:
        executor = MigrationExecutor(connection)
        executor.migrate([MIGRATION_AFTER])
    finally:
        # Whatever happened, leave the schema at the latest state.
        executor = MigrationExecutor(connection)
        executor.migrate(executor.loader.graph.leaf_nodes())
    usage = ModelUsage.objects.get(pk=old.pk)
    assert (usage.is_final, usage.attempt, usage.call_id) == (True, 1, None)
    assert ModelProvider.objects.get(pk=local.pk).locality == "local"
    assert ModelProvider.objects.get(pk=cloud.pk).locality == "cloud"


# --- streams after a failed attempt; embed and transcribe fallbacks -------------


def _failing_stream(messages, params, **kwargs):
    raise AdapterError("auth_error", retryable=False)
    yield  # pragma: no cover


def test_stream_disconnect_after_a_failed_first_attempt(user, workspace):
    """The client hangs up mid-stream on the fallback: one non-final row for
    the failed primary, ONE final row `client_disconnect`, on_usage once."""
    provider("primary", priority=1)
    provider("secondary", priority=2)

    def working(messages, params, **kwargs):
        yield "a"
        yield "b"
        yield "c"
        return ok()

    primary = mock.Mock()
    primary.stream.side_effect = _failing_stream
    secondary = mock.Mock()
    secondary.stream.side_effect = working
    received = []
    with adapters({"primary": primary, "secondary": secondary}):
        stream = InferenceGateway().complete(
            "chat", MESSAGES, stream=True, on_usage=received.append
        )
        assert next(stream) == "a"
        stream.close()
    rows = list(ModelUsage.objects.order_by("attempt"))
    assert [(r.provider.name, r.is_final, r.error_type) for r in rows] == [
        ("primary", False, "auth_error"),
        ("secondary", True, "client_disconnect"),
    ]
    assert received == [rows[1]]
    assert rows[1].context_report["usage_estimated"] is True
    assert rows[1].output_tokens >= 1


def test_mid_stream_error_after_a_failed_first_attempt(user, workspace):
    """Once the fallback has yielded, an adapter error is terminal: it lands
    on the served attempt's final row; no further attempt is made."""
    provider("primary", priority=1)
    provider("secondary", priority=2)

    def breaking(messages, params, **kwargs):
        yield "a"
        raise AdapterError("timeout", retryable=True)

    primary = mock.Mock()
    primary.stream.side_effect = _failing_stream
    secondary = mock.Mock()
    secondary.stream.side_effect = breaking
    received = []
    with adapters({"primary": primary, "secondary": secondary}):
        stream = InferenceGateway().complete(
            "chat", MESSAGES, stream=True, on_usage=received.append
        )
        assert next(stream) == "a"
        with pytest.raises(GatewayError) as excinfo:
            next(stream)
    assert excinfo.value.retryable is True
    rows = list(ModelUsage.objects.order_by("attempt"))
    assert [(r.provider.name, r.is_final, r.error_type) for r in rows] == [
        ("primary", False, "auth_error"),
        ("secondary", True, "timeout"),
    ]
    assert received == [rows[1]]
    assert secondary.stream.call_count == 1


def test_embed_fallback_writes_an_attempt_row_per_request(user, workspace):
    from ai_core.adapters.base import EmbedAdapterResult

    emb = ModelProvider.Capability.EMBEDDING
    provider("emb-a", priority=1, capability=emb)
    provider("emb-b", priority=2, capability=emb)
    failing = mock.Mock()
    failing.embed.side_effect = [
        AdapterError("timeout", retryable=True),
        AdapterError("auth_error", retryable=False),
    ]
    working = mock.Mock()
    working.embed.return_value = EmbedAdapterResult(vectors=[[0.1]], input_tokens=3)
    received = []
    with adapters({"emb-a": failing, "emb-b": working}):
        result = InferenceGateway().embed("knowledge.embed", ["hi"], on_usage=received.append)
    rows = list(ModelUsage.objects.order_by("attempt"))
    assert [(r.provider.name, r.error_type, r.is_final) for r in rows] == [
        ("emb-a", "timeout", False),
        ("emb-a", "auth_error", False),
        ("emb-b", "", True),
    ]
    assert result.usage == rows[-1] and received == [rows[-1]]
    assert all(r.context_report["item_count"] == 1 for r in rows)


def test_transcribe_fallback_writes_an_attempt_row_per_request(user, workspace):
    from ai_core.adapters.base import TranscribeAdapterResult

    stt = ModelProvider.Capability.STT
    provider("stt-a", priority=1, capability=stt, personal_data_allowed=True)
    provider("stt-b", priority=2, capability=stt, personal_data_allowed=True)
    failing = mock.Mock()
    failing.transcribe.side_effect = AdapterError("provider_error", retryable=False)
    working = mock.Mock()
    working.transcribe.return_value = TranscribeAdapterResult(text="ok", audio_seconds=3.0)
    received = []
    with adapters({"stt-a": failing, "stt-b": working}):
        result = InferenceGateway().transcribe("voice.stt", b"x", on_usage=received.append)
    failed, final = ModelUsage.objects.order_by("attempt")
    assert (failed.provider.name, failed.is_final, failed.error_type) == (
        "stt-a",
        False,
        "provider_error",
    )
    assert "audio_seconds" not in failed.context_report
    assert (final.provider.name, final.is_final) == ("stt-b", True)
    assert final.context_report["audio_seconds"] == 3.0
    assert failed.context_report["personal_data"] is True
    assert result.usage == final and received == [final]
