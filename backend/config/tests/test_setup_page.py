"""`GET /api/v1/setup` (Phase 23 D10): role x endpoint, one reason per item, the
first unfinished item, and nothing but codes in the answer. The checks are the
existing ones; only their outside contacts are replaced."""

import ast
import json
import secrets
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
import yaml
from django.conf import settings as django_settings
from django.core.cache import caches
from rest_framework.test import APIClient

from accounts.authentication import TOKEN_PREFIX, hash_token
from accounts.models import NodeKillSwitch, PersonalAccessToken, User
from accounts.services import register_user
from ai_core import brain
from ai_core.models import AIBudget, ModelProvider, ModelUsage
from audit.models import AuditLog
from audit.services import record_audit
from config import setup_page
from nodes import presence
from nodes.models import Node
from nodes.tests.presence_nodes import labelled_node
from ops import preflight
from workspaces.models import Workspace

pytestmark = pytest.mark.django_db

URL = "/api/v1/setup"
PASSWORD = "Str0ngDevPass!42"
SPEECH_URL = "http://host.docker.internal:8000/v1"
SEEN = datetime(2026, 12, 24, 7, 30, tzinfo=UTC)


class Mac:
    """What the outside would answer; a test changes one thing."""

    def __init__(self):
        self.redis = True
        self.workers = [{"w1": {"ok": "pong"}}]
        self.gateway = (200, json.dumps({"status": "ok", "redis": True}))
        self.speech = ["model-stt", "model-tts"]
        self.online = set()
        self.asked = []


@pytest.fixture(autouse=True)
def mac(settings, monkeypatch):
    mac = Mac()
    setup_page.probes.clear()
    settings.FRIDAY_START_VOICE = "true"
    settings.FRIDAY_START_MAC_APP = "true"
    settings.AI_FAKE_PROVIDER = False
    settings.CELERY_TASK_ALWAYS_EAGER = False
    settings.REDIS_URL = "redis://redis:6379/0"
    settings.PREFLIGHT_NODE_GATEWAY_URL = "http://node-gateway:8002/healthz"

    def redis_ping(url, *, timeout):
        mac.asked.append(("redis", timeout))
        return mac.redis

    def celery_ping(*, timeout):
        mac.asked.append(("celery", timeout))
        return mac.workers

    def http_get(url, *, timeout):
        mac.asked.append(("gateway", timeout))
        if isinstance(mac.gateway, Exception):
            raise mac.gateway
        return mac.gateway

    def speech(request):
        mac.asked.append(("speech", request.extensions["timeout"]["read"]))
        assert request.method == "GET" and request.url.path == "/v1/models"
        assert request.url.host == "host.docker.internal"
        if isinstance(mac.speech, Exception):
            raise mac.speech
        if isinstance(mac.speech, httpx.Response):
            return mac.speech
        # speaches started with a key: 403 with another one, and without one.
        if request.headers.get("authorization") != "Bearer placeholder-voice":
            return httpx.Response(403, json={"detail": "API key required."})
        return httpx.Response(200, json={"data": [{"id": name} for name in mac.speech]})

    monkeypatch.setattr(preflight, "redis_ping", redis_ping)
    monkeypatch.setattr(preflight, "celery_ping", celery_ping)
    monkeypatch.setattr(preflight, "http_get", http_get)
    monkeypatch.setattr(brain, "probe_transport", httpx.MockTransport(speech))
    monkeypatch.setattr(presence.bus, "is_present", lambda node_id: node_id in mac.online)
    ModelProvider.objects.all().delete()
    AIBudget.objects.update_or_create(
        name="total_monthly",
        defaults={"purposes": ["*"], "monthly_limit_usd": Decimal("10"), "is_active": True},
    )
    return mac


@pytest.fixture
def owner():
    user = register_user(email="owner@test.dev", password=PASSWORD, name="Owner")
    user.is_owner = True
    user.save()
    return user


@pytest.fixture
def client(web_client, owner):
    return web_client(owner)


@pytest.fixture
def with_brain(monkeypatch):
    monkeypatch.setenv(brain.KEY_ENV, "placeholder-key")
    for row in brain.ROWS:
        ModelProvider.objects.create(name=row.name, personal_data_allowed=True, **row.fields())
    record_audit(action="ai_core.brain_checked", metadata={"gaps": dict.fromkeys(brain.NAMES, "")})


@pytest.fixture
def with_voice(monkeypatch):
    monkeypatch.setenv("VOICE_API_KEY", "placeholder-voice")
    for name, capability in (("voice-stt-local", "stt"), ("voice-tts-local", "tts")):
        ModelProvider.objects.create(
            name=name,
            provider_type=ModelProvider.ProviderType.OPENAI_COMPATIBLE,
            capability=capability,
            model_id=f"model-{capability}",
            base_url=SPEECH_URL,
            api_key_env_var="VOICE_API_KEY",
            locality=ModelProvider.Locality.LOCAL,
            personal_data_allowed=True,
        )


@pytest.fixture
def with_mac(owner, mac):
    node = labelled_node(owner, "MacBook")
    mac.online.add(node.pk)
    return node


def answer(client, **query):
    response = client.get(URL, query)
    assert response.status_code == 200
    return response.json()


def item(client, name):
    return next(row for row in answer(client)["items"] if row["id"] == name)


def reason(client, name):
    row = item(client, name)
    assert row["state"] == setup_page.REASONS[row["reason"]]
    return row["reason"]


# --- who may ask


def _token(owner, kind):
    raw = TOKEN_PREFIX + secrets.token_urlsafe(32)
    PersonalAccessToken.objects.create(
        workspace=Workspace.objects.get(owner=owner),
        user=owner,
        name=kind,
        kind=kind,
        token_hash=hash_token(raw),
    )
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f"Bearer {raw}")
    return client


@pytest.mark.parametrize(
    ("principal", "expected"),
    [
        ("owner-web", 200),
        ("owner-pat-cli", 403),
        ("owner-pat-openai", 403),
        ("non-owner", 403),
        ("agent", 403),
        ("anonymous", 401),
    ],
)
def test_role_matrix(web_client, owner, mac, principal, expected):
    asker = {
        "owner-web": lambda: web_client(owner),
        "owner-pat-cli": lambda: _token(owner, PersonalAccessToken.Kind.CLI),
        "owner-pat-openai": lambda: _token(owner, PersonalAccessToken.Kind.OPENAI),
        "non-owner": lambda: web_client(register_user(email="other@test.dev", password=PASSWORD)),
        "agent": lambda: web_client(
            User.objects.create_user(email="agent@test.dev", is_agent=True)
        ),
        "anonymous": APIClient,
    }[principal]()
    response = asker.get(URL)
    assert response.status_code == expected
    if expected != 200:
        assert "items" not in response.json()
        assert mac.asked == []


@pytest.mark.parametrize("method", ["post", "put", "patch", "delete"])
def test_read_only(client, method):
    assert getattr(client, method)(URL).status_code == 405


# --- the whole answer


def test_a_new_installation(client):
    response = client.get(URL)
    assert response["Cache-Control"] == "private, no-store"
    assert response.json() == {
        "items": [
            {"id": name, "state": state, "reason": why, "last_seen_at": None}
            for name, state, why in (
                ("brain", "missing", "brain.missing"),
                ("start", "ready", "start.ready"),
                ("voice", "missing", "voice.missing"),
                ("mac", "missing", "mac.not_paired"),
                ("google", "later", "google.later"),
                ("briefing", "later", "briefing.later"),
            )
        ],
        "next": "brain",
    }


def test_everything_done_leaves_no_next_step(client, with_brain, with_voice, with_mac):
    body = answer(client)
    assert [row["state"] for row in body["items"]] == ["ready"] * 4 + ["later"] * 2
    assert body["next"] is None  # what comes in a later phase is not the owner's to do


def test_the_first_unfinished_item_is_next(client, with_brain, mac):
    assert answer(client)["next"] == "voice"
    setup_page.probes.clear()
    mac.workers = []
    assert answer(client)["next"] == "start"  # a problem before a missing one


@pytest.mark.parametrize(
    ("states", "expected"),
    [
        ({"brain": "missing", "start": "trouble", "voice": "trouble"}, "start"),
        ({"brain": "missing", "voice": "trouble", "mac": "trouble"}, "brain"),
        ({"voice": "missing", "mac": "trouble"}, "mac"),
        ({"voice": "missing", "mac": "missing"}, "voice"),
        ({"voice": "off", "mac": "missing"}, "mac"),
        ({"voice": "off", "mac": "off"}, None),
    ],
)
def test_what_friday_needs_comes_before_what_it_can_do_without(states, expected):
    names = ("brain", "start", "voice", "mac")
    items = [{"id": name, "state": states.get(name, "ready")} for name in names]
    items += [{"id": name, "state": "later"} for name in ("google", "briefing")]
    assert setup_page.next_item(items) == expected


def test_a_missing_brain_comes_before_a_broken_voice(client, with_voice, mac):
    mac.speech = httpx.ConnectError("refused")
    assert answer(client)["next"] == "brain"


def test_only_codes_leave_the_server(client, with_brain, with_voice, with_mac, mac):
    mac.gateway = httpx.ConnectError("refused by http://node-gateway:8002 /Users/someone")
    mac.online.clear()
    Node.objects.update(last_heartbeat_at=SEEN)
    response = client.get(URL)
    for row in response.json()["items"]:
        assert row.keys() == {"id", "state", "reason", "last_seen_at"}
        assert row["reason"] in setup_page.REASONS
    text = response.content.decode()
    for hidden in ("placeholder", "/Users", "http", "MacBook", "gateway:", "KEY", "model-"):
        assert hidden not in text


def test_no_model_is_called_and_nothing_is_written(
    client, with_brain, with_voice, with_mac, django_assert_max_num_queries
):
    before = AuditLog.objects.count()
    with django_assert_max_num_queries(40):
        answer(client)
    assert ModelUsage.objects.count() == 0
    assert AuditLog.objects.count() == before


# --- the brain


@pytest.mark.parametrize(
    ("state", "expected"),
    [
        (brain.NOT_CONNECTED, "brain.missing"),
        (brain.LOCAL_ONLY, "brain.local_only"),
        (brain.OTHER, "brain.other"),
        (brain.RESTRICTED, "brain.restricted"),
    ],
)
def test_the_brain_states(client, monkeypatch, state, expected):
    monkeypatch.setattr(brain, "state", lambda: state)
    assert reason(client, "brain") == expected


def test_a_connected_brain(client, with_brain):
    assert reason(client, "brain") == "brain.ready"


def test_a_spent_month(client, with_brain):
    ModelUsage.objects.create(purpose="chat", estimated_cost=Decimal("10"))
    assert reason(client, "brain") == "brain.limit_spent"


@pytest.mark.parametrize("broken", ["row", "limit"])
def test_a_brain_with_a_gap(client, with_brain, broken):
    if broken == "row":
        ModelProvider.objects.filter(name="brain-embedding").update(is_active=False)
    else:
        AIBudget.objects.update(is_active=False)
    assert reason(client, "brain") == "brain.partly"


# --- start


def test_a_stopped_redis_ends_the_questions(client, mac):
    mac.redis = False
    assert reason(client, "start") == "start.background_down"
    assert [name for name, _ in mac.asked] == ["redis"]


def test_a_stopped_worker(client, mac):
    mac.workers = []
    assert reason(client, "start") == "start.background_down"


@pytest.mark.parametrize("gateway", [httpx.ConnectError("no"), (503, ""), (200, "{}")])
def test_a_stopped_node_gateway(client, mac, gateway):
    mac.gateway = gateway
    assert reason(client, "start") == "start.gateway_down"


def test_what_is_not_configured_here_is_no_fault(client, settings):
    settings.PREFLIGHT_NODE_GATEWAY_URL = ""
    settings.CELERY_TASK_ALWAYS_EAGER = True
    assert reason(client, "start") == "start.ready"


# --- voice


def test_a_speech_server_that_lists_the_models(client, with_voice):
    assert reason(client, "voice") == "voice.ready"


@pytest.mark.parametrize(
    ("speech", "expected"),
    [
        (httpx.ConnectError("refused"), "voice.server_silent"),
        (httpx.ConnectTimeout("t"), "voice.server_silent"),
        (httpx.ReadTimeout("t"), "voice.server_silent"),
        (httpx.ReadError("reset"), "voice.server_silent"),
        (httpx.RemoteProtocolError("disconnected"), "voice.server_silent"),
        (httpx.Response(500), "voice.server_silent"),
        (httpx.Response(503), "voice.server_silent"),
        (httpx.Response(401), "voice.key_refused"),
        (httpx.Response(403), "voice.key_refused"),
        (httpx.Response(404), "voice.unconfirmed"),
        (httpx.Response(302, headers={"location": "https://x.example/"}), "voice.unconfirmed"),
        (httpx.Response(200, text="hello"), "voice.unconfirmed"),
        (httpx.Response(200, json={"error": "x"}), "voice.unconfirmed"),
    ],
)
def test_only_a_model_list_makes_the_voice_ready(client, with_voice, mac, speech, expected):
    mac.speech = speech
    assert reason(client, "voice") == expected
    assert [name for name, _ in mac.asked].count("speech") == 1


def test_another_key_than_the_servers_is_refused(client, with_voice, monkeypatch, caplog):
    monkeypatch.setenv("VOICE_API_KEY", "placeholder-other")
    with caplog.at_level("DEBUG"):
        assert reason(client, "voice") == "voice.key_refused"
    assert "placeholder" not in caplog.text


@pytest.mark.parametrize("switched_off", ["false", " FALSE ", "0", "no", "off"])
def test_a_voice_that_was_switched_off_is_no_fault(
    client, with_brain, with_voice, mac, settings, switched_off
):
    settings.FRIDAY_START_VOICE = switched_off
    mac.speech = httpx.ConnectError("refused")
    body = answer(client)
    row = next(row for row in body["items"] if row["id"] == "voice")
    assert (row["state"], row["reason"]) == ("off", "voice.off")
    assert body["next"] == "mac"


@pytest.mark.parametrize("value", ["true", "", "1", "evet"])
def test_any_other_value_leaves_the_voice_on(client, with_voice, mac, settings, value):
    settings.FRIDAY_START_VOICE = value
    mac.speech = httpx.ConnectError("refused")
    assert reason(client, "voice") == "voice.server_silent"


def test_a_switched_off_voice_that_runs_is_ready(client, with_voice, settings):
    settings.FRIDAY_START_VOICE = "false"
    assert reason(client, "voice") == "voice.ready"


def test_a_speech_server_without_the_model(client, with_voice, mac):
    mac.speech = ["model-stt"]
    assert reason(client, "voice") == "voice.model_missing"


def test_half_a_voice_is_missing(client, with_voice):
    ModelProvider.objects.filter(name="voice-tts-local").update(is_active=False)
    assert reason(client, "voice") == "voice.missing"


def test_the_test_voice_is_not_a_voice(client, settings, mac):
    settings.AI_FAKE_PROVIDER = True
    for capability in ("stt", "tts"):
        ModelProvider.objects.create(
            name=f"fake-{capability}",
            provider_type=ModelProvider.ProviderType.FAKE,
            capability=capability,
            model_id="fake",
            personal_data_allowed=True,
        )
    assert reason(client, "voice") == "voice.missing"


def test_a_cloud_voice_is_never_asked(client, with_voice, mac):
    ModelProvider.objects.update(
        base_url="https://speech.example.com/v1", locality=ModelProvider.Locality.CLOUD
    )
    AIBudget.objects.update(is_active=False)
    assert reason(client, "voice") == "voice.cloud"
    assert "speech" not in [name for name, _ in mac.asked]


# --- the Mac app


def test_a_connected_mac(client, with_mac):
    assert reason(client, "mac") == "mac.ready"


def test_a_mac_that_is_away_says_when_it_was_seen(client, with_mac, mac):
    mac.online.clear()
    assert item(client, "mac")["last_seen_at"] is None  # never yet
    Node.objects.update(last_heartbeat_at=SEEN)
    row = item(client, "mac")
    assert (row["state"], row["reason"]) == ("trouble", "mac.away")
    assert datetime.fromisoformat(row["last_seen_at"]) == SEEN


def test_a_mac_app_that_was_switched_off_is_no_fault(
    client, with_brain, with_voice, with_mac, mac, settings
):
    settings.FRIDAY_START_MAC_APP = "false"
    assert reason(client, "mac") == "mac.ready"  # opened by hand
    mac.online.clear()
    Node.objects.update(last_heartbeat_at=SEEN)
    body = answer(client)
    row = next(row for row in body["items"] if row["id"] == "mac")
    assert (row["state"], row["reason"], row["last_seen_at"]) == ("off", "mac.off", None)
    assert body["next"] is None
    Node.objects.all().delete()
    assert reason(client, "mac") == "mac.off"


def test_the_kill_switch(client, owner, with_mac):
    NodeKillSwitch.objects.create(user=owner, engaged_at=SEEN)
    assert reason(client, "mac") == "mac.stopped"


def test_the_kill_switch_shows_even_when_the_app_is_switched_off(
    client, owner, with_brain, with_voice, with_mac, settings
):
    NodeKillSwitch.objects.create(user=owner, engaged_at=SEEN)
    body = answer(client)
    row = next(row for row in body["items"] if row["id"] == "mac")
    assert (row["state"], row["reason"], body["next"]) == ("trouble", "mac.stopped", "mac")
    settings.FRIDAY_START_MAC_APP = "false"
    body = answer(client)
    row = next(row for row in body["items"] if row["id"] == "mac")
    assert (row["state"], row["reason"], body["next"]) == ("off", "mac.stopped", None)


def test_neither_another_platform_nor_another_owner_counts(client, owner, mac):
    other = register_user(email="other@test.dev", password=PASSWORD)
    for node in (labelled_node(owner, "Kutu", platform="linux"), labelled_node(other, "Mac")):
        mac.online.add(node.pk)
    assert reason(client, "mac") == "mac.not_paired"


# --- cheap


def test_every_question_is_bounded(client, with_voice, mac):
    answer(client)
    assert [name for name, _ in mac.asked] == ["redis", "celery", "gateway", "speech", "speech"]
    assert {seconds for _, seconds in mac.asked} == {setup_page.PROBE_SECONDS}


@pytest.fixture
def clock(monkeypatch):
    class Clock:
        now = 1000.0

        def monotonic(self):
            return self.now

    clock = Clock()
    monkeypatch.setattr(setup_page, "time", clock)
    return clock


def test_the_answers_of_other_processes_are_kept_for_a_moment(client, with_voice, mac, clock):
    answer(client)
    mac.asked.clear()
    mac.workers = []
    clock.now += setup_page.PROBE_KEEP_SECONDS - 0.1
    assert reason(client, "start") == "start.ready"
    assert mac.asked == []
    clock.now += 0.1
    assert reason(client, "start") == "start.background_down"


def test_looking_again_on_purpose_hardly_waits(client, mac, clock):
    answer(client)
    mac.asked.clear()
    mac.workers = []
    clock.now += setup_page.PROBE_FRESH_SECONDS - 0.1
    assert answer(client, fresh="1")["items"][1]["reason"] == "start.ready"
    assert mac.asked == []  # still bounded
    clock.now += 0.1
    assert answer(client)["items"][1]["reason"] == "start.ready"
    assert answer(client, fresh="1")["items"][1]["reason"] == "start.background_down"
    assert answer(client)["items"][1]["reason"] == "start.background_down"


def test_requests_at_the_same_moment_ask_once(monkeypatch):
    asked, together = [], threading.Barrier(5)

    def slow():
        asked.append(1)
        time.sleep(0.05)
        return "start.ready"

    monkeypatch.setattr(setup_page, "start_reason", slow)
    monkeypatch.setattr(setup_page, "voice_reason", lambda: "voice.ready")

    def ask(_):
        together.wait(timeout=5)
        return setup_page.probes.reasons(15)

    with ThreadPoolExecutor(5) as pool:
        found = list(pool.map(ask, range(5)))
    assert found == [{"start": "start.ready", "voice": "voice.ready"}] * 5
    assert len(asked) == 1


def test_a_failed_look_keeps_nothing_and_blocks_nobody(monkeypatch):
    def broken():
        raise RuntimeError

    monkeypatch.setattr(setup_page, "voice_reason", lambda: "voice.ready")
    monkeypatch.setattr(setup_page, "start_reason", broken)
    with pytest.raises(RuntimeError):
        setup_page.probes.reasons(15)
    monkeypatch.setattr(setup_page, "start_reason", lambda: "start.ready")
    assert setup_page.probes.reasons(15)["start"] == "start.ready"


def test_the_page_does_not_touch_the_cache(client, with_voice, monkeypatch, mac):
    """Redis may be what hangs, and the cache's client waits without end."""

    def hangs(*args, **kwargs):
        raise AssertionError("the cache was used")

    for name in ("get", "get_many", "set", "add", "incr"):
        monkeypatch.setattr(type(caches["default"]), name, hangs)
    mac.redis = False
    assert reason(client, "start") == "start.background_down"


# --- the switches of `make friday`


def test_the_switches_reach_the_page_in_the_words_of_the_script():
    deploy = Path(__file__).resolve().parents[3] / "deploy"
    script = ast.parse((deploy / "host/friday_start.py").read_text())
    constants = {
        ast.unparse(node.targets[0]): node.value
        for node in script.body
        if isinstance(node, ast.Assign)
    }
    assert ast.literal_eval(constants["OFF_VALUES"]) == setup_page.OFF_VALUES
    web = yaml.safe_load((deploy / "docker/compose.yml").read_text())["services"]["web"]
    for name in ast.literal_eval(constants["SWITCHES"]):
        assert web["environment"][name] == f"${{{name}:-true}}"
        assert hasattr(django_settings, name)
