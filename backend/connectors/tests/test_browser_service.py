"""Phase 17 D4: the browser sidecar's service (`connectors.docker.
browser_service`) -- request validation, the in-page request filter and
the real HTTP handler served in-process on loopback with a fake engine.
Playwright is never imported (no browser in default CI)."""

import json
import sys
import threading

import httpx
import pytest

from connectors.docker import browser_service as service
from connectors.docker.browser_service import ServiceError, request_allowed, validate_request

TOKEN = "b" * 40
CALL = {
    "url": "https://example.org/a",
    "call_id": "c" * 32,
    "call_secret": "s" * 40,
    "hosts": [{"host": "example.org", "include_subdomains": False}],
    "timeout_ms": 20_000,
}


def test_a_valid_call_is_normalised():
    call = validate_request(dict(CALL, timeout_ms=999_999))
    assert call["host"] == "example.org"
    assert call["hosts"] == (("example.org", False),)
    assert call["timeout_ms"] == service.MAX_TIMEOUT_MS


@pytest.mark.parametrize(
    "change, code",
    [
        ({"url": "file:///etc/passwd"}, "not_allowed"),
        ({"url": "https://10.0.0.1/"}, "not_allowed"),
        ({"url": "https://u:p@example.org/"}, "not_allowed"),
        ({"url": "https://example.org:8443/"}, "not_allowed"),
        ({"url": "https://example.net/"}, "host_not_allowed"),
        ({"url": "https://www.example.org/"}, "host_not_allowed"),
        ({"call_id": "short"}, "bad_request"),
        ({"call_secret": "short"}, "bad_request"),
        ({"hosts": []}, "bad_request"),
        ({"hosts": [{"host": "10.0.0.1", "include_subdomains": False}]}, "bad_request"),
        ({"hosts": [{"host": "example.org"}]}, "bad_request"),
        ({"timeout_ms": "30"}, "bad_request"),
    ],
)
def test_invalid_calls_are_refused(change, code):
    with pytest.raises(ServiceError) as exc:
        validate_request(dict(CALL, **change))
    assert exc.value.code == code


@pytest.mark.parametrize(
    "url, ok",
    [
        ("https://example.org/x.js", True),
        ("http://example.org/", True),
        ("https://cdn.example.net/x.js", False),
        ("wss://example.org/socket", False),
        ("file:///etc/passwd", False),
        ("data:text/html,hi", False),
        ("chrome://settings", False),
    ],
)
def test_the_in_page_request_filter(url, ok):
    assert request_allowed(url, (("example.org", False),)) is ok


def test_the_chromium_flags_keep_everything_on_the_proxy():
    assert "--proxy-bypass-list=<-loopback>" in service.CHROMIUM_ARGS
    assert any(
        "webrtc-ip-handling-policy=disable_non_proxied_udp" in a for a in service.CHROMIUM_ARGS
    )
    assert "RTCPeerConnection" in service.INIT_SCRIPT


class FakeEngine:
    def __init__(self):
        self.calls = []
        self.error = None

    def render(self, call):
        self.calls.append(("render", call))
        if self.error:
            raise self.error
        return {"final_url": call["url"], "html": "<p>hi</p>"}

    def screenshot(self, call):
        self.calls.append(("screenshot", call))
        return {"final_url": call["url"], "png_base64": "iVBORw0KGgo="}


@pytest.fixture
def running():
    engine = FakeEngine()
    instance = service.BrowserService(("127.0.0.1", 0), token=TOKEN, engine=engine)
    threading.Thread(target=instance.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{instance.server_address[1]}"
    yield base, engine, instance
    instance.shutdown()
    instance.server_close()


def _post(base, path, body, token=TOKEN):
    with httpx.Client(trust_env=False, timeout=5) as client:
        return client.post(
            base + path, content=json.dumps(body), headers={"Authorization": f"Bearer {token}"}
        )


def test_every_endpoint_needs_the_token(running):
    base, engine, _ = running
    assert _post(base, "/render", CALL, token="x" * 40).status_code == 401
    with httpx.Client(trust_env=False, timeout=5) as client:
        assert client.get(base + "/healthz").status_code == 401
        ok = client.get(base + "/healthz", headers={"Authorization": f"Bearer {TOKEN}"})
    assert ok.json() == {"ok": True}
    assert engine.calls == []


def test_render_and_screenshot_run_the_engine(running):
    base, engine, _ = running
    assert _post(base, "/render", CALL).json() == {"final_url": CALL["url"], "html": "<p>hi</p>"}
    assert _post(base, "/screenshot", CALL).json()["png_base64"] == "iVBORw0KGgo="
    assert [name for name, _ in engine.calls] == ["render", "screenshot"]


def test_act_is_not_served_in_this_branch(running):
    base, engine, _ = running
    assert _post(base, "/act", CALL).status_code == 404
    assert engine.calls == []


def test_a_refused_call_never_reaches_the_engine(running):
    base, engine, _ = running
    response = _post(base, "/render", dict(CALL, url="https://example.net/"))
    assert response.status_code == 400 and response.json() == {"error": "host_not_allowed"}
    assert engine.calls == []


def test_engine_failures_are_closed_codes(running):
    base, engine, _ = running
    engine.error = RuntimeError("Traceback with https://secret.example/path")
    response = _post(base, "/render", CALL)
    assert response.status_code == 422 and response.json() == {"error": "navigation_failed"}
    engine.error = ServiceError("timeout")
    assert _post(base, "/render", CALL).json() == {"error": "timeout"}


def test_one_call_at_a_time(running):
    base, engine, instance = running
    instance.slot.acquire()
    try:
        original = instance.slot.acquire
        instance.slot.acquire = lambda timeout=None: original(timeout=0.01)
        assert _post(base, "/render", CALL).json() == {"error": "busy"}
    finally:
        instance.slot.acquire = original
        instance.slot.release()


def test_the_service_never_imports_playwright_until_a_real_call():
    assert "playwright" not in sys.modules


def test_the_service_refuses_to_start_without_a_token():
    with pytest.raises(ValueError):
        service.BrowserService(("127.0.0.1", 0), token="", engine=FakeEngine())
