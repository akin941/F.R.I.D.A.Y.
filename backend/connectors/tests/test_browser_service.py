"""Phase 17 D4: the browser sidecar's service (`connectors.docker.
browser_service`) -- request validation, the in-page request filter and
the real HTTP handler served in-process on loopback with a fake engine.
Playwright is never imported (no browser in default CI)."""

import base64
import json
import sys
import threading
from pathlib import Path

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

    def act(self, call):
        self.calls.append(("act", call))
        return {"final_url": call["url"], "outcome": "done", "steps_done": len(call["steps"])}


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


ACT = dict(
    CALL,
    steps=[
        {"action": "fill", "selector": "#message", "value": "merhaba"},
        {"action": "click", "selector": "button[type=submit]"},
    ],
)


def test_act_runs_the_checked_steps(running):
    base, engine, _ = running
    response = _post(base, "/act", ACT)
    assert response.status_code == 200 and response.json()["outcome"] == "done"
    ((name, call),) = engine.calls
    assert name == "act" and call["steps"] == tuple(ACT["steps"])


@pytest.mark.parametrize(
    "steps, status, code",
    [
        ([{"action": "fill", "selector": "#password", "value": "x"}], 400, "credential_field"),
        ([{"action": "click", "selector": "input[type=file]"}], 400, "file_input"),
        ([{"action": "goto", "url": "https://example.net/"}], 400, "host_not_allowed"),
        ([{"action": "click", "selector": "xpath=//a"}], 400, "bad_request"),
        ([], 400, "bad_request"),
    ],
)
def test_act_refuses_before_the_engine(running, steps, status, code):
    base, engine, _ = running
    response = _post(base, "/act", dict(ACT, steps=steps))
    assert (response.status_code, response.json()) == (status, {"error": code})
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


# --- Phase 17 D5: `/act` rules and the engine's run (fake Playwright) ---


@pytest.mark.parametrize(
    "text, hit",
    [
        ("password", True),
        ("userPassword", True),
        ("Şifreniz", True),
        ("Kart numarası", True),
        ("card-number", True),
        ("cc_number", True),
        ("PIN kodu", True),
        ("Tek kullanımlık kod", True),
        ("IBAN", True),
        ("T.C. Kimlik No", True),
        ("api_key", True),
        ("message", False),
        ("Adınız", False),
        ("shipping address", False),
        ("e-posta", False),
        ("topic", False),
    ],
)
def test_the_credential_vocabulary(text, hit):
    assert service.credential_text(text) is hit


@pytest.mark.parametrize(
    "value, hit",
    [
        ("4111 1111 1111 1111", True),
        ("4111-1111-1111-1111", True),
        ("5500005555555559", True),
        ("TR330006100519786457841326", True),
        ("4111 1111 1111 1112", False),  # not Luhn
        ("Sipariş no 1234567890123", False),
        ("merhaba", False),
    ],
)
def test_payment_values(value, hit):
    assert service.payment_value(value) is hit


@pytest.mark.parametrize(
    "action, info, refusal",
    [
        ("fill", {"tag": "input", "type": "password"}, "credential_field"),
        ("fill", {"tag": "input", "autocomplete": "cc-number"}, "credential_field"),
        ("select", {"tag": "select", "autocomplete": "billing cc-exp-month"}, "credential_field"),
        ("fill", {"tag": "input", "autocomplete": "one-time-code"}, "credential_field"),
        ("fill", {"tag": "input", "autocomplete": "new-password"}, "credential_field"),
        ("fill", {"tag": "input", "labels": ["Kart numarası"]}, "credential_field"),
        ("fill", {"tag": "input", "aria_label": "Parola"}, "credential_field"),
        ("fill", {"tag": "input", "placeholder": "CVV"}, "credential_field"),
        ("fill", {"tag": "input", "name": "otp"}, "credential_field"),
        ("click", {"tag": "input", "type": "file"}, "file_input"),
        ("fill", {"tag": "input", "type": "file"}, "file_input"),
        ("fill", {"tag": "input", "name": "message", "labels": ["Mesajınız"]}, None),
        # A click on a password field types nothing: allowed.
        ("click", {"tag": "input", "type": "password"}, None),
        ("fill", "not a dict", "step_failed"),
    ],
)
def test_the_live_element_check(action, info, refusal):
    assert service.element_refusal(action, info) == refusal


def _act_call(steps, timeout_ms=20_000):
    return dict(service.validate_act_request(dict(ACT, steps=steps)), timeout_ms=timeout_ms)


@pytest.fixture
def fake_pw(monkeypatch):
    from connectors.tests.browser_fakes import install_fake_playwright

    fake = install_fake_playwright(monkeypatch)
    fake.elements = {
        "#message": [{"tag": "textarea", "name": "message", "labels": ["Mesajınız"]}],
        "button[type=submit]": [{"tag": "button", "navigates_to": "https://example.org/thanks"}],
        "#box2": [{"tag": "input", "name": "q", "labels": ["Şifre"]}],
        ".row": [{"tag": "div"}, {"tag": "div"}],
        "#upload": [{"tag": "input", "type": "file"}],
        "#away": [{"tag": "a", "navigates_to": "https://example.net/x"}],
        "#stuck": [{"tag": "button", "raises": True}],
        "form#f": [{"tag": "form"}],
    }
    return fake


def _engine_act(steps):
    return service.PlaywrightEngine("http://egress-proxy:3128").act(_act_call(steps))


def test_the_engine_runs_every_step_and_returns_only_a_screenshot(fake_pw):
    result = _engine_act(ACT["steps"])
    assert result["outcome"] == "done" and result["steps_done"] == 2
    assert result["final_url"] == "https://example.org/thanks"
    assert base64.b64decode(result["png_base64"]) == fake_pw.png
    assert set(result) == {"outcome", "steps_done", "final_url", "png_base64"}  # no page text
    assert ("fill", "#message", "merhaba") in fake_pw.actions
    assert ("click", "button[type=submit]") in fake_pw.actions
    assert fake_pw.actions[-1] == ("close",)


def test_submitting_a_form_uses_request_submit(fake_pw):
    result = _engine_act([{"action": "submit", "selector": "form#f"}])
    assert result["outcome"] == "done"
    assert ("submit_form", "form#f") in fake_pw.actions


@pytest.mark.parametrize(
    "steps, outcome, done",
    [
        # A field whose live label is a credential: never typed into.
        (
            [
                {"action": "fill", "selector": "#message", "value": "a"},
                {"action": "fill", "selector": "#box2", "value": "x"},
            ],
            "credential_field",
            1,
        ),
        ([{"action": "click", "selector": ".row"}], "selector_ambiguous", 0),
        ([{"action": "click", "selector": "#nothing"}], "selector_not_found", 0),
        ([{"action": "check", "selector": "#upload"}], "file_input", 0),
        ([{"action": "click", "selector": "#stuck"}], "step_timeout", 0),
        ([{"action": "wait_for", "selector": "#nothing"}], "step_timeout", 0),
    ],
)
def test_a_refused_or_failed_step_stops_the_run(fake_pw, steps, outcome, done):
    result = _engine_act(steps)
    assert (result["outcome"], result["steps_done"]) == (outcome, done)
    assert not any(a[0] == "fill" and a[1] == "#box2" for a in fake_pw.actions)


def test_a_navigation_off_the_allowlist_aborts_the_run(fake_pw):
    result = _engine_act(
        [
            {"action": "click", "selector": "#away"},
            {"action": "fill", "selector": "#message", "value": "never"},
        ]
    )
    assert result == {"outcome": "host_not_allowed", "steps_done": 0, "final_url": ""}
    assert ("fill", "#message", "never") not in fake_pw.actions
    assert ("screenshot",) not in fake_pw.actions


# --- review: the element checked is the one the step really acts on ---

_JSDOM = Path(__file__).resolve().parents[3] / "frontend" / "node_modules" / "jsdom"
_RUNNER = r"""
const { JSDOM } = require(process.argv[1]);
const input = JSON.parse(require("fs").readFileSync(0, "utf8"));
const dom = new JSDOM(input.html);
const { document } = dom.window;
let root = document;
if (input.shadow) {
  const host = document.getElementById("host");
  const shadow = host.attachShadow({ mode: "open" });
  shadow.innerHTML = input.shadow;
  root = shadow;
}
const el = root.querySelector(input.selector);
const describe = dom.window.eval(input.script);
process.stdout.write(JSON.stringify(describe(el)));
"""


def _describe(html, selector, shadow=None):
    """Run the sidecar's own `DESCRIBE_SCRIPT` against a real DOM (jsdom,
    from the frontend's dev dependencies; skipped when absent)."""
    import shutil
    import subprocess

    node = shutil.which("node")
    if node is None or not _JSDOM.is_dir():
        pytest.skip("node + jsdom not available")
    payload = json.dumps(
        {"html": html, "selector": selector, "shadow": shadow, "script": service.DESCRIBE_SCRIPT}
    )
    done = subprocess.run(  # noqa: S603 -- a fixed local script, test only
        [node, "-e", _RUNNER, str(_JSDOM)],
        input=payload,
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    return json.loads(done.stdout)


@pytest.mark.parametrize(
    "html, selector, action, refusal",
    [
        # A label's `for` control is a password field: the label is not checked.
        (
            '<label id="l" for="p">Notlar</label><input id="p" type="password">',
            "#l",
            "fill",
            "credential_field",
        ),
        # An element inside a label acts on the label's control.
        (
            '<label>Numara <span id="s">*</span><input id="c" autocomplete="cc-number"></label>',
            "#s",
            "fill",
            "credential_field",
        ),
        (
            '<label id="k">Ödeme<select id="m" autocomplete="cc-exp-month"></select></label>',
            "#k",
            "select",
            "credential_field",
        ),
        # Clicking a label of a file input opens the file chooser.
        (
            '<label id="f" for="u">Yükle</label><input id="u" type="file">',
            "#f",
            "click",
            "file_input",
        ),
        # A label with no control resolves to nothing: refused, never guessed.
        ('<label id="n">Merhaba</label>', "#n", "fill", "step_failed"),
        # The control itself, inside its label: checked as itself (allowed).
        ('<label>Mesaj <input id="msg" name="message"></label>', "#msg", "fill", None),
        (
            '<label id="ok" for="t">Mesajınız</label><textarea id="t"></textarea>',
            "#ok",
            "fill",
            None,
        ),
    ],
)
def test_the_describe_script_checks_the_real_target(html, selector, action, refusal):
    info = _describe(html, selector)
    assert service.element_refusal(action, info) == refusal


def test_aria_labelledby_resolves_inside_a_shadow_root():
    info = _describe(
        '<div id="host"></div>',
        "#i",
        shadow='<span id="x">Şifre</span><input id="i" aria-labelledby="x">',
    )
    assert "Şifre" in info["labels"]
    assert service.element_refusal("fill", info) == "credential_field"


def test_a_label_info_names_the_control_not_the_label():
    info = _describe('<label id="l" for="p">Ad</label><input id="p" name="pw" type="text">', "#l")
    assert (info["tag"], info["id"], info["via_label"]) == ("input", "p", True)
    assert "Ad" in info["labels"]


@pytest.mark.parametrize(
    "steps",
    [
        [{"action": "fill", "selector": "#a", "value": "mer​haba"}],
        [{"action": "fill", "selector": "#a", "value": "‮gnp.exe"}],
        [{"action": "fill", "selector": "#a", "value": "a­b"}],
        [{"action": "fill", "selector": "#a", "value": "a b"}],
        [{"action": "click", "selector": "#a‍"}],
        [{"action": "goto", "url": "https://example.org/​x"}],
    ],
)
def test_invisible_format_characters_are_refused(steps):
    with pytest.raises(ServiceError) as exc:
        service.check_steps(steps)
    assert exc.value.code == "bad_request"


@pytest.mark.parametrize("text", ["pass​word", "ccnum", "cardno", "cc-exp", "Card No", "pa­rola"])
def test_the_vocabulary_sees_through_format_characters_and_short_forms(text):
    assert service.credential_text(text)


@pytest.mark.parametrize("value", ["4111.1111.1111.1111", "4111_1111_1111_1111"])
def test_card_numbers_with_dots_or_underscores(value):
    assert service.payment_value(value)


def test_a_start_page_failure_is_start_failed_and_a_later_one_is_not(fake_pw):
    def failing_goto(*a, **k):
        raise fake_pw.Error("net::ERR_PROXY_CONNECTION_FAILED")

    from connectors.tests import browser_fakes

    original = browser_fakes._Page.goto
    browser_fakes._Page.goto = failing_goto
    try:
        with pytest.raises(ServiceError) as exc:
            _engine_act(ACT["steps"])
        assert exc.value.code == "start_failed"
        # The read endpoints keep their own code.
        with pytest.raises(ServiceError) as exc:
            service.PlaywrightEngine("http://egress-proxy:3128").render(
                dict(validate_request(dict(CALL)), timeout_ms=20_000)
            )
        assert exc.value.code == "navigation_failed"
    finally:
        browser_fakes._Page.goto = original


def test_a_failed_close_does_not_lose_the_result(fake_pw, monkeypatch):
    from connectors.tests import browser_fakes

    def broken_close(self):
        raise fake_pw.Error("Target closed")

    monkeypatch.setattr(browser_fakes._Browser, "close", broken_close)
    assert _engine_act(ACT["steps"])["outcome"] == "done"
