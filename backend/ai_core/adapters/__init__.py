from ai_core.adapters.anthropic import AnthropicAdapter
from ai_core.adapters.base import (
    AdapterError,
    AdapterResult,
    BaseAdapter,
    EmbedAdapterResult,
    ImageAdapterResult,
    SynthesizeAdapterResult,
    TranscribeAdapterResult,
    parse_retry_after,
)
from ai_core.adapters.fake import FakeAdapter
from ai_core.adapters.openai_compat import OpenAICompatibleAdapter
from ai_core.models import ModelProvider

_ADAPTERS = {
    ModelProvider.ProviderType.ANTHROPIC: AnthropicAdapter,
    ModelProvider.ProviderType.OPENAI_COMPATIBLE: OpenAICompatibleAdapter,
    ModelProvider.ProviderType.FAKE: FakeAdapter,
}


def get_adapter(provider, *, connect_timeout=10, read_timeout=60, key_slot=0):
    """The row's adapter. `key_slot` (Phase 19 D6) picks which pool slot's
    env var the adapter reads -- an index, never a value; 0 = the row's
    `api_key_env_var`, as before."""
    adapter_cls = _ADAPTERS[provider.provider_type]
    return adapter_cls(
        provider, connect_timeout=connect_timeout, read_timeout=read_timeout, key_slot=key_slot
    )


def effective_max_output_tokens(provider, params):
    """Phase 19 D4: the output cap the row's REAL adapter class would send
    for `params` (None = no cap, worst case unknown). Built from the adapter
    class directly, never through `get_adapter` (which tests replace with
    mocks), so a reservation's estimate is the production rule."""
    adapter_cls = _ADAPTERS.get(provider.provider_type)
    if adapter_cls is None:
        return None
    return adapter_cls(provider).effective_max_output_tokens(dict(params or {}))


__all__ = [
    "AdapterError",
    "AdapterResult",
    "BaseAdapter",
    "EmbedAdapterResult",
    "ImageAdapterResult",
    "SynthesizeAdapterResult",
    "TranscribeAdapterResult",
    "effective_max_output_tokens",
    "get_adapter",
    "parse_retry_after",
]
