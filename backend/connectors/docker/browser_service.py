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

(`/act`, the gated form-filling run, is Phase 17 D5 -- a later branch.)

Every call is isolated: a **fresh Chromium process** and one fresh
incognito context, closed when the call ends (no profile, no cookies, no
cache survive). The context authenticates to the proxy as
`call_id:call_secret` (the worker registered both with the proxy just
before); `--proxy-bypass-list=<-loopback>` removes Chromium's implicit
loopback bypass, so nothing skips the proxy. Downloads are refused,
service workers blocked, no permission is granted and prompts are denied
(notifications, geolocation, camera, microphone, clipboard), WebRTC is
removed from the page and limited to proxied traffic, dialogs are
dismissed, popups closed, and every request whose scheme is not http(s)
or whose host is off the call's allowlist is aborted before it reaches the
proxy (which refuses it anyway). The final URL must still be on the
allowlist. One call at a time (`busy` otherwise; the Mac has 8 GB).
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
import os
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from connectors import http_guard
from connectors.docker.egress_proxy import CALL_ID_RE, host_allowed

logger = logging.getLogger("friday.browser")

TOKEN_MIN_CHARS = 32
MAX_BODY = 32_768
MAX_URL_CHARS = 2000
MAX_HOSTS = 50
MAX_HTML_BYTES = 2_097_152
MAX_PNG_BYTES = 2_097_152
MAX_TIMEOUT_MS = 30_000
SETTLE_MS = 3_000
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
    }
)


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


def request_allowed(url, hosts) -> bool:
    """Whether Chromium may send a request for `url` towards the proxy."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    if parts.scheme not in SCHEME_PORTS:
        return False
    return host_allowed((parts.hostname or "").lower(), hosts)


class PlaywrightEngine:
    """One fresh Chromium per call (imported lazily: tests never load it)."""

    def __init__(self, proxy_server):
        self.proxy_server = proxy_server

    def run(self, call, action):
        from playwright.sync_api import Error as PlaywrightError
        from playwright.sync_api import TimeoutError as PlaywrightTimeout
        from playwright.sync_api import sync_playwright

        hosts = call["hosts"]
        try:
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(
                    headless=True,
                    args=list(CHROMIUM_ARGS),
                    proxy={"server": self.proxy_server, "bypass": ""},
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
                    context.route(
                        "**/*",
                        lambda route: (
                            route.continue_()
                            if request_allowed(route.request.url, hosts)
                            else route.abort("blockedbyclient")
                        ),
                    )
                    page = context.new_page()
                    context.on("page", lambda other: other.close() if other != page else None)
                    page.on("dialog", lambda dialog: dialog.dismiss())
                    page.goto(call["url"], wait_until="load", timeout=call["timeout_ms"])
                    try:
                        page.wait_for_load_state(
                            "networkidle", timeout=min(SETTLE_MS, call["timeout_ms"])
                        )
                    except PlaywrightTimeout:
                        pass
                    final_url = page.url
                    if not request_allowed(final_url, hosts):
                        raise ServiceError("host_not_allowed")
                    return action(page, final_url)
                finally:
                    browser.close()
        except PlaywrightTimeout:
            raise ServiceError("timeout") from None
        except PlaywrightError:
            raise ServiceError("navigation_failed") from None

    def render(self, call):
        def action(page, final_url):
            html = page.content()
            if len(html.encode("utf-8", "replace")) > MAX_HTML_BYTES:
                raise ServiceError("too_large")
            return {"final_url": final_url, "html": html}

        return self.run(call, action)

    def screenshot(self, call):
        def action(page, final_url):
            png = page.screenshot(type="png", full_page=False, timeout=call["timeout_ms"])
            if len(png) > MAX_PNG_BYTES:
                raise ServiceError("too_large")
            return {"final_url": final_url, "png_base64": base64.b64encode(png).decode("ascii")}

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
        action = {"/render": "render", "/screenshot": "screenshot"}.get(self.path)
        if action is None:
            return self._send(404, {"error": "bad_request"})
        length = self.headers.get("Content-Length", "")
        if not length.isdigit() or int(length) > MAX_BODY:
            return self._send(400, {"error": "bad_request"})
        try:
            call = validate_request(json.loads(self.rfile.read(int(length)) or b"null"))
        except ValueError:
            return self._send(400, {"error": "bad_request"})
        except ServiceError as exc:
            return self._send(exc.status, {"error": exc.code})
        if not self.server.slot.acquire(timeout=5):
            return self._send(503, {"error": "busy"})
        try:
            result = getattr(self.server.engine, action)(call)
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

    def __init__(self, address, *, token, engine):
        if not isinstance(token, str) or len(token) < TOKEN_MIN_CHARS:
            raise ValueError("BROWSER_SERVICE_TOKEN must be at least 32 characters.")
        self.token = token
        self.engine = engine
        self.slot = threading.Semaphore(1)
        super().__init__(address, BrowserHandler)


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    proxy = os.environ.get("BROWSER_PROXY_SERVER", "http://egress-proxy:3128")
    if not re.match(r"\Ahttp://[a-z0-9.-]+:\d{1,5}\Z", proxy):
        raise SystemExit("BROWSER_PROXY_SERVER must be http://<host>:<port>.")
    server = BrowserService(
        ("0.0.0.0", int(os.environ.get("BROWSER_PORT", "8080"))),  # noqa: S104 -- internal network only
        token=os.environ.get("BROWSER_SERVICE_TOKEN", ""),
        engine=PlaywrightEngine(proxy),
    )
    logger.info("browser service listening")
    server.serve_forever()


if __name__ == "__main__":
    main()
