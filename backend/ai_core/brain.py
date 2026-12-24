"""Friday's brain: three OpenRouter rows, what must hold before they are used,
and whether one is connected (Phase 23 D4, D5, D7, D9; ADR-023).

`manage.py setup_brain` creates the rows switched off and turns each on only
after the public no-retention list names its model on an allowed upstream, the
owner typed a consent and one small trial call passed. So a brain row that is
active and may receive personal data has passed all three.

No model call and no write here; the command does both.
"""

import json
import math
import os
import socket
import ssl
import threading
from contextlib import suppress
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

import httpx

from ai_core import budgets, pools
from ai_core.gateway import InferenceGateway
from ai_core.models import AIBudget, ModelProvider, ModelTier
from ai_core.routing import CLOUD, LOCAL, effective_locality
from ai_core.upstreams import may_receive_personal_data

BASE_URL = "https://openrouter.ai/api/v1"
KEY_ENV = "OPENROUTER_API_KEY"
CHAT = ModelProvider.Capability.CHAT
EMBEDDING = ModelProvider.Capability.EMBEDDING

# A reported upstream may be a display name. Closed: any other name counts as
# not allowed ("Google AI Studio", for one, is not Google Vertex).
UPSTREAM_NAMES = {"Amazon Bedrock": "amazon-bedrock", "Google": "google-vertex"}


@dataclass(frozen=True)
class BrainRow:
    name: str
    title: str  # in the owner's language
    model_id: str
    priority: int
    price: tuple  # USD per million tokens, in and out
    ceiling: tuple
    upstreams: tuple
    capability: str = CHAT
    tiers: tuple = ()
    max_output_tokens: int | None = None

    def fields(self):
        """Every stored field this row fixes. A difference in one of them means
        the row is no longer the one that was tried."""
        return {
            "provider_type": ModelProvider.ProviderType.OPENAI_COMPATIBLE,
            "capability": self.capability,
            "model_id": self.model_id,
            "base_url": BASE_URL,
            "api_key_env_var": KEY_ENV,
            "locality": ModelProvider.Locality.CLOUD,
            "priority": self.priority,
            "input_price_per_mtok": self.price[0],
            "output_price_per_mtok": self.price[1],
            "ceiling_input_price_per_mtok": self.ceiling[0],
            "ceiling_output_price_per_mtok": self.ceiling[1],
            "max_output_tokens": self.max_output_tokens,
            "upstream_providers": list(self.upstreams),
        }


def _usd(*amounts):
    return tuple(Decimal(amount) for amount in amounts)


# Prices read from OpenRouter on 2026-12-23. Haiku costs five times as much for
# a prompt of 100,000 tokens or more: its ceiling is that price.
DAILY = BrainRow(
    name="brain-daily",
    title="Günlük beyin (Claude Haiku 5.5)",
    model_id="anthropic/claude-haiku-5.5",
    priority=2,
    tiers=(ModelTier.Tier.CHEAP, ModelTier.Tier.MID),
    price=_usd("0.10", "0.50"),
    ceiling=_usd("0.50", "2.50"),
    upstreams=("amazon-bedrock", "google-vertex"),
    max_output_tokens=4096,
)
STRONG = BrainRow(
    name="brain-strong",
    title="Güçlü beyin (Claude Sonnet 5.6)",
    model_id="anthropic/claude-sonnet-5.6",
    priority=3,
    tiers=(ModelTier.Tier.STRONG,),
    price=_usd("2", "10"),
    ceiling=_usd("2", "10"),
    upstreams=("amazon-bedrock", "google-vertex"),
    max_output_tokens=4096,
)
MEMORY = BrainRow(
    name="brain-embedding",
    title="Anı arama (Amazon Titan)",
    model_id="amazon/titan-embed-text-v2",
    capability=EMBEDDING,
    priority=2,
    price=_usd("0.02", "0"),
    ceiling=_usd("0.02", "0"),
    upstreams=("amazon-bedrock",),
)
ROWS = (DAILY, STRONG, MEMORY)
NAMES = tuple(row.name for row in ROWS)
# What decides where a request goes and with which key. After a change here the
# row has to be tried again; a price or a priority is only corrected.
ROUTE_FIELDS = (
    "provider_type",
    "capability",
    "model_id",
    "base_url",
    "api_key_env_var",
    "upstream_providers",
)


def is_connected(provider):
    """Did this brain row pass everything, and may it still serve?"""
    return provider.is_active and may_receive_personal_data(provider)


# --- the no-retention list


def zdr_gap(row, endpoints):
    """Why the public list does not let `row` receive personal data ("" = it
    does): `not_listed` on an allowed upstream, or `safety_retention`.

    Stricter than "one good endpoint is enough": a request may reach any allowed
    upstream that is listed, so every one of them must keep nothing."""
    mine = [
        endpoint
        for endpoint in endpoints
        if endpoint.model_id == row.model_id and endpoint.upstream in row.upstreams
    ]
    if not mine:
        return "not_listed"
    if any(endpoint.safety_retention is not False for endpoint in mine):
        return "safety_retention"
    return ""


def upstream_allowed(row, reported):
    """Is the upstream an answer named one of the row's? OpenRouter documents no
    such name, so an answer without one passes: the request itself allowed no
    other upstream (`only`, `zdr`, `data_collection: deny`)."""
    if not reported:
        return True
    slug = UPSTREAM_NAMES.get(reported, reported)
    return slug.partition("/")[0] in row.upstreams


# --- the embedding trial

# The first two say the same thing, the third something else.
TRIAL_SENTENCES = (
    "Yarın sabah erken kalkıp koşuya çıkacağım.",
    "Yarın erkenden uyanıp koşmaya gideceğim.",
    "Bu bilgisayarın ekran kartı bozulmuş.",
)


def _cosine(one, other):
    size = math.sqrt(math.fsum(x * x for x in one)) * math.sqrt(math.fsum(x * x for x in other))
    return math.fsum(x * y for x, y in zip(one, other, strict=True)) / size


def embedding_width(vectors):
    """The width of the trial's vectors, or 0 when they are not three usable
    vectors of one width."""
    if len(vectors) != len(TRIAL_SENTENCES):
        return 0
    widths = {len(vector) for vector in vectors}
    if len(widths) != 1 or not min(widths):
        return 0
    for vector in vectors:
        numbers = all(
            isinstance(x, int | float) and not isinstance(x, bool) and math.isfinite(x)
            for x in vector
        )
        if not numbers or not any(vector):
            return 0
    return widths.pop()


def understands_turkish(vectors):
    """Are the two paraphrases closer to each other than either is to the
    unrelated sentence?"""
    first, second, other = vectors
    return _cosine(first, second) > max(_cosine(first, other), _cosine(second, other))


# --- local rows whose server or model is gone (D5)

PROBE_CONNECT_SECONDS = 2
PROBE_READ_SECONDS = 5
PROBE_MAX_BYTES = 1024 * 1024
NO_SERVER = "server"
NO_MODEL = "model"
# Test seam: an `httpx.MockTransport`. None in production.
probe_transport = None


def _same_model(wanted, listed):
    """Ollama lists `name:latest` for a row that says `name`."""
    return listed in (wanted, f"{wanted}:latest")


def _is_tls(error):
    """Did a server answer, but with a certificate problem?"""
    while error is not None:
        if isinstance(error, ssl.SSLError):
            return True
        error = error.__cause__ or error.__context__
    return False


# What a server's model list says about a row's model.
LISTED = "listed"
NOT_LISTED = "not_listed"
NO_CONNECTION = "no_connection"  # nothing accepts a connection there
SILENT = "silent"  # a timeout, a broken connection or a server error
REFUSED = "refused"  # 401 or 403
UNCLEAR = "unclear"  # any other answer


class _TotalTime:
    """Shuts a request's connection `seconds` after the start. httpx's read
    timeout starts anew with every piece, so a server that sends its headers a
    byte at a time would hold the request far longer; httpx has no limit for
    the whole. `trace` (a documented request extension) gives the socket away.

    It cannot end what comes before the first byte of HTTP. The connect (to each
    address of the name) and the TLS handshake are bounded by the connect
    timeout (`PROBE_CONNECT_SECONDS`), not by this limit; the name lookup by
    neither, only by the system's own resolver."""

    def __init__(self, seconds):
        self.over = False
        self._sockets = []
        self._timer = threading.Timer(seconds, self._end)
        self._timer.daemon = True

    def __enter__(self):
        self._timer.start()
        return self

    def __exit__(self, *error):
        self._timer.cancel()

    def trace(self, event, info):
        if event in ("connection.connect_tcp.complete", "connection.start_tls.complete"):
            self._sockets.append(info["return_value"].get_extra_info("socket"))
            if self.over:  # the time ran out while connecting
                self._end()

    def _end(self):
        self.over = True
        for connection in self._sockets:
            with suppress(OSError):  # already closed, or now inside a TLS one
                connection.shutdown(socket.SHUT_RDWR)


def _model_list_answer(provider, *, read_seconds, key="", total_seconds=None):
    """Ask the row's server for its `/models` (no model call) and look the
    row's model up in it. `total_seconds` also ends an answer that only
    trickles, its headers or its body: that is `SILENT`."""
    if total_seconds is None:
        return _read_model_list(provider, read_seconds, key)
    with _TotalTime(total_seconds) as limit:
        answer = _read_model_list(provider, read_seconds, key, limit)
        return SILENT if limit.over else answer


def _read_model_list(provider, read_seconds, key, limit=None):
    timeout = httpx.Timeout(read_seconds, connect=PROBE_CONNECT_SECONDS)
    # As bytes: a key that is no valid header value is an httpx error below,
    # whose text is not used.
    headers = {"Authorization": b"Bearer " + os.fsencode(key)} if key else {}
    body = b""
    try:
        with (
            httpx.Client(
                transport=probe_transport, timeout=timeout, follow_redirects=False, trust_env=False
            ) as client,
            client.stream(
                "GET",
                f"{provider.base_url.rstrip('/')}/models",
                headers=headers,
                extensions={"trace": limit.trace} if limit else None,
            ) as response,
        ):
            if response.status_code in (401, 403):
                return REFUSED
            if response.status_code != 200:
                return SILENT if response.status_code >= 500 else UNCLEAR
            for piece in response.iter_bytes():
                body += piece
                if len(body) > PROBE_MAX_BYTES:
                    return UNCLEAR
                if limit is not None and limit.over:
                    return SILENT
    except (httpx.ConnectError, httpx.ConnectTimeout) as error:
        return UNCLEAR if _is_tls(error) else NO_CONNECTION
    except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError):
        return SILENT
    except (httpx.HTTPError, httpx.InvalidURL, OSError):
        return UNCLEAR
    try:
        payload = json.loads(body)
    except (ValueError, RecursionError):
        return UNCLEAR
    models = payload.get("data") if isinstance(payload, dict) else None
    if models is None and isinstance(payload, dict) and payload.get("object") == "list":
        models = []  # Ollama without a single model answers `"data": null`
    if not isinstance(models, list):
        return UNCLEAR
    names = [model.get("id") for model in models if isinstance(model, dict)]
    return LISTED if any(_same_model(provider.model_id, name) for name in names) else NOT_LISTED


def local_row_gap(provider):
    """`NO_SERVER`, `NO_MODEL` or "" for a local row, from its server's own
    `/models` (no key sent). Only a clear answer counts: a busy server, a
    refusal, a certificate problem or an unknown shape is not "gone".
    `NO_SERVER` may still mean "not started": the owner decides."""
    answer = _model_list_answer(provider, read_seconds=PROBE_READ_SECONDS)
    return {NO_CONNECTION: NO_SERVER, NOT_LISTED: NO_MODEL}.get(answer, "")


def local_row_answer(provider, *, seconds):
    """The strict question, for the setup page: `LISTED` only when the local
    row's server names its model. Any doubt is its own answer, and no
    connection counts as `SILENT`.

    The row's own key goes along, since a speech server started with a key
    lists nothing without it: only to a local row's server, never through a
    proxy or a redirect. A row that is not local is refused."""
    if effective_locality(provider) != LOCAL:
        raise ValueError("only a local row is asked")
    slots = pools.set_slots(provider)
    key = os.environ[pools.slot_env_name(provider, slots[0])] if slots else ""
    answer = _model_list_answer(provider, read_seconds=seconds, key=key, total_seconds=seconds)
    return SILENT if answer == NO_CONNECTION else answer


def dead_local_rows():
    """`(row, NO_SERVER | NO_MODEL)` of every active local chat or embedding
    row that cannot answer."""
    found = []
    for provider in ModelProvider.objects.filter(
        is_active=True,
        capability__in=[CHAT, EMBEDDING],
        provider_type=ModelProvider.ProviderType.OPENAI_COMPATIBLE,
    ).order_by("capability", "priority", "name"):
        if effective_locality(provider) != LOCAL:
            continue
        gap = local_row_gap(provider)
        if gap:
            found.append((provider, gap))
    return found


def other_cloud_rows():
    """Active cloud chat rows with a key that share a tier with a brain row."""
    tiers = [tier for row in ROWS for tier in row.tiers]
    rows = (
        ModelProvider.objects.filter(is_active=True, capability=CHAT, tiers__tier__in=tiers)
        .exclude(name__in=NAMES)
        .order_by("priority", "name")
        .distinct()
    )
    return [row for row in rows if effective_locality(row) == CLOUD and pools.has_key(row)]


# --- what the HUD, the chat and preflight show (D9)

CONNECTED = "connected"
RESTRICTED = "restricted"  # answers, but not with personal data
OTHER = "other"  # no brain row; another cloud row (or the test model) answers
LOCAL_ONLY = "local"  # only models on this Mac; whether they run is not known
NOT_CONNECTED = "none"
# From here the screen warns.
WARN_PERCENT = 80


def state():
    """Can Friday answer, and with what? Read from the rows the gateway would
    use for a chat turn, without asking any of them."""
    rows = InferenceGateway().eligible_providers(purpose="chat")
    daily = next((row for row in rows if row.name == DAILY.name), None)
    if daily is not None:
        return CONNECTED if may_receive_personal_data(daily) else RESTRICTED
    fake = ModelProvider.ProviderType.FAKE
    if any(row.provider_type == fake or effective_locality(row) == CLOUD for row in rows):
        return OTHER
    return LOCAL_ONLY if rows else NOT_CONNECTED


@dataclass(frozen=True)
class Month:
    """This calendar month against `total_monthly`."""

    spent: Decimal
    limit: Decimal
    resets_on: date

    @property
    def percent(self):
        return int(self.spent / self.limit * 100) if self.limit > 0 else 100

    @property
    def exhausted(self):
        return self.spent >= self.limit

    @property
    def warning(self):
        return self.percent >= WARN_PERCENT


def month(now=None):
    """This month's spend and limit, or None without an active total."""
    budget = AIBudget.objects.filter(name=budgets.TOTAL_BUDGET_NAME, is_active=True).first()
    if budget is None or budget.monthly_limit_usd is None:
        return None
    first = budgets.window_start("monthly", now).date()
    next_first = (
        first.replace(year=first.year + 1, month=1)
        if first.month == 12
        else first.replace(month=first.month + 1)
    )
    return Month(
        spent=budgets.spent(budget, "monthly", now=now),
        limit=budget.monthly_limit_usd,
        resets_on=next_first,
    )
