"""Anthropic adapter — the only place (besides tests) that imports the SDK."""

import anthropic

from ai_core import upstreams
from ai_core.adapters.base import (
    AdapterError,
    AdapterResult,
    BaseAdapter,
    retry_after_of,
    with_image_parts,
)

DEFAULT_MAX_TOKENS = 1024


def _wrap_error(exc):
    """Map SDK exceptions to secret-safe AdapterErrors."""
    if isinstance(exc, anthropic.AuthenticationError):
        return AdapterError("auth_error", retryable=False, safe_message="authentication failed")
    if isinstance(exc, anthropic.RateLimitError):
        # Phase 19 D6: a pooled row cools this key for the provider's
        # `Retry-After` (capped by the gateway) and rotates at once.
        return AdapterError(
            "rate_limit",
            retryable=True,
            safe_message="rate limited",
            retry_after=retry_after_of(exc),
        )
    if isinstance(exc, (anthropic.APITimeoutError, anthropic.APIConnectionError)):
        return AdapterError("timeout", retryable=True, safe_message="connection/timeout error")
    if isinstance(exc, anthropic.APIStatusError):
        retryable = exc.status_code >= 500
        return AdapterError(
            "provider_error",
            retryable=retryable,
            safe_message=f"provider returned status {exc.status_code}",
        )
    return AdapterError("unknown", retryable=False, safe_message=type(exc).__name__)


class AnthropicAdapter(BaseAdapter):
    def _client(self):
        return anthropic.Anthropic(
            api_key=self._api_key(),
            base_url=self.provider.base_url or None,
            timeout=self.read_timeout,
            max_retries=0,  # the gateway owns retry policy
        )

    def _split_messages(self, messages):
        system_parts = [m["content"] for m in messages if m.get("role") == "system"]
        rest = [m for m in messages if m.get("role") != "system"]
        return "\n\n".join(system_parts), rest

    def effective_max_output_tokens(self, params):
        """Phase 19 D4: the request always carries `max_tokens` -- the
        caller's, else DEFAULT_MAX_TOKENS (unchanged behaviour)."""
        return int(params.get("max_tokens", DEFAULT_MAX_TOKENS))

    @staticmethod
    def _image_blocks(images):
        """Phase 7b D5: Anthropic Messages API base64 image blocks
        (fixture `ai_core/tests/fixtures/anthropic_vision_request.json`)."""
        return [
            {
                "type": "image",
                "source": {
                    "type": "base64",
                    "media_type": image.content_type,
                    "data": image.base64(),
                },
            }
            for image in images
        ]

    def _request_kwargs(self, messages, params, images=()):
        if upstreams.is_openrouter(self.provider):
            # Phase 23 D1: only the OpenAI-compatible adapter sends the
            # no-retention object, so this one never talks to OpenRouter.
            raise AdapterError(
                "invalid_request",
                retryable=False,
                safe_message="OpenRouter rows must be openai_compatible",
            )
        system, rest = self._split_messages(messages)
        if images:
            rest = with_image_parts(rest, self._image_blocks(images))
        kwargs = {
            "model": self.provider.model_id,
            "messages": rest,
            "max_tokens": int(params.get("max_tokens", DEFAULT_MAX_TOKENS)),
        }
        if system:
            kwargs["system"] = system
        if "temperature" in params:
            kwargs["temperature"] = params["temperature"]
        return kwargs

    def complete(self, messages, params, *, purpose="", images=()):
        kwargs = self._request_kwargs(messages, params, images)
        try:
            response = self._client().messages.create(**kwargs)
        except Exception as exc:  # noqa: BLE001 — mapped to safe errors
            raise _wrap_error(exc) from exc
        text = "".join(b.text for b in response.content if getattr(b, "type", "") == "text")
        return AdapterResult(
            text=text,
            input_tokens=response.usage.input_tokens,
            output_tokens=response.usage.output_tokens,
            finish_reason=response.stop_reason or "",
            raw_usage={
                "input_tokens": response.usage.input_tokens,
                "output_tokens": response.usage.output_tokens,
            },
        )

    def stream(self, messages, params, *, purpose=""):
        text_parts = []
        try:
            with self._client().messages.stream(**self._request_kwargs(messages, params)) as stream:
                for chunk in stream.text_stream:
                    text_parts.append(chunk)
                    yield chunk
                final = stream.get_final_message()
        except AdapterError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise _wrap_error(exc) from exc
        return AdapterResult(
            text="".join(text_parts),
            input_tokens=final.usage.input_tokens,
            output_tokens=final.usage.output_tokens,
            finish_reason=final.stop_reason or "",
            raw_usage={
                "input_tokens": final.usage.input_tokens,
                "output_tokens": final.usage.output_tokens,
            },
        )
