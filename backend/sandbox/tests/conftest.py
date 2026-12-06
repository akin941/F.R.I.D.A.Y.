"""Phase 17 D8 test fixtures. No test reaches a real runner: every
`sandbox.runner` call goes to `FakeRunner` (an `httpx.MockTransport`),
except the escape suite behind the `sandbox_live` marker."""

import json

import httpx
import pytest

from accounts.services import register_user
from core.channels import CHANNEL_WEB
from sandbox import runner
from workspaces.models import Workspace

PASSWORD = "Str0ngDevPass!42"
RUNNER_TOKEN = "r" * 40


class FakeRunner:
    """The `code-runner` sidecar's HTTP surface. `answer` is the next
    `/run` reply (a dict, or `(status, body)`), `error` an `httpx`
    exception to raise instead."""

    def __init__(self):
        self.requests = []
        self.answer = {
            "outcome": "done",
            "exit_code": 0,
            "stdout": "42\n",
            "stderr": "",
            "stdout_truncated": False,
            "stderr_truncated": False,
            "duration_ms": 31,
        }
        self.error = None
        self.health_status = 200
        self.selfcheck = None

    def handler(self, request):
        body = json.loads(request.content) if request.content else None
        self.requests.append(
            {
                "method": request.method,
                "url": str(request.url),
                "path": request.url.path,
                "auth": request.headers.get("Authorization", ""),
                "body": body,
            }
        )
        if self.error is not None:
            raise self.error
        if request.url.path == "/healthz":
            return httpx.Response(self.health_status, json={"ok": True})
        if request.url.path == "/selfcheck":
            return httpx.Response(200, json=self.selfcheck or {})
        answer = self.answer
        if isinstance(answer, tuple):
            status, payload = answer
            if isinstance(payload, bytes | str):
                return httpx.Response(status, content=payload)
            return httpx.Response(status, json=payload)
        return httpx.Response(200, json=answer)

    def runs(self):
        return [r for r in self.requests if r["path"] == "/run"]


@pytest.fixture(autouse=True)
def fake_runner(monkeypatch, settings):
    settings.CODE_RUNNER_TOKEN = RUNNER_TOKEN
    settings.CODE_RUNNER_URL = "http://code-runner:8080"
    fake = FakeRunner()
    monkeypatch.setattr(runner, "_transport", httpx.MockTransport(fake.handler))
    return fake


@pytest.fixture
def owner(db):
    user = register_user(email="owner@test.dev", password=PASSWORD, name="Owner")
    user.is_owner = True
    user.save()
    return user


@pytest.fixture
def workspace(owner):
    return Workspace.objects.get(owner=owner)


@pytest.fixture
def firm(owner):
    from workspaces.services import create_firm_workspace

    return create_firm_workspace(actor=owner, name="Acme", channel=CHANNEL_WEB)


@pytest.fixture
def committed(django_capture_on_commit_callbacks):
    """`with committed(): ...` -- run the block's `on_commit` callbacks (a
    run's dispatch after approval) as a real commit would, eager Celery
    included."""

    def _committed():
        return django_capture_on_commit_callbacks(execute=True)

    return _committed
