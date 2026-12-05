"""Stdlib-only fakes for the browser sidecar's tests.

`run_capped` spawns a fresh process per call and pickles the engine into
it, so the engines here live in an importable module that loads neither
Django nor Playwright. `install_fake_playwright` puts a minimal stand-in
for `playwright.sync_api` into `sys.modules` (no browser in default CI):
it records what the engine asked for and routes every navigation through
the engine's own request filter, as Chromium would."""

import os
import sys
import time
import types

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16


class FakePlaywright:
    """The recorded world of one test: launches, contexts, actions, and the
    page's elements (`elements[selector] = [attrs, ...]`)."""

    def __init__(self):
        self.launches = []
        self.contexts = []
        self.actions = []
        self.elements = {}
        self.png = PNG
        self.Error = None
        self.TimeoutError = None


class _Request:
    def __init__(self, url, navigation):
        self.url = url
        self._navigation = navigation

    def is_navigation_request(self):
        return self._navigation


class _Route:
    def __init__(self, request):
        self.request = request
        self.verdict = None

    def continue_(self):
        self.verdict = "continue"

    def abort(self, reason="failed"):
        self.verdict = "abort"


class _Locator:
    def __init__(self, page, selector):
        self.page = page
        self.fake = page.fake
        self.selector = selector

    @property
    def first(self):
        return self

    def _elements(self):
        return self.fake.elements.get(self.selector, [])

    def count(self):
        return len(self._elements())

    def evaluate(self, script):
        (element,) = self._elements()
        if "requestSubmit" in script:
            self.fake.actions.append(("submit_form", self.selector))
            return None
        return {
            "tag": element.get("tag", "input"),
            "type": element.get("type", "text"),
            "autocomplete": element.get("autocomplete", ""),
            "name": element.get("name", ""),
            "id": element.get("id", ""),
            "aria_label": element.get("aria_label", ""),
            "placeholder": element.get("placeholder", ""),
            "labels": list(element.get("labels", [])),
        }

    def _act(self, name, *args):
        (element,) = self._elements()
        if element.get("raises"):
            raise self.fake.TimeoutError("element not actionable")
        self.fake.actions.append((name, self.selector, *args))
        if element.get("navigates_to") and name in ("click", "submit_click"):
            self.page._navigate(element["navigates_to"])

    def click(self, timeout=None):
        self._act("click")

    def fill(self, value, timeout=None):
        self._act("fill", value)

    def select_option(self, value, timeout=None):
        self._act("select", value)

    def check(self, timeout=None):
        self._act("check")

    def wait_for(self, state="visible", timeout=None):
        if not self._elements():
            raise self.fake.TimeoutError("waiting for selector")
        self.fake.actions.append(("wait_for", self.selector))


class _Page:
    def __init__(self, fake, context):
        self.fake = fake
        self.context = context
        self.url = "about:blank"
        self.main_frame = object()

    def _navigate(self, url):
        route = _Route(_Request(url, True))
        self.context.handler(route)
        if route.verdict != "continue":
            raise self.fake.Error("net::ERR_BLOCKED_BY_CLIENT")
        self.url = url

    def goto(self, url, wait_until=None, timeout=None):
        self.fake.actions.append(("goto", url))
        self._navigate(url)

    def wait_for_load_state(self, state=None, timeout=None):
        return None

    def content(self):
        return "<p>hi</p>"

    def screenshot(self, **kwargs):
        self.fake.actions.append(("screenshot",))
        return self.fake.png

    def locator(self, selector):
        return _Locator(self, selector)

    def on(self, event, handler):
        return None


class _Context:
    def __init__(self, fake, kwargs):
        self.fake = fake
        self.kwargs = kwargs
        self.handler = None
        self.init_scripts = []

    def add_init_script(self, script):
        self.init_scripts.append(script)

    def route(self, pattern, handler):
        self.handler = handler

    def new_page(self):
        return _Page(self.fake, self)

    def on(self, event, handler):
        return None


class _Browser:
    def __init__(self, fake):
        self.fake = fake

    def new_context(self, **kwargs):
        context = _Context(self.fake, kwargs)
        self.fake.contexts.append(context)
        return context

    def close(self):
        self.fake.actions.append(("close",))


class _Chromium:
    def __init__(self, fake):
        self.fake = fake

    def launch(self, **kwargs):
        self.fake.launches.append(kwargs)
        return _Browser(self.fake)


class _Manager:
    def __init__(self, fake):
        self.fake = fake

    def __enter__(self):
        return types.SimpleNamespace(chromium=_Chromium(self.fake))

    def __exit__(self, *exc):
        return False


def install_fake_playwright(monkeypatch, fake=None):
    fake = fake or FakePlaywright()
    module = types.ModuleType("playwright.sync_api")

    class Error(Exception):
        pass

    class TimeoutError(Error):  # noqa: A001 -- Playwright's own name
        pass

    module.Error = Error
    module.TimeoutError = TimeoutError
    module.sync_playwright = lambda: _Manager(fake)
    package = types.ModuleType("playwright")
    package.sync_api = module
    monkeypatch.setitem(sys.modules, "playwright", package)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", module)
    fake.Error = Error
    fake.TimeoutError = TimeoutError
    return fake


class SleepyEngine:
    """Ignores every budget: the hard cap must stop it."""

    def render(self, call):
        time.sleep(60)
        return {"final_url": call["url"], "html": "late"}


class EnvEngine:
    """Reports the environment the call's process (and so the Playwright
    driver it would start) sees."""

    def render(self, call):
        return {"final_url": call["url"], "html": " ".join(sorted(os.environ))}


class FailingEngine:
    def render(self, call):
        raise RuntimeError("Traceback with https://secret.example/path")


class RefusingEngine:
    def render(self, call):
        from connectors.docker.browser_service import ServiceError

        raise ServiceError("too_large")
