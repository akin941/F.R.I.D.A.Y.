"""The two OpenRouter lookups `manage.py setup_brain` makes (Phase 23 D7).

Neither is a model call: the public list of zero-data-retention endpoints and
what the owner's own key may spend. Model calls go through the gateway only
(ADR-003).

One fixed host, no redirect, no proxy or netrc from the environment, a time
limit and a size cap. The key travels in the `Authorization` header of the
key lookup only and is in no URL, error or log.
"""

import json
import re
import time
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

import httpx

BASE_URL = "https://openrouter.ai/api/v1"
TIMEOUT_SECONDS = 15
# For a whole answer: the time limit above restarts with every piece.
DEADLINE_SECONDS = 60
# The list was 1.3 MB (about 1200 entries) on 2026-12-23.
ZDR_MAX_BYTES = 10 * 1024 * 1024
KEY_MAX_BYTES = 64 * 1024
# What may go into a header: anything else would make the HTTP library quote
# the value in its error.
_HEADER_SAFE = re.compile(r"[!-~]{1,512}")

# `OpenRouterError.code`
UNREACHABLE = "unreachable"
REFUSED = "refused"  # 401 / 403: the key is not accepted
BAD_STATUS = "bad_status"
TOO_LARGE = "too_large"
UNREADABLE = "unreadable"


class OpenRouterError(Exception):
    """A lookup failed. `code` is one of the constants above; there is no
    other detail, so nothing of the request or the answer can leak."""

    def __init__(self, code):
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class ZdrEndpoint:
    model_id: str
    tag: str
    # None when the list does not say plainly true or false.
    safety_retention: bool | None

    @property
    def upstream(self):
        """`google-vertex/global` -> `google-vertex`: what `provider.only` names."""
        return self.tag.partition("/")[0]


@dataclass(frozen=True)
class KeyInfo:
    """What the key may spend (USD); None = not reported, or no limit."""

    limit: Decimal | None = None
    limit_reset: str = ""
    limit_remaining: Decimal | None = None
    usage_monthly: Decimal | None = None


def _amount(value):
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        return None
    try:
        amount = Decimal(str(value))
    except InvalidOperation:
        return None
    return amount if amount.is_finite() else None


class OpenRouterClient:
    # Test seam: an `httpx.MockTransport`. None in production.
    transport = None

    def _get(self, path, *, max_bytes, headers=None):
        problem = None
        body = b""
        started = time.monotonic()
        try:
            with (
                httpx.Client(
                    transport=self.transport,
                    timeout=TIMEOUT_SECONDS,
                    follow_redirects=False,
                    trust_env=False,
                ) as client,
                client.stream("GET", f"{BASE_URL}{path}", headers=headers or {}) as response,
            ):
                if response.status_code in (401, 403):
                    problem = REFUSED
                elif response.status_code != 200:
                    problem = BAD_STATUS
                else:
                    for piece in response.iter_bytes():
                        body += piece
                        if len(body) > max_bytes:
                            problem = TOO_LARGE
                            break
                        if time.monotonic() - started > DEADLINE_SECONDS:
                            problem = UNREACHABLE
                            break
        except (httpx.HTTPError, httpx.InvalidURL, OSError):
            problem = UNREACHABLE
        if problem is None:
            try:
                return json.loads(body)
            except (ValueError, RecursionError):
                problem = UNREADABLE
        # Raised outside every `except`: the library's error, which holds the
        # request and its headers, is not chained to this one.
        raise OpenRouterError(problem)

    def zdr_endpoints(self):
        """The public no-retention list (no key sent). Entries of another
        shape are left out; a list without a single usable one is an error."""
        payload = self._get("/endpoints/zdr", max_bytes=ZDR_MAX_BYTES)
        rows = payload.get("data") if isinstance(payload, dict) else None
        found = []
        for row in rows if isinstance(rows, list) else []:
            if not isinstance(row, dict):
                continue
            model_id, tag = row.get("model_id"), row.get("tag")
            if isinstance(model_id, str) and isinstance(tag, str):
                retention = row.get("safety_retention")
                found.append(
                    ZdrEndpoint(
                        model_id=model_id,
                        tag=tag,
                        safety_retention=retention if isinstance(retention, bool) else None,
                    )
                )
        if not found:
            raise OpenRouterError(UNREADABLE)
        return found

    def key_info(self, api_key):
        """`GET /key` for the owner's key. Every field is optional: the
        envelope is not documented for certain, so `data` or the bare object
        is read and an unknown shape is an empty `KeyInfo`."""
        if not _HEADER_SAFE.fullmatch(api_key or ""):
            raise OpenRouterError(REFUSED)
        payload = self._get(
            "/key", max_bytes=KEY_MAX_BYTES, headers={"Authorization": f"Bearer {api_key}"}
        )
        fields = payload if isinstance(payload, dict) else {}
        if isinstance(fields.get("data"), dict):
            fields = fields["data"]
        reset = fields.get("limit_reset")
        return KeyInfo(
            limit=_amount(fields.get("limit")),
            limit_reset=reset if reset in ("daily", "weekly", "monthly") else "",
            limit_remaining=_amount(fields.get("limit_remaining")),
            usage_monthly=_amount(fields.get("usage_monthly")),
        )
