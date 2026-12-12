"""Declarative HTTP bridges (Phase 15 D3, ADR-010 amendment 2026-12-04).

A keyless or vault-keyed public REST API becomes a connector by a
reviewed manifest module that lists `HttpOperation`s and exports
`BRIDGE = HttpBridge(OPERATIONS)` -- no new Python per API. The manifest
is an ordinary `native` manifest: the read pipeline (serializer, scope
check, per-call class, scrub, size cap, fence, `connector.read` audit) is
unchanged; only the last hop is this executor.

An operation declares: one host (a fixed DNS name, or a template whose
only parameter is a closed enum, e.g. `{lang}.wikipedia.org`), a path
template (segments typed by the serializer, percent-encoded, never `.`
or `..`), a query mapping (argument -> parameter, or a literal), a
response **projection** (only declared fields survive; lists capped), a
byte cap, a cache TTL, an optional vault credential and an optional count
of same-host https redirects. Its pin is the sha256 of that declared
shape, so widening an operation is a reviewed manifest change.

The executor (`fetch_json`) never trusts the network:
- the SSRF guard (`connectors.http_guard`): a DNS name only, every
  resolved address public; the connection goes to that validated IP
  literal with the `Host` header and TLS SNI/verification set to the
  hostname (no DNS rebinding between check and connect), a fresh client
  per request (no pooled connection reused across hosts);
- `trust_env=False` (no proxy env), `Accept-Encoding: identity` (a
  compressed body is refused), redirects not followed except declared
  same-host https ones (the guard re-run on each hop, the credential
  never re-sent across hosts);
- a total deadline, a streamed byte cap, a content-type allowlist and a
  JSON depth cap;
- a per-manifest fixed-window rate limit (shared across workspaces) that
  fails `rate_limited`, an upstream 429 / `Retry-After` honoured the
  same way, and a short cache of public (credential-less) results keyed
  on the operation and the argument hash.
No error text from upstream ever leaves: closed codes only.
"""

import hashlib
import json
import re
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote, urljoin, urlsplit

import httpx
from django.conf import settings
from django.core.cache import cache

from connectors import http_guard
from connectors.bridges import NativeHealth
from connectors.mcp_client import CallResult, ConnectorError

JSON_TYPES = ("application/json",)
MAX_JSON_DEPTH = 32
MAX_FANOUT = 30
_PLACEHOLDER = re.compile(r"\{([a-z][a-z0-9_]{0,31})\}")
_RESERVED_HEADERS = frozenset(
    {
        "host",
        "user-agent",
        "accept",
        "accept-encoding",
        "content-length",
        "content-type",
        "transfer-encoding",
        "connection",
        "cookie",
        "referer",
    }
)
_HOST_TEMPLATE = re.compile(r"\A[a-z0-9.\-{}_]+\Z")

# Tests swap this for an `httpx.MockTransport`; production uses the default.
_transport = None
_resolver = None


@dataclass(frozen=True)
class HttpOperation:
    """One declared GET. See the module docstring."""

    server_tool: str
    host: str
    path: str
    query: dict = field(default_factory=dict)  # param -> "arg:<name>" | literal
    host_params: dict = field(default_factory=dict)  # name -> tuple of allowed values
    projection: Any = None  # see `project`
    list_cap: int = 20
    max_bytes: int = 262_144
    cache_seconds: int = 300
    same_host_redirects: int = 0
    credential: str = ""  # a vault name bound to this manifest
    auth: str = ""  # "" | "bearer" | "header:<Name>"
    accept: tuple = JSON_TYPES
    # A licence attribution every result carries (`attribution` key).
    attribution: str = ""
    # Phase 15 branch 5: a gated write (`POST`), sent once through the
    # connector write pipeline. `body` maps JSON fields (or, with
    # `body_format="text"`, the single `text` field) to `"arg:<name>"` or a
    # literal; `request_headers` maps extra headers the same way (reserved
    # ones refused). Never cached, never redirected.
    method: str = "GET"
    body: dict = field(default_factory=dict)
    body_format: str = "json"
    request_headers: dict = field(default_factory=dict)
    # Phase 15 branch 6b: a named response reducer registered on the bridge
    # (`HttpBridge.reducers`), run on the parsed JSON before the projection
    # -- for APIs whose useful text is spread over nested arrays (Notion's
    # rich text). Part of the pin when set.
    reducer: str = ""

    def shape(self) -> dict:
        shape = {
            "server_tool": self.server_tool,
            "host": self.host,
            "path": self.path,
            "query": dict(sorted(self.query.items())),
            "host_params": {k: list(v) for k, v in sorted(self.host_params.items())},
            "projection": self.projection,
            "list_cap": self.list_cap,
            "max_bytes": self.max_bytes,
            "same_host_redirects": self.same_host_redirects,
            "credential": self.credential,
            "auth": self.auth,
            "accept": list(self.accept),
            "attribution": self.attribution,
        }
        if self.method != "GET":
            # Only for writes, so every existing GET pin is unchanged.
            shape.update(
                {
                    "method": self.method,
                    "body": dict(sorted(self.body.items())),
                    "body_format": self.body_format,
                    "request_headers": dict(sorted(self.request_headers.items())),
                }
            )
        elif self.request_headers:
            # A GET may carry literal headers only (e.g. an API version);
            # only then part of the pin, so existing GET pins are unchanged.
            shape["request_headers"] = dict(sorted(self.request_headers.items()))
        if self.reducer:
            shape["reducer"] = self.reducer
        return shape

    def pin(self) -> str:
        material = json.dumps(self.shape(), sort_keys=True, separators=(",", ":"), default=str)
        return hashlib.sha256(material.encode()).hexdigest()


def validate_operation(op: HttpOperation) -> None:
    """Boot-time check (a programming error in a reviewed commit)."""
    if not _HOST_TEMPLATE.match(op.host):
        raise ValueError(f"{op.server_tool}: bad host {op.host!r}")
    host_names = set(_PLACEHOLDER.findall(op.host))
    if host_names != set(op.host_params):
        raise ValueError(f"{op.server_tool}: host parameters must be declared enums")
    for values in op.host_params.values():
        if not values or not all(re.match(r"\A[a-z0-9-]{1,20}\Z", v) for v in values):
            raise ValueError(f"{op.server_tool}: host parameter values must be short labels")
    if host_names:
        sample = op.host
        for name in host_names:
            sample = sample.replace("{" + name + "}", op.host_params[name][0])
        http_guard.check_host(sample)
    else:
        http_guard.check_host(op.host)
    if not op.path.startswith("/") or "?" in op.path or "#" in op.path:
        raise ValueError(f"{op.server_tool}: path must be absolute without query")
    if op.method not in ("GET", "POST"):
        raise ValueError(f"{op.server_tool}: unknown method {op.method!r}")
    if op.method == "GET" and op.body:
        raise ValueError(f"{op.server_tool}: a GET has no body")
    if op.method == "GET":
        for value in op.request_headers.values():
            if not isinstance(value, str) or value.startswith("arg:"):
                raise ValueError(f"{op.server_tool}: a GET header is a literal")
            if not value.isascii() or any(ch in value for ch in "\r\n\x00") or len(value) > 200:
                raise ValueError(f"{op.server_tool}: a header value must be short ASCII")
    if op.reducer and not re.match(r"\A[a-z][a-z0-9_]{0,40}\Z", op.reducer):
        raise ValueError(f"{op.server_tool}: bad reducer name")
    if op.method == "POST" and op.same_host_redirects:
        raise ValueError(f"{op.server_tool}: a write never follows redirects")
    if op.body_format not in ("json", "text") or (
        op.body_format == "text" and set(op.body) - {"text"}
    ):
        raise ValueError(f"{op.server_tool}: a text body has one `text` field")
    for name in op.request_headers:
        if not re.match(r"\A[A-Za-z0-9-]{1,40}\Z", name) or name.lower() in _RESERVED_HEADERS | {
            "authorization"
        }:
            raise ValueError(f"{op.server_tool}: header {name!r} cannot be declared")
    if op.auth.startswith("header:") and op.auth[7:].lower() in {
        name.lower() for name in op.request_headers
    }:
        raise ValueError(f"{op.server_tool}: a declared header collides with the credential")
    if op.auth and not op.credential:
        raise ValueError(f"{op.server_tool}: auth needs a credential name")
    if op.auth not in ("", "bearer") and not re.match(r"\Aheader:[A-Za-z0-9-]{1,40}\Z", op.auth):
        raise ValueError(f"{op.server_tool}: unknown auth {op.auth!r}")
    if op.auth.startswith("header:") and op.auth[7:].lower() in _RESERVED_HEADERS:
        raise ValueError(f"{op.server_tool}: {op.auth[7:]} cannot carry a credential")
    if not 0 <= op.same_host_redirects <= 2 or not 1 <= op.list_cap <= 100:
        raise ValueError(f"{op.server_tool}: bounds out of range")


# --- request building ---


def _segment(value) -> str:
    text = str(value)
    if text in ("", ".", "..") or "/" in text or "\\" in text:
        raise ConnectorError("not_allowed")
    return quote(text, safe="")


def build_target(op: HttpOperation, arguments: dict) -> tuple[str, str, dict]:
    """`(host, path, params)` for the call. Host parameters must be one of
    the declared values; path parameters are single encoded segments."""
    host = op.host
    for name, allowed in op.host_params.items():
        value = arguments.get(name)
        if value not in allowed:
            raise ConnectorError("not_allowed")
        host = host.replace("{" + name + "}", value)
    path = _PLACEHOLDER.sub(lambda m: _segment(arguments.get(m.group(1), "")), op.path)
    params = {}
    for param, source in op.query.items():
        if isinstance(source, str) and source.startswith("arg:"):
            value = arguments.get(source[4:])
            if value is None or value == "":
                continue
            params[param] = str(value).lower() if isinstance(value, bool) else str(value)
        else:
            params[param] = str(source)
    return host, path, params


# --- the guarded fetch ---


def _deadline_left(deadline: float) -> float:
    left = deadline - time.monotonic()
    if left <= 0:
        raise ConnectorError("timeout")
    return left


def _check_depth(value, depth=0):
    if depth > MAX_JSON_DEPTH:
        raise ConnectorError("protocol_error")
    if isinstance(value, dict):
        for item in value.values():
            _check_depth(item, depth + 1)
    elif isinstance(value, list):
        for item in value:
            _check_depth(item, depth + 1)


def _redirect_target(host: str, path: str, location, *, cross_host=False):
    """A declared https redirect: `(host, path, params)`, or refused.
    Relative, absolute and scheme-relative forms resolve against the
    current URL; the result must stay https on port 443, on the same host
    unless `cross_host` (feeds only: the new host goes through the guard
    again, and no credential is ever attached to a feed)."""
    if not location or "\\" in location or any(ch in location for ch in "\r\n"):
        raise ConnectorError("not_allowed")
    target = urlsplit(urljoin(f"https://{host}{path}", location))
    if target.scheme != "https" or not target.hostname:
        raise ConnectorError("not_allowed")
    if not cross_host and target.hostname != host:
        raise ConnectorError("not_allowed")
    try:
        new_host = http_guard.check_host(target.hostname)
    except http_guard.GuardRefused:
        raise ConnectorError("not_allowed") from None
    if target.port not in (None, 443) or target.username or target.password:
        raise ConnectorError("not_allowed")
    if not target.path.startswith("/"):
        raise ConnectorError("not_allowed")
    return new_host, target.path, httpx.QueryParams(target.query)


SCHEME_PORTS = {"https": 443, "http": 80}


def pinned_url(scheme: str, host: str, path: str, *, params=None, query: str = ""):
    """The guarded dial (Phase 15 D3, generalised in Phase 17 D3 from
    https/443 to http/80 as well): `host` must be a DNS name whose every
    resolved address is public (`http_guard.resolve_public`), and the URL
    returned points at that validated IP literal on the scheme's own port,
    so a DNS answer that changes before the connect (rebinding) is never
    used. `query` is a raw query string kept as written; `params` a mapping
    encoded by httpx. Raises `ConnectorError("not_allowed")` for a refused
    host and `protocol_error` for a URL httpx cannot build."""
    port = SCHEME_PORTS.get(scheme)
    if port is None:
        raise ConnectorError("not_allowed")
    try:
        address = http_guard.resolve_public(host, **({"resolver": _resolver} if _resolver else {}))
    except http_guard.GuardRefused as exc:
        raise ConnectorError("not_allowed") from exc
    try:
        if query:
            return httpx.URL(
                scheme=scheme, host=address, port=port, path=path, query=query.encode("ascii")
            )
        return httpx.URL(scheme=scheme, host=address, port=port, path=path, params=params)
    except (httpx.InvalidURL, ValueError, UnicodeEncodeError):
        raise ConnectorError("protocol_error") from None


def guarded_client(timeout: float) -> httpx.Client:
    """A fresh client per request: no redirects followed, no proxy env, no
    cookie jar carried over, no pooled connection reused across hosts."""
    return httpx.Client(
        transport=_transport, timeout=timeout, follow_redirects=False, trust_env=False
    )


def pinned_request(client: httpx.Client, url: httpx.URL, host: str, *, headers: dict):
    """A GET to the pinned `url` with `Host` (and, over https, TLS SNI and
    certificate verification) set to the original hostname."""
    extensions = {"sni_hostname": host} if url.scheme == "https" else {}
    return client.build_request("GET", url, headers=headers, extensions=extensions)


def fetch(
    op: HttpOperation,
    host: str,
    path: str,
    params: dict,
    *,
    headers: dict,
    deadline,
    cross_host_redirects: int = 0,
):
    """One guarded GET (+ declared redirects). Returns `(content_type,
    body_bytes)`; raises `ConnectorError` with a closed code. Cross-host
    redirects are for credential-less feeds only."""
    if cross_host_redirects and headers:
        raise ConnectorError("not_allowed")
    cross_host = cross_host_redirects > 0
    redirects_left = cross_host_redirects if cross_host else op.same_host_redirects
    while True:
        url = pinned_url("https", host, path, params=params)
        # httpx timeouts are per phase (connect, write, each read); the total
        # deadline is re-checked between chunks, so one call may overshoot
        # it by at most one phase timeout.
        timeout = min(_deadline_left(deadline), float(settings.CONNECTOR_READ_TIMEOUT_SECONDS))
        request_headers = {
            "Host": host,
            "User-Agent": settings.FRIDAY_HTTP_USER_AGENT,
            "Accept": ", ".join(op.accept),
            "Accept-Encoding": "identity",
            **headers,
        }
        with guarded_client(timeout) as client:
            request = pinned_request(client, url, host, headers=request_headers)
            try:
                response = client.send(request, stream=True)
            except httpx.TimeoutException:
                raise ConnectorError("timeout") from None
            except httpx.HTTPError:
                raise ConnectorError("transport_error") from None
            try:
                if response.status_code in (301, 302, 303, 307, 308) and redirects_left > 0:
                    host, path, params = _redirect_target(
                        host, path, response.headers.get("location"), cross_host=cross_host
                    )
                    redirects_left -= 1
                    continue
                if response.status_code == 429:
                    raise ConnectorError("rate_limited", upstream=True)
                if response.status_code == 404:
                    raise ConnectorError("target_missing")
                if response.status_code != 200:
                    raise ConnectorError("protocol_error")
                encoding = response.headers.get("content-encoding", "identity").lower()
                if encoding not in ("", "identity"):
                    raise ConnectorError("protocol_error")
                content_type = (
                    response.headers.get("content-type", "").split(";")[0].strip().lower()
                )
                json_ok = "application/json" in op.accept and content_type.endswith("+json")
                if content_type not in op.accept and not json_ok:
                    raise ConnectorError("protocol_error")
                body = bytearray()
                for chunk in response.iter_raw():
                    body.extend(chunk)
                    if len(body) > op.max_bytes:
                        raise ConnectorError("protocol_error")
                    _deadline_left(deadline)
                return content_type, bytes(body)
            except httpx.TimeoutException:
                raise ConnectorError("timeout") from None
            except httpx.HTTPError:
                raise ConnectorError("transport_error") from None
            finally:
                response.close()


def parse_json(body: bytes):
    def refuse_constant(name):
        raise ValueError(name)  # NaN / Infinity are not JSON

    try:
        value = json.loads(body.decode("utf-8"), parse_constant=refuse_constant)
    except (UnicodeDecodeError, ValueError, RecursionError, MemoryError):
        raise ConnectorError("protocol_error") from None
    _check_depth(value)
    return value


# --- projection ---


def _get(value, path: str):
    for part in path.split(".") if path else []:
        if isinstance(value, dict):
            value = value.get(part)
        elif isinstance(value, list) and part.isdigit():
            index = int(part)
            value = value[index] if index < len(value) else None
        else:
            return None
    return value


def _scalar(value):
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value[:2000] if isinstance(value, str) else value
    return None


def project(data, spec, list_cap):
    """Keep only what the spec names. A spec is `{out: "dotted.path"}`
    (a scalar), `{out: ("list.path", {sub spec})}` (a list of projected
    items, capped) or `{out: ("list.path", "item.path")}` (a list of
    scalars, capped). Anything not named never leaves."""
    out = {}
    for key, rule in spec.items():
        if isinstance(rule, str):
            out[key] = _scalar(_get(data, rule))
        else:
            path, inner = rule
            items = _get(data, path)
            if not isinstance(items, list):
                out[key] = []
                continue
            items = items[:list_cap]
            if isinstance(inner, dict):
                out[key] = [project(item, inner, list_cap) for item in items]
            else:
                out[key] = [_scalar(_get(item, inner)) for item in items]
    return out


# --- rate limit and cache ---


def _take_rate_slot(manifest_name: str) -> None:
    window = int(time.time() // 60)
    key = f"connectors:http:rate:{manifest_name}:{window}"
    limit = int(getattr(settings, "CONNECTOR_HTTP_PER_MINUTE", 30))
    try:
        cache.add(key, 0, 120)
        used = cache.incr(key)
    except Exception:  # noqa: BLE001 -- a cache outage fails closed
        raise ConnectorError("rate_limited") from None
    if used > limit:
        raise ConnectorError("rate_limited")


def _cache_key(manifest_name, op, arguments):
    material = json.dumps(arguments, sort_keys=True, default=str)
    digest = hashlib.sha256(f"{op.pin()}:{material}".encode()).hexdigest()
    return f"connectors:http:cache:{manifest_name}:{digest}"


def _secrets(headers: dict) -> list[str]:
    values = []
    for value in headers.values():
        values.append(value)
        if value.startswith("Bearer "):
            values.append(value[len("Bearer ") :])
    return values


# --- writes (Phase 15 branch 5) ---


def _mapped(mapping: dict, arguments: dict) -> dict:
    out = {}
    for key, source in mapping.items():
        if isinstance(source, str) and source.startswith("arg:"):
            value = arguments.get(source[4:])
            if value is None or value == "":
                continue
            out[key] = value
        else:
            out[key] = source
    return out


def _header_value(value) -> str:
    text = str(value)
    if not text.isascii() or any(ch in text for ch in "\r\n\x00") or len(text) > 500:
        raise ConnectorError("not_allowed")
    return text


def send_write(op: HttpOperation, host, path, params, *, headers: dict, arguments, deadline):
    """One guarded POST, sent at most once. Returns `(status, structured)`:
    2xx -> the projected JSON (or `{}`), 4xx -> refused by the server (the
    caller reports a tool error; nothing happened). Raises `ConnectorError`
    with `sent` set once the request reached the transport (a timeout or 5xx
    after that is an unknown outcome, never retried)."""
    try:
        address = http_guard.resolve_public(host, **({"resolver": _resolver} if _resolver else {}))
    except http_guard.GuardRefused as exc:
        raise ConnectorError("not_allowed") from exc
    body = _mapped(op.body, arguments)
    if op.body_format == "text":
        content = str(body.get("text", "")).encode("utf-8")
        content_type = "text/plain; charset=utf-8"
    else:
        content = json.dumps(body, ensure_ascii=False).encode("utf-8")
        content_type = "application/json"
    extra = {
        name: _header_value(value) for name, value in _mapped(op.request_headers, arguments).items()
    }
    timeout = min(_deadline_left(deadline), float(settings.CONNECTOR_WRITE_TIMEOUT_SECONDS))
    try:
        url = httpx.URL(scheme="https", host=address, port=443, path=path, params=params)
    except (httpx.InvalidURL, ValueError):
        raise ConnectorError("protocol_error") from None
    request_headers = {
        **extra,
        "Host": host,
        "User-Agent": settings.FRIDAY_HTTP_USER_AGENT,
        "Accept": "application/json",
        "Accept-Encoding": "identity",
        "Content-Type": content_type,
        **headers,
    }
    sent = False
    try:
        with httpx.Client(
            transport=_transport, timeout=timeout, follow_redirects=False, trust_env=False
        ) as client:
            request = client.build_request(
                "POST",
                url,
                headers=request_headers,
                content=content,
                extensions={"sni_hostname": host},
            )
            sent = True
            response = client.send(request, stream=True)
            try:
                status = response.status_code
                raw = bytearray()
                for chunk in response.iter_raw():
                    raw.extend(chunk)
                    # The write was sent; its response is optional. Stop at
                    # the cap or the deadline without failing the write.
                    if len(raw) > op.max_bytes or time.monotonic() >= deadline:
                        raw = bytearray()
                        break
            finally:
                response.close()
        if 200 <= status < 300:
            if not op.projection or not raw:
                return status, {}
            try:
                return status, project(parse_json(bytes(raw)), op.projection, op.list_cap)
            except ConnectorError:
                return status, {}
        if 400 <= status < 500 and status != 429:
            return status, None
        error = ConnectorError(
            "rate_limited" if status == 429 else "protocol_error", upstream=status == 429
        )
        # A 429 was refused before acting; a 5xx may have acted.
        error.sent = status != 429
        raise error
    except (httpx.ConnectError, httpx.ConnectTimeout):
        # No connection was made: nothing reached the server.
        raise ConnectorError("transport_error") from None
    except httpx.TimeoutException:
        error = ConnectorError("timeout")
        error.sent = sent
        raise error from None
    except httpx.HTTPError:
        error = ConnectorError("transport_error")
        error.sent = sent
        raise error from None


# --- the bridge ---


@dataclass(frozen=True)
class HttpBridge:
    """The `BRIDGE` of a declarative HTTP manifest module."""

    operations: tuple
    server_name: str = "http"
    needs_workspace: bool = True
    # name -> callable(parsed JSON) -> JSON, for operations naming a reducer.
    reducers: dict = field(default_factory=dict, hash=False, compare=False)

    def __post_init__(self):
        names = [op.server_tool for op in self.operations]
        if len(names) != len(set(names)):
            raise ValueError("duplicate operation")
        for op in self.operations:
            validate_operation(op)
            if op.reducer and op.reducer not in self.reducers:
                raise ValueError(f"{op.server_tool}: unknown reducer {op.reducer!r}")

    def operation(self, server_tool):
        return next((op for op in self.operations if op.server_tool == server_tool), None)

    def pins(self) -> dict:
        return {op.server_tool: op.pin() for op in self.operations}

    def _auth_headers(self, manifest, op, workspace):
        if not op.credential:
            return {}
        from connectors.credentials import CredentialUnavailable, credential_value

        try:
            _kind, value = credential_value(workspace, manifest.name, op.credential)
        except CredentialUnavailable:
            raise ConnectorError("not_configured") from None
        if op.auth == "bearer":
            return {"Authorization": f"Bearer {value}"}
        return {op.auth.split(":", 1)[1]: value}

    def call_tool(
        self,
        manifest,
        *,
        server_tool,
        arguments,
        schema_sha256,
        timeout,
        workspace=None,
        write=False,
    ):
        op = self.operation(server_tool)
        if op is None:
            raise ConnectorError("tool_missing")
        if (op.method == "POST") != bool(write):
            # A POST runs only from the gated write pipeline; a GET never
            # from it (CLAUDE.md rule 4).
            raise ConnectorError("not_allowed")
        if op.pin() != schema_sha256:
            raise ConnectorError("pin_mismatch")
        cacheable = op.method == "GET" and not op.credential and op.cache_seconds > 0
        key = _cache_key(manifest.name, op, arguments) if cacheable else None
        if key is not None:
            cached = cache.get(key)
            if cached is not None:
                return CallResult(
                    texts=(), structured=cached, is_error=False, dropped_blocks=0, listing=None
                )
        _take_rate_slot(manifest.name)
        deadline = time.monotonic() + max(1.0, float(timeout))
        host, path, params = build_target(op, arguments)
        headers = self._auth_headers(manifest, op, workspace)
        if op.method == "POST":
            status, structured = send_write(
                op, host, path, params, headers=headers, arguments=arguments, deadline=deadline
            )
            if structured is None:
                return CallResult(
                    texts=(f"The service refused the request (HTTP {status}).",),
                    structured=None,
                    is_error=True,
                    dropped_blocks=0,
                    listing=None,
                )
            if headers:
                dumped = json.dumps(structured, ensure_ascii=False)
                if any(secret and secret in dumped for secret in _secrets(headers)):
                    structured = {}  # an echoed credential is never stored
            return CallResult(
                texts=(),
                structured={**structured, "status": status},
                is_error=False,
                dropped_blocks=0,
                listing=None,
            )
        _content_type, body = fetch(
            op, host, path, params, headers={**op.request_headers, **headers}, deadline=deadline
        )
        data = parse_json(body)
        if op.reducer:
            try:
                data = self.reducers[op.reducer](data)
            except Exception:  # noqa: BLE001 -- any reducer failure fails closed
                raise ConnectorError("protocol_error") from None
        structured = project(data, op.projection, op.list_cap) if op.projection else None
        if structured is None:
            raise ConnectorError("protocol_error")
        if op.attribution:
            structured = {**structured, "attribution": op.attribution}
        if headers:
            # A response that echoes the credential never leaves the bridge.
            dumped = json.dumps(structured, ensure_ascii=False)
            if any(secret and secret in dumped for secret in _secrets(headers)):
                raise ConnectorError("protocol_error")
        if key is not None:
            cache.set(key, structured, op.cache_seconds)
        return CallResult(
            texts=(), structured=structured, is_error=False, dropped_blocks=0, listing=None
        )

    def check_health(self, manifest, *, timeout):
        """No network call: an operation is `ok` when its manifest pin still
        matches its declared shape."""
        pins = self.pins()
        tools = {
            policy.name: (
                "ok" if pins.get(policy.server_tool) == policy.schema_sha256 else "mismatch"
            )
            for policy in manifest.tools
        }
        return NativeHealth(self.server_name, "1", tools=tools)
