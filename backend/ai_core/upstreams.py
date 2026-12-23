"""No-retention routing and the personal-data rule (Phase 23 D1/D2, ADR-023).

OpenRouter forwards a request to one of several upstream hosts. For every row
that points at it, the adapter sends `extra_body.provider` = `NO_RETENTION`
on each chat (sync, stream) and embedding request -- there is no switch --
plus `only` when the row lists `upstream_providers`. Other hosts' requests
are untouched.

`personal_data_gap()` is the ONE answer to "may this row receive personal
data?": the gateway's eligibility check, preflight, the HUD and (through
`no_retention_gap()`, the part that does not depend on the owner's flag)
`manage.py set_provider_personal_data --allow` all use it.

Pure: no database access, no business import (ADR-002).
"""

import os
import re

import httpx

OPENROUTER_HOST = "openrouter.ai"
# `zdr` keeps only zero-data-retention endpoints; `data_collection: deny`
# excludes upstreams that store data or may train on it.
NO_RETENTION = {"zdr": True, "data_collection": "deny"}

MAX_UPSTREAMS = 10
MAX_SLUG_CHARS = 64
# `amazon-bedrock`, `google-vertex`, `google-vertex/global`.
_SLUG = re.compile(r"[a-z0-9][a-z0-9._-]*(?:/[a-z0-9][a-z0-9._-]*)?")

UPSTREAM_NAME_CHARS = 40
_NAME_REFUSED = re.compile(r"[^A-Za-z0-9 ._/()&+-]+")
# The field that names the upstream is not documented for every answer, so
# several spellings are read; anything else is simply "not reported".
_NAME_FIELDS = ("provider", "provider_name")
_NAME_KEYS = ("name", "provider_name", "slug")

# The capabilities whose requests carry `provider_preferences()`.
_ROUTED_CAPABILITIES = ("chat", "embedding")
_ROUTED_PROVIDER_TYPE = "openai_compatible"
# What each SDK falls back to when the row's `base_url` is empty.
_SDK_BASE_URL_ENV = {
    "openai_compatible": "OPENAI_BASE_URL",
    "anthropic": "ANTHROPIC_BASE_URL",
}


def _host(url):
    """The host `url` really connects to: parsed by `httpx`, the client that
    sends the request (lower case, IDNA-encoded), without a root dot."""
    try:
        host = httpx.URL(str(url or "").strip()).raw_host.decode("ascii", "replace")
    except (httpx.InvalidURL, ValueError, TypeError):
        return ""
    return host.lower().rstrip(".")


def is_openrouter(provider):
    """Does this row's request go to `openrouter.ai` or a real subdomain?"""
    url = getattr(provider, "base_url", "")
    if not url:
        env_name = _SDK_BASE_URL_ENV.get(getattr(provider, "provider_type", ""))
        url = os.environ.get(env_name, "") if env_name else ""
    host = _host(url)
    return host == OPENROUTER_HOST or host.endswith(f".{OPENROUTER_HOST}")


def upstream_slugs_error(value):
    """Why `value` is not a valid `upstream_providers` list ("" = valid)."""
    if not isinstance(value, list):
        return "must be a list of upstream slugs"
    if len(value) > MAX_UPSTREAMS:
        return f"at most {MAX_UPSTREAMS} upstreams"
    for slug in value:
        if not isinstance(slug, str) or len(slug) > MAX_SLUG_CHARS or not _SLUG.fullmatch(slug):
            return "each upstream must be a lower-case slug such as amazon-bedrock"
    if len(set(value)) != len(value):
        return "duplicate upstream slugs"
    return ""


def provider_preferences(provider):
    """The `provider` object of a request on this row, or None for a row that
    does not point at OpenRouter. Raises `ValueError` on a malformed stored
    `upstream_providers`: dropping a restriction would widen where the
    request may go, so the adapter sends nothing instead."""
    if not is_openrouter(provider):
        return None
    slugs = getattr(provider, "upstream_providers", None)
    if slugs is None:
        slugs = []
    problem = upstream_slugs_error(slugs)
    if problem:
        raise ValueError(f"upstream_providers: {problem}")
    preferences = dict(NO_RETENTION)
    if slugs:
        preferences["only"] = list(slugs)
    return preferences


def clean_upstream_name(value):
    """A provider-chosen name made safe to store and print, or ""."""
    if isinstance(value, dict):
        value = next((value[key] for key in _NAME_KEYS if isinstance(value.get(key), str)), "")
    if not isinstance(value, str):
        return ""
    # Bounded before the clean-up: the value comes from outside.
    cleaned = " ".join(_NAME_REFUSED.sub(" ", value[:400]).split())
    return cleaned[:UPSTREAM_NAME_CHARS].strip()


def reported_upstream(response):
    """The upstream an answer (or a stream chunk) names, or ""."""
    extra = getattr(response, "model_extra", None)
    for field in _NAME_FIELDS:
        value = getattr(response, field, None)
        if value is None and isinstance(extra, dict):
            value = extra.get(field)
        name = clean_upstream_name(value)
        if name:
            return name
    return ""


def carries_no_retention(provider):
    """Is this an OpenRouter row whose requests carry `NO_RETENTION`? Audio
    and image requests do not, nor does another adapter's request."""
    return (
        is_openrouter(provider)
        and getattr(provider, "provider_type", "") == _ROUTED_PROVIDER_TYPE
        and getattr(provider, "capability", "") in _ROUTED_CAPABILITIES
    )


def no_retention_gap(provider):
    """Why this row's requests carry no no-retention promise strong enough
    for personal data, whatever its flag says ("" = nothing is missing).
    Rows outside OpenRouter are the owner's own decision (the flag)."""
    if not is_openrouter(provider):
        return ""
    if not carries_no_retention(provider):
        return "OpenRouter requests of this kind cannot carry the no-retention setting"
    slugs = getattr(provider, "upstream_providers", None)
    if not slugs:
        return "upstream_providers is empty (set_provider_upstreams)"
    problem = upstream_slugs_error(slugs)
    return f"upstream_providers: {problem}" if problem else ""


def personal_data_gap(provider):
    """Why this row may not receive personal data ("" = it may)."""
    if not provider.personal_data_allowed:
        return "not personal_data_allowed"
    return no_retention_gap(provider)


def may_receive_personal_data(provider):
    return not personal_data_gap(provider)
