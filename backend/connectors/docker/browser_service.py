"""Friday's browser service (Phase 17 D4, ADR-021 decision 6).

Runs ONLY inside the `browser` sidecar (compose profile `browser`, image
`Dockerfile.browser` on the owner-pinned official Playwright Python base)
-- never in web or worker. It listens on the internal `browser` network
(shared with the worker and the egress proxy) and has **no route out**:
Chromium's only way to the internet is the `egress-proxy` sidecar, which
refuses every host off the call's allowlist and every non-public address.

Endpoints, each authenticated with `Authorization: Bearer
<BROWSER_SERVICE_TOKEN>` (constant-time):

- `GET /healthz` -> `{"ok": true}`;
- `POST /render` `{url, call_id, call_secret, hosts, timeout_ms}` ->
  `{"final_url", "html"}` (the rendered DOM, at most `MAX_HTML_BYTES`);
- `POST /screenshot` (same body) -> `{"final_url", "png_base64"}` (one
  viewport PNG, at most `MAX_PNG_BYTES`).

- `POST /act` (Phase 17 D5, the gated `browser_act`): the same body plus
  `steps` (at most `MAX_STEPS`) -> `{"final_url", "outcome", "steps_done",
  "png_base64"?}`: the start page is opened, then the steps run in order;
  the first refused or failed step stops the run with a closed `outcome`
  (`ACT_OUTCOMES`), a screenshot of the page is taken when it is still on
  the allowlist. **No page text is returned.** The steps are checked again
  here (`check_steps`: shape, selectors, the credential/payment rules) and
  every element against the live page before it is touched
  (`element_refusal`): a `fill`/`select` into a password field, an
  `autocomplete` of `cc-*` / `current-password` / `new-password` /
  `one-time-code`, a field whose name, id, label, aria-label or
  placeholder matches `CREDENTIAL_TERMS`, or a payment-card / IBAN value
  is `credential_field`; any file input is `file_input`; a navigation to
  a host off the allowlist aborts the run (`host_not_allowed`). The element
  checked is the one the step really acts on: a `<label>` (or an element
  inside one) is resolved to its control. Errors: `start_failed` (the
  browser or the start page did not open: no step ran) is the only
  failure that proves nothing happened; any other error after that
  (`navigation_failed`, `timeout`, ...) leaves the outcome unknown.

Every call is isolated: its own freshly **spawned process** (killed at a
hard wall-clock cap, `timeout_ms` + `HARD_CAP_GRACE_MS`, below the
worker's HTTP timeout -- the sidecar has stopped before the worker gives
up), a **fresh Chromium process** and one fresh incognito context,
closed when the call ends (no profile, no cookies, no cache survive).
The context authenticates to the proxy as `call_id:call_secret` (the
worker registered both with the proxy just before);
`--proxy-bypass-list=<-loopback>` removes Chromium's implicit loopback
bypass, so nothing skips the proxy. Downloads are refused,
service workers blocked, no permission is granted and prompts are denied
(notifications, geolocation, camera, microphone, clipboard), WebRTC is
removed from the page and limited to proxied traffic, dialogs are
dismissed, popups closed, and every request whose scheme is not http(s)
or whose host is off the call's allowlist is aborted before it reaches the
proxy (which refuses it anyway). The final URL must still be on the
allowlist. The service token is removed from the environment at start
(`take_token`); the call's process, the Playwright driver and Chromium get
only an allowlisted environment (`child_env`: PATH, HOME, locale, ...).
One call at a time (`busy` otherwise; the Mac has 8 GB).
Chromium's own sandbox is not used (it needs user namespaces the hardened
container does not grant): the container is the boundary -- non-root,
read-only root, every capability dropped, no new privileges, no route out.

Errors are closed codes (`bad_request`, `unauthorized`, `busy`, `timeout`,
`navigation_failed`, `host_not_allowed`, `too_large`, `not_allowed`);
nothing is logged about a page (no URL, no content).

Configuration (environment of the sidecar's compose service):

- `BROWSER_SERVICE_TOKEN` -- the bearer (>= 32 characters; the service
  refuses to start without it)
- `BROWSER_PROXY_SERVER` -- the proxy (default `http://egress-proxy:3128`)
- `BROWSER_PORT` -- listen port (default 8080; no published port)

Entry point: `python3 -m connectors.docker.browser_service`.
"""

import base64
import hmac
import json
import logging
import multiprocessing
import os
import re
import threading
import time
import unicodedata
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from connectors import http_guard
from connectors.docker.egress_proxy import CALL_ID_RE, host_allowed

logger = logging.getLogger("friday.browser")

TOKEN_MIN_CHARS = 32
MAX_BODY = 65_536
MAX_URL_CHARS = 2000
MAX_HOSTS = 50
MAX_HTML_BYTES = 2_097_152
MAX_PNG_BYTES = 2_097_152
MAX_TIMEOUT_MS = 30_000
SETTLE_MS = 3_000
# The hard wall-clock cap of one call is its `timeout_ms` plus this grace
# (process start, teardown). The worker's HTTP timeout is `timeout_ms` +
# 5 s (`connectors.bridges.browser.SIDECAR_HTTP_MARGIN_SECONDS`), so the
# sidecar has always stopped -- the call's process killed -- before the
# worker gives up on it.
HARD_CAP_GRACE_MS = 2_000
# The only environment Chromium and the Playwright driver get: never the
# service token or anything else of the container's environment.
CHILD_ENV_NAMES = (
    "PATH",
    "HOME",
    "LANG",
    "LC_ALL",
    "TZ",
    "TMPDIR",
    "XDG_CONFIG_HOME",
    "XDG_CACHE_HOME",
    "FONTCONFIG_PATH",
    "PLAYWRIGHT_BROWSERS_PATH",
)
VIEWPORT = {"width": 1280, "height": 800}
SCHEME_PORTS = {"http": 80, "https": 443}
CHROMIUM_ARGS = (
    # Nothing bypasses the proxy, loopback included.
    "--proxy-bypass-list=<-loopback>",
    # WebRTC: no UDP that is not proxied (the page's RTC objects are also
    # removed by INIT_SCRIPT).
    "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
    "--webrtc-ip-handling-policy=disable_non_proxied_udp",
    "--deny-permission-prompts",
    "--disable-background-networking",
    "--disable-component-update",
    "--disable-domain-reliability",
    "--disable-sync",
    "--dns-prefetch-disable",
    "--no-first-run",
    "--no-pings",
)
INIT_SCRIPT = """
(() => {
  for (const name of ["RTCPeerConnection", "webkitRTCPeerConnection",
                      "RTCDataChannel", "RTCRtpSender", "RTCRtpReceiver"]) {
    try { Object.defineProperty(window, name, {value: undefined, configurable: false}); }
    catch (e) {}
  }
  try {
    Object.defineProperty(navigator, "mediaDevices", {value: undefined, configurable: false});
  } catch (e) {}
})();
"""
CODES = frozenset(
    {
        "bad_request",
        "unauthorized",
        "busy",
        "timeout",
        "navigation_failed",
        "host_not_allowed",
        "too_large",
        "not_allowed",
        # Phase 17 D5 (`/act`): a step's refusal or failure.
        "credential_field",
        "file_input",
        "selector_not_found",
        "selector_ambiguous",
        "step_timeout",
        "step_failed",
        # `/act`: the browser or the start page did not open -- no step ran.
        "start_failed",
    }
)

# --- `/act` (Phase 17 D5) ---

MAX_STEPS = 10
MAX_SELECTOR_CHARS = 300
MAX_VALUE_CHARS = 2000
STEP_MS = 10_000
ACTIONS = ("goto", "click", "fill", "select", "check", "submit", "wait_for")
VALUE_ACTIONS = frozenset({"fill", "select"})
# The closed outcomes of a run (`done` = every step ran).
ACT_OUTCOMES = frozenset(
    {
        "done",
        "credential_field",
        "file_input",
        "selector_not_found",
        "selector_ambiguous",
        "step_timeout",
        "step_failed",
        "host_not_allowed",
        "navigation_failed",
        "timeout",
    }
)
# `autocomplete` tokens of credential and payment fields.
CREDENTIAL_AUTOCOMPLETE = frozenset({"current-password", "new-password", "one-time-code"})
# The closed credential / payment / government-identifier vocabulary
# (Turkish and English, ASCII-folded). A term matches at the start of a word;
# a term of 6+ characters also inside a word (`userPassword`).
CREDENTIAL_TERMS = (
    "password",
    "passwd",
    "passphrase",
    "passcode",
    "parola",
    "sifre",
    "pin",
    "otp",
    "one time",
    "onetime",
    "tek kullanimlik",
    "dogrulama kodu",
    "verification code",
    "2fa",
    "mfa",
    "totp",
    "cvv",
    "cvc",
    "csc",
    "security code",
    "guvenlik kodu",
    "card number",
    "cardnumber",
    "cc number",
    "ccnumber",
    "cc num",
    "ccnum",
    "cardno",
    "card no",
    "cc exp",
    "ccexp",
    "kart numarasi",
    "kart no",
    "kredi karti",
    "banka karti",
    "credit card",
    "debit card",
    "expiry",
    "expiration",
    "exp date",
    "son kullanma",
    "iban",
    "account number",
    "hesap numarasi",
    "hesap no",
    "routing number",
    "sort code",
    "swift",
    "ssn",
    "social security",
    "tc kimlik",
    "tckn",
    "kimlik no",
    "kimlik numarasi",
    "passport",
    "pasaport",
    "api key",
    "apikey",
    "access token",
    "secret",
    "private key",
)
_ENGINE_RE = re.compile(r"\A\s*([A-Za-z_][\w:-]*)\s*=")
_ALLOWED_ENGINES = frozenset({"css", "role"})
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_CAMEL_RE = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_FOLD = str.maketrans({"ı": "i", "İ": "i", "ş": "s", "ğ": "g", "ç": "c", "ö": "o", "ü": "u"})
_DIGITS_RE = re.compile(r"(?<!\d)(?:\d[ ._-]?){12,18}\d(?!\d)")
_IBAN_RE = re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]){11,30}\b")


class ServiceError(Exception):
    def __init__(self, code, status=400):
        self.code = code if code in CODES else "navigation_failed"
        self.status = status
        super().__init__(self.code)


def check_url(value):
    """`(url, host)` of a URL the browser may open: http(s), the scheme's
    own port, no userinfo, a DNS name (no IP literal)."""
    if not isinstance(value, str):
        raise ServiceError("bad_request")
    value = value.strip()
    if not value or len(value) > MAX_URL_CHARS or any(ch in value for ch in "\r\n\t\\ "):
        raise ServiceError("bad_request")
    if has_format_chars(value):
        raise ServiceError("bad_request")
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        raise ServiceError("bad_request") from None
    if parts.scheme not in SCHEME_PORTS or parts.username is not None or "@" in parts.netloc:
        raise ServiceError("not_allowed")
    if port not in (None, SCHEME_PORTS[parts.scheme]):
        raise ServiceError("not_allowed")
    try:
        host = http_guard.check_host(parts.hostname or "")
    except http_guard.GuardRefused:
        raise ServiceError("not_allowed") from None
    return value, host


def validate_request(body):
    """The checked call: `{url, host, call_id, call_secret, hosts,
    timeout_ms}`; `ServiceError` otherwise."""
    if not isinstance(body, dict):
        raise ServiceError("bad_request")
    url, host = check_url(body.get("url"))
    call_id, secret = body.get("call_id"), body.get("call_secret")
    if not isinstance(call_id, str) or not CALL_ID_RE.match(call_id):
        raise ServiceError("bad_request")
    if not isinstance(secret, str) or not 32 <= len(secret) <= 128:
        raise ServiceError("bad_request")
    raw_hosts = body.get("hosts")
    if not isinstance(raw_hosts, list) or not raw_hosts or len(raw_hosts) > MAX_HOSTS:
        raise ServiceError("bad_request")
    hosts = []
    for item in raw_hosts:
        if not isinstance(item, dict) or not isinstance(item.get("include_subdomains"), bool):
            raise ServiceError("bad_request")
        try:
            hosts.append((http_guard.check_host(item.get("host")), item["include_subdomains"]))
        except http_guard.GuardRefused:
            raise ServiceError("bad_request") from None
    if not host_allowed(host, hosts):
        raise ServiceError("host_not_allowed")
    timeout_ms = body.get("timeout_ms")
    if not isinstance(timeout_ms, int) or isinstance(timeout_ms, bool):
        raise ServiceError("bad_request")
    return {
        "url": url,
        "host": host,
        "call_id": call_id,
        "call_secret": secret,
        "hosts": tuple(hosts),
        "timeout_ms": max(1000, min(timeout_ms, MAX_TIMEOUT_MS)),
    }


_FORMAT_CATEGORIES = frozenset({"Cf", "Zl", "Zp"})


def has_format_chars(text) -> bool:
    """Invisible format characters (bidi controls, zero-width spaces, the
    soft hyphen, line/paragraph separators): never in a URL, selector or
    value the owner is shown -- what they read must be what runs."""
    return any(unicodedata.category(ch) in _FORMAT_CATEGORIES for ch in str(text or ""))


def _strip_format(text) -> str:
    return "".join(ch for ch in str(text or "") if unicodedata.category(ch) != "Cf")


def _fold(text) -> str:
    """Words of `text` for the vocabulary: format characters dropped
    (`pass\u200bword`), camelCase split, NFKC, Turkish letters folded to
    ASCII, case-folded, punctuation to spaces."""
    text = _CAMEL_RE.sub(" ", _strip_format(text))
    text = unicodedata.normalize("NFKC", text).translate(_FOLD).casefold()
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return " ".join(re.sub(r"[^a-z0-9]+", " ", text).split())


def credential_text(*texts) -> bool:
    """Whether any of `texts` names a credential or payment field."""
    for raw in texts:
        folded = _fold(raw)
        if not folded:
            continue
        padded = " " + folded
        for term in CREDENTIAL_TERMS:
            compact = term.replace(" ", "")
            if " " + term in padded or (len(compact) >= 6 and compact in folded.replace(" ", "")):
                return True
    return False


def _luhn(digits) -> bool:
    total = 0
    for index, char in enumerate(reversed(digits)):
        value = int(char)
        if index % 2:
            value *= 2
            if value > 9:
                value -= 9
        total += value
    return total % 10 == 0


def payment_value(value) -> bool:
    """A value that looks like a payment card (13-19 digits, Luhn) or an IBAN."""
    text = str(value or "")
    for match in _DIGITS_RE.finditer(text):
        digits = re.sub(r"\D", "", match.group(0))
        if 13 <= len(digits) <= 19 and _luhn(digits):
            return True
    return bool(_IBAN_RE.search(text.upper()))


def _selector_mentions_file(selector) -> bool:
    folded = selector.casefold().replace(" ", "").replace("'", '"')
    return 'type="file"' in folded or "type=file" in folded


def check_selector(value) -> str:
    """A CSS selector or a `role=` selector, else `bad_request`: no other
    Playwright engine (`text=`, `xpath=`, `internal:`), no chaining (`>>`),
    no XPath, no quoted text selector, no control characters."""
    if not isinstance(value, str):
        raise ServiceError("bad_request")
    selector = value.strip()
    if not selector or len(selector) > MAX_SELECTOR_CHARS or _CONTROL_RE.search(selector):
        raise ServiceError("bad_request")
    if has_format_chars(selector):
        raise ServiceError("bad_request")
    # `>>` chains engines; a leading `/`, `(` or `..` is XPath to
    # Playwright; a leading quote is a text selector.
    if ">>" in selector or selector[0] in "/(\"'" or selector.startswith(".."):
        raise ServiceError("bad_request")
    engine = _ENGINE_RE.match(selector)
    if engine and engine.group(1).casefold() not in _ALLOWED_ENGINES:
        raise ServiceError("bad_request")
    if "internal:" in selector.casefold():
        raise ServiceError("bad_request")
    return selector


def check_steps(raw_steps) -> tuple:
    """The checked steps of an `/act` call (also Friday's own request-time
    check, `connectors.browser_act`): each `{"action": "goto", "url"}`,
    `{"action", "selector"}` or, for `fill`/`select`, `{"action",
    "selector", "value"}` -- no other key. Refuses (`ServiceError`) a
    malformed step (`bad_request`), a goto URL off the static rules
    (`not_allowed`), a file input (`file_input`) and a credential or
    payment field or value (`credential_field`). The goto hosts are checked
    against the allowlist by the caller."""
    if not isinstance(raw_steps, list | tuple) or not 1 <= len(raw_steps) <= MAX_STEPS:
        raise ServiceError("bad_request")
    steps = []
    for raw in raw_steps:
        if not isinstance(raw, dict) or raw.get("action") not in ACTIONS:
            raise ServiceError("bad_request")
        action = raw["action"]
        if action == "goto":
            if set(raw) != {"action", "url"}:
                raise ServiceError("bad_request")
            url, _ = check_url(raw["url"])
            steps.append({"action": action, "url": url})
            continue
        expected = (
            {"action", "selector", "value"}
            if action in VALUE_ACTIONS
            else {
                "action",
                "selector",
            }
        )
        if set(raw) != expected:
            raise ServiceError("bad_request")
        selector = check_selector(raw["selector"])
        if _selector_mentions_file(selector):
            raise ServiceError("file_input")
        step = {"action": action, "selector": selector}
        if action in VALUE_ACTIONS:
            value = raw["value"]
            if not isinstance(value, str) or len(value) > MAX_VALUE_CHARS:
                raise ServiceError("bad_request")
            if _CONTROL_RE.search(value.replace("\n", "")) or has_format_chars(value):
                raise ServiceError("bad_request")
            folded = selector.casefold().replace(" ", "").replace("'", '"')
            if (
                credential_text(selector)
                or "password" in folded
                or 'autocomplete="cc-' in folded
                or "autocomplete=cc-" in folded
                or payment_value(value)
            ):
                raise ServiceError("credential_field")
            step["value"] = value
        steps.append(step)
    return tuple(steps)


def element_refusal(action, info) -> str | None:
    """The live element's refusal (a closed code) or None. `info` is what
    `DESCRIBE_SCRIPT` read from the page: never trusted to allow anything
    the static rules refused, only to refuse more."""
    if not isinstance(info, dict):
        return "step_failed"
    if info.get("unresolved"):
        # A label (or an element inside one) whose control could not be
        # resolved to exactly one element: never act on a guess.
        return "step_failed"
    tag = str(info.get("tag") or "").casefold()
    kind = str(info.get("type") or "").casefold()
    if tag == "input" and kind == "file":
        return "file_input"
    if action not in VALUE_ACTIONS:
        return None
    if tag == "input" and kind == "password":
        return "credential_field"
    tokens = str(info.get("autocomplete") or "").casefold().split()
    if any(t.startswith("cc-") or t in CREDENTIAL_AUTOCOMPLETE for t in tokens):
        return "credential_field"
    labels = info.get("labels") if isinstance(info.get("labels"), list) else []
    texts = [info.get(k) for k in ("name", "id", "aria_label", "placeholder")] + labels[:10]
    if credential_text(*(str(t)[:500] for t in texts if t)):
        return "credential_field"
    return None


# Describes the element a step will **really** act on (never its value).
# Playwright's fill/select_option/check/click on a `<label>`, or on a
# non-control element inside one, act on the label's associated control --
# so that control is what is described and checked; a label without exactly
# one control is `unresolved` (refused). Labels come from `target.labels`
# and `aria-labelledby`, resolved in the target's own root (a shadow root
# included). `via_label` says the target was reached through a label.
DESCRIBE_SCRIPT = """
(el) => {
  const text = (node) => ((node && node.textContent) || "").trim().slice(0, 200);
  const isControl = (node) => !!node && (
    ["INPUT", "TEXTAREA", "SELECT", "BUTTON"].includes(node.tagName) || node.isContentEditable
  );
  let target = el;
  let viaLabel = false;
  if (!isControl(el)) {
    const label = el.tagName === "LABEL" ? el : (el.closest ? el.closest("label") : null);
    if (label) {
      viaLabel = true;
      target = label.control || null;
      if (!target) return { unresolved: true, via_label: true };
    }
  }
  const labels = [];
  if (target.labels) { for (const label of target.labels) labels.push(text(label)); }
  const root = target.getRootNode ? target.getRootNode() : document;
  const byId = (id) => (root && root.getElementById ? root.getElementById(id) : null)
    || document.getElementById(id);
  for (const node of [target, el]) {
    const by = node.getAttribute && node.getAttribute("aria-labelledby");
    if (!by) continue;
    for (const id of by.split(/\\s+/)) {
      const ref = id ? byId(id) : null;
      if (ref) labels.push(text(ref));
    }
  }
  if (viaLabel) labels.push(text(el));
  return {
    tag: target.tagName.toLowerCase(),
    type: (target.getAttribute("type") || "").toLowerCase(),
    autocomplete: (target.getAttribute("autocomplete") || "").toLowerCase(),
    name: target.getAttribute("name") || "",
    id: target.id || "",
    aria_label: target.getAttribute("aria-label") || "",
    placeholder: target.getAttribute("placeholder") || "",
    labels: labels.slice(0, 10),
    via_label: viaLabel,
  };
}
"""


def validate_act_request(body):
    """`validate_request` plus the steps; every goto host on the allowlist."""
    call = validate_request(body)
    steps = check_steps(body.get("steps"))
    for step in steps:
        if step["action"] == "goto" and not request_allowed(step["url"], call["hosts"]):
            raise ServiceError("host_not_allowed")
    return dict(call, steps=steps)


def request_allowed(url, hosts) -> bool:
    """Whether Chromium may send a request for `url` towards the proxy."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    if parts.scheme not in SCHEME_PORTS:
        return False
    return host_allowed((parts.hostname or "").lower(), hosts)


def child_env(environ=None) -> dict:
    """The allowlisted environment for the Playwright driver and Chromium
    (`CHILD_ENV_NAMES`): no token, no secret, nothing else."""
    environ = os.environ if environ is None else environ
    return {name: environ[name] for name in CHILD_ENV_NAMES if name in environ}


class Budget:
    """The call's wall-clock budget: every Playwright operation gets only
    what is left of `timeout_ms`, so the steps together never run past it
    (the hard cap in `run_capped` stops the process if one ignores it)."""

    def __init__(self, timeout_ms, *, clock=time.monotonic):
        self._clock = clock
        self._deadline = clock() + timeout_ms / 1000

    def ms(self, cap=None) -> int:
        left = int((self._deadline - self._clock()) * 1000)
        if left <= 0:
            raise ServiceError("timeout")
        return max(1, min(left, cap)) if cap is not None else left


def _scrub_environ():
    """In the call's own process, before Playwright starts its driver (which
    inherits `os.environ`): only the allowlisted names survive."""
    keep = child_env()
    os.environ.clear()
    os.environ.update(keep)


def _run_child(engine, action, call, sender):
    """The call's process (spawned fresh per call): run it, send back
    `("ok", result)` or `("error", code)` -- a closed code, never text."""
    _scrub_environ()
    try:
        result = ("ok", getattr(engine, action)(call))
    except ServiceError as exc:
        result = ("error", exc.code)
    except Exception as exc:  # noqa: BLE001 -- a closed code, never the text
        logger.warning("browser call failed: %s", type(exc).__name__)
        result = ("error", "navigation_failed")
    try:
        sender.send(result)
    finally:
        sender.close()


def run_inline(engine, action, call):
    """The engine in this thread (tests with a fake engine)."""
    return getattr(engine, action)(call)


def run_capped(engine, action, call):
    """The call in a fresh spawned process under a hard wall-clock cap
    (`timeout_ms` + `HARD_CAP_GRACE_MS`). Past it the process is killed:
    the Playwright driver sees its pipe close and takes Chromium down with
    it, and the worker -- whose HTTP timeout is longer -- gets `timeout`
    instead of a sidecar that keeps browsing after it gave up."""
    cap = (call["timeout_ms"] + HARD_CAP_GRACE_MS) / 1000
    context = multiprocessing.get_context("spawn")
    receiver, sender = context.Pipe(duplex=False)
    process = context.Process(target=_run_child, args=(engine, action, call, sender), daemon=True)
    process.start()
    sender.close()
    try:
        if not receiver.poll(cap):
            raise ServiceError("timeout")
        try:
            kind, value = receiver.recv()
        except (EOFError, OSError, ValueError):
            raise ServiceError("navigation_failed") from None
    finally:
        receiver.close()
        if process.is_alive():
            process.kill()
        process.join(5)
    if kind == "ok" and isinstance(value, dict):
        return value
    raise ServiceError(value if isinstance(value, str) else "navigation_failed")


class PlaywrightEngine:
    """One fresh Chromium per call (imported lazily: tests never load it)."""

    def __init__(self, proxy_server):
        self.proxy_server = proxy_server

    def run(self, call, action):
        from playwright.sync_api import Error as PlaywrightError
        from playwright.sync_api import TimeoutError as PlaywrightTimeout
        from playwright.sync_api import sync_playwright

        hosts = call["hosts"]
        budget = Budget(call["timeout_ms"])
        # `/act` only: until the steps start, a failure means no step ran
        # (`start_failed`); after that every failure's outcome is unknown.
        acting = "steps" in call
        stage = {"started": False}
        try:
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(
                    headless=True,
                    args=list(CHROMIUM_ARGS),
                    proxy={"server": self.proxy_server, "bypass": ""},
                    # Never the container's environment (the service token).
                    env=child_env(),
                    timeout=budget.ms(),
                )
                try:
                    context = browser.new_context(
                        proxy={
                            "server": self.proxy_server,
                            "username": call["call_id"],
                            "password": call["call_secret"],
                            "bypass": "",
                        },
                        accept_downloads=False,
                        service_workers="block",
                        permissions=[],
                        viewport=VIEWPORT,
                    )
                    context.add_init_script(INIT_SCRIPT)
                    guard = {"blocked_navigation": False}

                    def filter_request(route):
                        if request_allowed(route.request.url, hosts):
                            return route.continue_()
                        if route.request.is_navigation_request():
                            # `/act`: a step that leaves the allowlist aborts the run.
                            guard["blocked_navigation"] = True
                        return route.abort("blockedbyclient")

                    context.route("**/*", filter_request)
                    page = context.new_page()
                    context.on("page", lambda other: other.close() if other != page else None)
                    page.on("dialog", lambda dialog: dialog.dismiss())
                    page.goto(call["url"], wait_until="load", timeout=budget.ms())
                    try:
                        page.wait_for_load_state("networkidle", timeout=budget.ms(SETTLE_MS))
                    except PlaywrightTimeout:
                        pass
                    final_url = page.url
                    if not request_allowed(final_url, hosts):
                        raise ServiceError("host_not_allowed")
                    stage["started"] = True
                    return action(
                        page,
                        final_url,
                        budget,
                        {
                            "guard": guard,
                            "hosts": hosts,
                            "Error": PlaywrightError,
                            "Timeout": PlaywrightTimeout,
                        },
                    )
                finally:
                    try:
                        browser.close()
                    except PlaywrightError:
                        # A result already in hand is not lost to a failed close.
                        pass
        except (PlaywrightError, ServiceError) as exc:
            if acting and not stage["started"]:
                raise ServiceError("start_failed") from None
            if isinstance(exc, ServiceError):
                raise
            if isinstance(exc, PlaywrightTimeout):
                raise ServiceError("timeout") from None
            raise ServiceError("navigation_failed") from None

    def render(self, call):
        def action(page, final_url, budget, env):
            budget.ms()
            html = page.content()
            if len(html.encode("utf-8", "replace")) > MAX_HTML_BYTES:
                raise ServiceError("too_large")
            return {"final_url": final_url, "html": html}

        return self.run(call, action)

    def screenshot(self, call):
        def action(page, final_url, budget, env):
            png = page.screenshot(type="png", full_page=False, timeout=budget.ms())
            if len(png) > MAX_PNG_BYTES:
                raise ServiceError("too_large")
            return {"final_url": final_url, "png_base64": base64.b64encode(png).decode("ascii")}

        return self.run(call, action)

    @staticmethod
    def _step(page, step, budget, env):
        """One step; a refusal or failure raises `ServiceError(code)`."""
        action = step["action"]
        if action == "goto":
            page.goto(step["url"], wait_until="load", timeout=budget.ms())
            return
        locator = page.locator(step["selector"])
        if action == "wait_for":
            locator.first.wait_for(state="visible", timeout=budget.ms(STEP_MS))
            return
        count = locator.count()
        if count == 0:
            raise ServiceError("selector_not_found")
        if count > 1:
            raise ServiceError("selector_ambiguous")
        info = locator.evaluate(DESCRIBE_SCRIPT)
        refusal = element_refusal(action, info)
        if refusal is not None:
            raise ServiceError(refusal)
        timeout = budget.ms(STEP_MS)
        if action == "click":
            locator.click(timeout=timeout)
        elif action == "fill":
            locator.fill(step["value"], timeout=timeout)
        elif action == "select":
            locator.select_option(step["value"], timeout=timeout)
        elif action == "check":
            locator.check(timeout=timeout)
        elif action == "submit":
            if info.get("tag") == "form":
                locator.evaluate("(form) => form.requestSubmit()")
            else:
                locator.click(timeout=timeout)
            try:
                page.wait_for_load_state("load", timeout=budget.ms(STEP_MS))
            except env["Timeout"]:
                pass

    def act(self, call):
        """The start page, then each step in order; the first refused or
        failed step stops the run. Returns the closed outcome, how many
        steps ran and (when the page is still on the allowlist) a
        screenshot -- never page text."""

        def action(page, final_url, budget, env):
            done, outcome = 0, "done"
            for step in call["steps"]:
                try:
                    self._step(page, step, budget, env)
                except ServiceError as exc:
                    outcome = exc.code if exc.code in ACT_OUTCOMES else "step_failed"
                except env["Timeout"]:
                    outcome = "step_timeout"
                except env["Error"]:
                    outcome = "step_failed"
                left = not request_allowed(page.url, env["hosts"])
                if env["guard"]["blocked_navigation"] or (outcome == "done" and left):
                    outcome = "host_not_allowed"
                if outcome != "done":
                    break
                done += 1
            result = {"outcome": outcome, "steps_done": done, "final_url": ""}
            if outcome == "host_not_allowed" or not request_allowed(page.url, env["hosts"]):
                return result
            result["final_url"] = page.url
            try:
                try:
                    page.wait_for_load_state("networkidle", timeout=budget.ms(SETTLE_MS))
                except env["Timeout"]:
                    pass
                png = page.screenshot(type="png", full_page=False, timeout=budget.ms())
            except (ServiceError, env["Error"]):
                return result
            if len(png) <= MAX_PNG_BYTES:
                result["png_base64"] = base64.b64encode(png).decode("ascii")
            return result

        return self.run(call, action)


class BrowserHandler(BaseHTTPRequestHandler):
    server_version = "friday-browser"
    sys_version = ""

    def log_message(self, format, *args):  # noqa: A002 -- stdlib signature
        return

    def _send(self, status, body):
        payload = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def _authorized(self) -> bool:
        header = self.headers.get("Authorization", "")
        return hmac.compare_digest(header.encode(), f"Bearer {self.server.token}".encode())

    def do_GET(self):  # noqa: N802 -- stdlib naming
        if not self._authorized():
            return self._send(401, {"error": "unauthorized"})
        if self.path == "/healthz":
            return self._send(200, {"ok": True})
        return self._send(404, {"error": "bad_request"})

    def do_POST(self):  # noqa: N802 -- stdlib naming
        if not self._authorized():
            return self._send(401, {"error": "unauthorized"})
        action = {"/render": "render", "/screenshot": "screenshot", "/act": "act"}.get(self.path)
        if action is None:
            return self._send(404, {"error": "bad_request"})
        length = self.headers.get("Content-Length", "")
        if not length.isdigit() or int(length) > MAX_BODY:
            return self._send(400, {"error": "bad_request"})
        try:
            body = json.loads(self.rfile.read(int(length)) or b"null")
            call = (validate_act_request if action == "act" else validate_request)(body)
        except ValueError:
            return self._send(400, {"error": "bad_request"})
        except ServiceError as exc:
            return self._send(exc.status, {"error": exc.code})
        if not self.server.slot.acquire(timeout=5):
            return self._send(503, {"error": "busy"})
        try:
            result = self.server.runner(self.server.engine, action, call)
        except ServiceError as exc:
            return self._send(422, {"error": exc.code})
        except Exception as exc:  # noqa: BLE001 -- a closed code, never the text
            logger.warning("browser call failed: %s", type(exc).__name__)
            return self._send(422, {"error": "navigation_failed"})
        finally:
            self.server.slot.release()
        return self._send(200, result)


class BrowserService(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, *, token, engine, runner=run_capped):
        if not isinstance(token, str) or len(token) < TOKEN_MIN_CHARS:
            raise ValueError("BROWSER_SERVICE_TOKEN must be at least 32 characters.")
        self.token = token
        self.engine = engine
        self.runner = runner
        self.slot = threading.Semaphore(1)
        super().__init__(address, BrowserHandler)


def take_token(environ=None) -> str:
    """Read the service token and remove it from the environment, so no
    process this service starts (the call's process, the Playwright driver,
    Chromium) ever inherits it."""
    environ = os.environ if environ is None else environ
    return environ.pop("BROWSER_SERVICE_TOKEN", "")


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    token = take_token()
    proxy = os.environ.get("BROWSER_PROXY_SERVER", "http://egress-proxy:3128")
    if not re.match(r"\Ahttp://[a-z0-9.-]+:\d{1,5}\Z", proxy):
        raise SystemExit("BROWSER_PROXY_SERVER must be http://<host>:<port>.")
    server = BrowserService(
        ("0.0.0.0", int(os.environ.get("BROWSER_PORT", "8080"))),  # noqa: S104 -- internal network only
        token=token,
        engine=PlaywrightEngine(proxy),
    )
    logger.info("browser service listening")
    server.serve_forever()


if __name__ == "__main__":
    main()
