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
    instance = service.BrowserService(
        ("127.0.0.1", 0), token=TOKEN, engine=engine, runner=service.run_inline
    )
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


# --- review hardening: no secret in the children's environment; a hard cap ---


def test_the_token_is_taken_out_of_the_environment():
    environ = {"BROWSER_SERVICE_TOKEN": TOKEN, "PATH": "/usr/bin"}
    assert service.take_token(environ) == TOKEN
    assert environ == {"PATH": "/usr/bin"}


def test_children_get_only_the_allowlisted_environment():
    environ = {
        "PATH": "/usr/bin",
        "HOME": "/tmp",
        "LANG": "C.UTF-8",
        "BROWSER_SERVICE_TOKEN": TOKEN,
        "BROWSER_PROXY_TOKEN": "p" * 40,
        "AWS_SECRET_ACCESS_KEY": "x",
        "BROWSER_PROXY_SERVER": "http://egress-proxy:3128",
    }
    assert service.child_env(environ) == {"PATH": "/usr/bin", "HOME": "/tmp", "LANG": "C.UTF-8"}


def test_the_budget_runs_out():
    now = [100.0]
    budget = service.Budget(2_000, clock=lambda: now[0])
    assert budget.ms() == 2_000
    assert budget.ms(500) == 500
    now[0] = 101.5
    assert budget.ms() == 500
    now[0] = 102.0
    with pytest.raises(ServiceError) as exc:
        budget.ms()
    assert exc.value.code == "timeout"


def test_the_sidecar_cap_is_below_the_workers_http_timeout():
    from connectors.bridges import browser as bridge

    assert service.HARD_CAP_GRACE_MS / 1000 < bridge.SIDECAR_HTTP_MARGIN_SECONDS
    assert bridge.DEADLINE_SECONDS * 1000 <= service.MAX_TIMEOUT_MS


def _capped_call(timeout_ms=1_000):
    return dict(validate_request(dict(CALL)), timeout_ms=timeout_ms)


def test_the_hard_cap_kills_a_call_that_ignores_its_budget(monkeypatch):
    from connectors.tests.browser_fakes import SleepyEngine

    monkeypatch.setattr(service, "HARD_CAP_GRACE_MS", 500)
    started = __import__("time").monotonic()
    with pytest.raises(ServiceError) as exc:
        service.run_capped(SleepyEngine(), "render", _capped_call(1_000))
    assert exc.value.code == "timeout"
    assert __import__("time").monotonic() - started < 15


def test_a_capped_call_returns_its_result_in_a_scrubbed_environment(monkeypatch):
    from connectors.tests.browser_fakes import EnvEngine

    monkeypatch.setenv("BROWSER_SERVICE_TOKEN", TOKEN)
    monkeypatch.setenv("SOME_SECRET_KEY", "x")
    result = service.run_capped(EnvEngine(), "render", _capped_call(20_000))
    names = result["html"].split()
    assert "BROWSER_SERVICE_TOKEN" not in names and "SOME_SECRET_KEY" not in names
    assert set(names) <= set(service.CHILD_ENV_NAMES)


@pytest.mark.parametrize(
    "engine_name, code",
    [("FailingEngine", "navigation_failed"), ("RefusingEngine", "too_large")],
)
def test_capped_failures_are_closed_codes(engine_name, code):
    from connectors.tests import browser_fakes

    with pytest.raises(ServiceError) as exc:
        service.run_capped(getattr(browser_fakes, engine_name)(), "render", _capped_call(20_000))
    assert exc.value.code == code


def test_chromium_is_launched_without_the_containers_environment(monkeypatch):
    from connectors.tests.browser_fakes import install_fake_playwright

    fake = install_fake_playwright(monkeypatch)
    monkeypatch.setenv("BROWSER_SERVICE_TOKEN", TOKEN)
    engine = service.PlaywrightEngine("http://egress-proxy:3128")
    result = engine.render(_capped_call(20_000))
    assert result["final_url"] == CALL["url"]
    launch = fake.launches[0]
    assert "BROWSER_SERVICE_TOKEN" not in launch["env"]
    assert set(launch["env"]) <= set(service.CHILD_ENV_NAMES)
    assert 0 < launch["timeout"] <= 20_000
    assert launch["proxy"] == {"server": "http://egress-proxy:3128", "bypass": ""}
