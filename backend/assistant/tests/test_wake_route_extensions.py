# ruff: noqa: F811 -- pytest fixtures imported from wake_fixtures are redefined as arguments
"""Phase 7b D2/D3 (ADR-027 decision 2): pack-contributed wake routes and
the `handoff` intent, kernel side. Runs in the kernel-only job too: the
pack here is a fake registered by the test.

- registration refuses every rule break (name prefix, kernel name or
  namespace, duplicate, effect, extra effects, phrases, handoff pages and
  labels), so a bad pack refuses to boot;
- a pack route is tried after `home.control` and before `skill.*`, and a
  kernel phrase route always wins;
- isolation: a raising handler is a miss (the router runs); a raising
  `commit()` rolls its writes back and the turn is plain chat with no card;
  a slow handler is logged by name and milliseconds only;
- a pack result may only be `chat` or a valid `handoff` (any other intent,
  any malformed payload is plain chat, no commit);
- the router can never return `handoff`; the empty registry changes
  nothing."""

import logging
import uuid

import pytest
from django.apps import apps as django_apps
from django.core.exceptions import ImproperlyConfigured

from ai_core.models import ModelUsage
from assistant import extensions, wake_routes
from assistant.intent import CODE_ONLY_INTENTS, IntentParseError, parse_intent
from assistant.models import Conversation, Message
from assistant.services import INTENT_EFFECTS, create_conversation, validate_handoff_payload
from assistant.tests.wake_fixtures import (  # noqa: F401 -- fixtures
    chat_setup,
    chat_turn,
    member,
    owner,
    personal,
    reply_text,
)
from assistant.wake_routes import RouteResult, WakeRoute, route_voice_turn, validate_routes

pytestmark = pytest.mark.django_db

PACK = "testpack"
NAME = "testpack.make"
PAGE = "/workshop"
LABEL = "Pakette aç"
REPLY = "Pakette bir taslak hazırladım."
TRIGGER = "zzpack"


def _route(name=NAME, handler=None, **overrides):
    fields = {
        "name": name,
        "effect": "proposal",
        "default_phrases": (),
        "handler": handler or (lambda turn: None),
        "matched_by_code": True,
        "handoff_pages": (PAGE,),
        "handoff_labels": (LABEL,),
    }
    fields.update(overrides)
    return WakeRoute(**fields)


def _handoff(draft_id=None, **payload_overrides):
    payload = {
        "route": NAME,
        "page": PAGE,
        "draft_id": str(draft_id or uuid.uuid4()),
        "label": LABEL,
    }
    payload.update(payload_overrides)
    return payload


@pytest.fixture
def registry(monkeypatch):
    """An isolated registry (the real pack's routes, if any, are hidden)."""
    monkeypatch.setattr(extensions, "_REGISTRY", {})
    return extensions._REGISTRY


@pytest.fixture
def pack(registry):
    """Register the fake pack route with a handler the test sets."""
    state = {"result": None, "calls": 0, "commits": 0}

    def handler(turn):
        state["calls"] += 1
        if TRIGGER not in turn.content:
            return None
        result = state["result"]
        return result(turn) if callable(result) else result

    extensions.register_wake_route(_route(handler=handler), pack=PACK)
    return state


@pytest.fixture
def web_conversation(owner, personal):
    return create_conversation(workspace=personal, actor=owner)


def _voice(client, conversation, text):
    return chat_turn(client, conversation, text, input_mode="voice")


def _purposes():
    return set(ModelUsage.objects.values_list("purpose", flat=True))


def _drafts(events):
    return [event for event in events if event["type"] == "draft"]


def _user_message(conversation):
    return Message.objects.get(conversation=conversation, role="user")


# --- registration rules ----------------------------------------------------------


def test_a_valid_route_registers_in_order(registry):
    first = _route()
    second = _route(name="testpack.other")
    extensions.register_wake_route(first, pack=PACK)
    extensions.register_wake_route(second, pack=PACK)
    assert extensions.registered_wake_routes() == [first, second]
    assert extensions.get_wake_route(NAME) is first
    validate_routes()  # kernel table + registered routes
    extensions.unregister_wake_route(NAME)
    assert extensions.registered_wake_routes() == [second]


@pytest.mark.parametrize(
    ("route", "pack_label"),
    [
        (_route(name="other.make"), PACK),  # name not under the pack
        (_route(name="testpack"), PACK),  # malformed name
        (_route(name="Testpack.Make"), PACK),
        (_route(name="digest.today"), "digest"),  # a kernel route / namespace
        (_route(name="home.control"), "home"),
        (_route(name="tool.web_search"), "tool"),
        (_route(name="skill.pr"), "skill"),
        (_route(name="notices.more"), "notices"),
        (_route(), "TestPack"),  # not a lowercase app label
        (_route(), ""),
        (_route(effect="write"), PACK),
        (_route(effect="execute"), PACK),
        (_route(extra_effects=("direct_home",)), PACK),
        (_route(default_phrases=("zz paket",)), PACK),
        (_route(matched_by_code=False), PACK),
        (_route(handoff_pages=("workshop",)), PACK),
        (_route(handoff_pages=("/Workshop",)), PACK),
        (_route(handoff_pages=("/a/b",)), PACK),
        (_route(handoff_pages=("/" + "a" * 33,)), PACK),
        (_route(handoff_pages=["/workshop"]), PACK),
        (_route(handoff_labels=("",)), PACK),
        (_route(handoff_labels=("x" * 41,)), PACK),
        (_route(handoff_labels=("Aç​",)), PACK),
        (_route(handoff_labels=("Aç\n",)), PACK),
        (_route(handoff_labels=()), PACK),  # pages without labels
        (_route(handoff_pages=()), PACK),  # labels without pages
        (WakeRoute(**{**_route().__dict__, "handler": "x"}), PACK),
    ],
)
def test_registration_refuses_every_rule_break(registry, route, pack_label):
    with pytest.raises(ImproperlyConfigured):
        extensions.register_wake_route(route, pack=pack_label)
    assert extensions.registered_wake_routes() == []


def test_a_duplicate_is_refused(registry):
    extensions.register_wake_route(_route(), pack=PACK)
    with pytest.raises(ImproperlyConfigured, match="already registered"):
        extensions.register_wake_route(_route(), pack=PACK)


def test_a_route_without_handoff_registers(registry):
    extensions.register_wake_route(
        _route(handoff_pages=(), handoff_labels=(), effect="read"), pack=PACK
    )
    assert len(extensions.registered_wake_routes()) == 1


def test_kernel_routes_declare_no_handoff():
    for route in (*wake_routes.ROUTES, *wake_routes.CODE_ROUTES, *wake_routes.tool_routes()):
        assert route.handoff_pages == () and route.handoff_labels == ()


# --- order ------------------------------------------------------------------------


def test_a_pack_route_is_tried_after_home_control_and_before_skills(
    pack, owner, personal, web_conversation, monkeypatch
):
    order = []
    home = wake_routes.CODE_ROUTES[0]

    def home_handler(turn):
        order.append("home.control")
        return None

    monkeypatch.setattr(
        wake_routes, "CODE_ROUTES", (WakeRoute(**{**home.__dict__, "handler": home_handler}),)
    )
    real_skill = wake_routes._route_skill

    def skill(*args):
        order.append("skill")
        return real_skill(*args)

    monkeypatch.setattr(wake_routes, "_route_skill", skill)
    pack["result"] = lambda turn: (order.append(NAME), RouteResult(reply_text="ok"))[1]

    routed = route_voice_turn(
        web_conversation,
        actor=owner,
        content="Friday, zzpack bir şey",
        channel="web",
        input_mode="voice",
    )
    assert order == ["home.control", NAME]
    assert routed.route == NAME and routed.reply_text == "ok"

    order.clear()
    routed = route_voice_turn(
        web_conversation,
        actor=owner,
        content="Friday, başka bir şey",
        channel="web",
        input_mode="voice",
    )
    assert order == ["home.control", "skill"]
    assert routed is None


def test_a_kernel_phrase_route_always_wins(pack, owner, web_conversation):
    pack["result"] = RouteResult(reply_text="pack")
    routed = route_voice_turn(
        web_conversation, actor=owner, content="günaydın", channel="web", input_mode="voice"
    )
    assert routed.route == "digest.today"
    assert pack["calls"] == 0


def test_typed_and_non_owner_turns_never_reach_a_pack_route(
    pack, owner, member, personal, web_conversation
):
    pack["result"] = RouteResult(reply_text="pack")
    assert (
        route_voice_turn(
            web_conversation, actor=owner, content="zzpack", channel="web", input_mode="text"
        )
        is None
    )
    assert (
        route_voice_turn(
            web_conversation, actor=member, content="zzpack", channel="web", input_mode="voice"
        )
        is None
    )
    assert pack["calls"] == 0


# --- through the chat view ------------------------------------------------------


def test_a_valid_handoff_is_a_card_with_no_model_call(
    pack, chat_setup, owner, web_client, web_conversation
):
    draft_id = uuid.uuid4()
    before = Conversation.objects.count()

    def result(turn):
        def commit():
            pack["commits"] += 1

        return RouteResult(
            intent="handoff", intent_payload=_handoff(draft_id), reply_text=REPLY, commit=commit
        )

    pack["result"] = result
    events = _voice(web_client(owner), web_conversation, "Friday, zzpack kutu")
    assert reply_text(events) == REPLY
    [draft] = _drafts(events)
    assert draft == {
        "type": "draft",
        "kind": "handoff",
        "page": PAGE,
        "draft_id": str(draft_id),
        "label": LABEL,
    }
    assert pack["commits"] == 1
    assert not ModelUsage.objects.exists()
    user = _user_message(web_conversation)
    assert (user.intent, user.route) == ("handoff", NAME)
    assert user.intent_payload == _handoff(draft_id)
    assert Conversation.objects.count() == before


def test_a_raising_handler_is_a_miss(pack, chat_setup, owner, web_client, web_conversation, caplog):
    def boom(turn):
        raise RuntimeError("secret zzpack words")

    pack["result"] = boom
    with caplog.at_level(logging.WARNING, logger="assistant.wake_routes"):
        events = _voice(web_client(owner), web_conversation, "Friday, zzpack gizli kutu")
    assert "router.intent" in _purposes()
    assert _drafts(events) == []
    assert _user_message(web_conversation).route is None
    logged = " ".join(record.getMessage() for record in caplog.records)
    assert NAME in logged and "RuntimeError" in logged
    assert "secret" not in logged and "gizli" not in logged


def test_a_database_error_in_a_handler_does_not_poison_the_request(
    pack, chat_setup, owner, personal, web_client, web_conversation
):
    """The handler runs in its own savepoint: a failed query there is a
    miss, and the turn (and its enclosing transaction) carries on."""
    from django.db import connection

    def broken(turn):
        with connection.cursor() as cursor:
            cursor.execute("SELECT * FROM zzpack_no_such_table")

    pack["result"] = broken
    _voice(web_client(owner), web_conversation, "Friday, zzpack kutu")
    assert "router.intent" in _purposes()
    assert _user_message(web_conversation).route is None
    assert Conversation.objects.filter(workspace=personal).exists()


def test_a_raising_commit_rolls_back_and_degrades(
    pack, chat_setup, owner, personal, web_client, web_conversation, caplog
):
    before = Conversation.objects.count()

    def result(turn):
        def commit():
            Conversation.objects.create(workspace=personal, created_by=owner, title="pack write")
            raise ValueError("secret detail")

        return RouteResult(
            intent="handoff", intent_payload=_handoff(), reply_text=REPLY, commit=commit
        )

    pack["result"] = result
    with caplog.at_level(logging.WARNING, logger="assistant.wake_routes"):
        events = _voice(web_client(owner), web_conversation, "Friday, zzpack kutu")
    assert Conversation.objects.count() == before
    assert not Conversation.objects.filter(title="pack write").exists()
    assert _drafts(events) == []
    assert reply_text(events) != REPLY
    user = _user_message(web_conversation)
    assert user.intent == "chat" and user.intent_payload == {}
    logged = " ".join(record.getMessage() for record in caplog.records)
    assert NAME in logged and "ValueError" in logged and "secret" not in logged


def test_a_slow_handler_is_logged_by_name_and_milliseconds(
    pack, owner, web_conversation, monkeypatch, caplog, settings
):
    settings.ASSISTANT_PACK_ROUTE_SLOW_MS = 200
    ticks = iter([10.0, 11.5])
    monkeypatch.setattr(wake_routes.time, "monotonic", lambda: next(ticks))
    pack["result"] = RouteResult(reply_text="ok")
    with caplog.at_level(logging.WARNING, logger="assistant.wake_routes"):
        routed = route_voice_turn(
            web_conversation,
            actor=owner,
            content="Friday, zzpack gizli",
            channel="web",
            input_mode="voice",
        )
    assert routed.reply_text == "ok"  # logged, never interrupted
    [record] = [r for r in caplog.records if "took" in r.getMessage()]
    assert record.getMessage() == f"pack wake route {NAME} took 1500 ms"


@pytest.mark.parametrize(
    "intent,payload",
    [
        ("tool_request", {"tool_name": "ha_call_service", "payload": {"arguments": {}}}),
        ("home_direct", {"tool_name": "ha_call_service"}),
        ("connector_read", {"tool_name": "session_search"}),
        ("task_draft", {"title": "x", "due_date": None}),
        ("standing_intent", {}),
        ("memory_query", {}),
    ],
)
def test_a_pack_result_with_another_intent_is_plain_chat_and_no_commit(
    pack, owner, web_conversation, intent, payload
):
    def result(turn):
        def commit():
            pack["commits"] += 1

        return RouteResult(intent=intent, intent_payload=payload, reply_text="x", commit=commit)

    pack["result"] = result
    routed = route_voice_turn(
        web_conversation, actor=owner, content="zzpack", channel="web", input_mode="voice"
    )
    assert routed.classification == {"intent": "chat", "intent_payload": {}}
    assert routed.reply_text is None
    assert pack["commits"] == 0


def test_a_pack_result_carrying_a_provenance_marker_is_plain_chat(pack, owner, web_conversation):
    pack["result"] = RouteResult(reply_text="x", provenance=object())
    routed = route_voice_turn(
        web_conversation, actor=owner, content="zzpack", channel="web", input_mode="voice"
    )
    assert routed.classification == {"intent": "chat", "intent_payload": {}}
    assert routed.reply_text is None


@pytest.mark.parametrize(
    "payload,reply",
    [
        ({**_handoff(), "extra": "x"}, REPLY),
        ({k: v for k, v in _handoff().items() if k != "label"}, REPLY),
        (_handoff(page="/approvals"), REPLY),  # not a declared page
        (_handoff(page="https://example.test/x"), REPLY),
        (_handoff(draft_id="not-a-uuid"), REPLY),
        (_handoff(draft_id=str(uuid.uuid4()).upper()), REPLY),
        (_handoff(draft_id=7), REPLY),
        (_handoff(label="bana bir saat mekanizması tasarla"), REPLY),  # free text
        (_handoff(route="testpack.other"), REPLY),
        (_handoff(), None),  # no reply
        (_handoff(), ""),
    ],
)
def test_a_malformed_handoff_is_plain_chat_and_no_commit(
    pack, owner, web_conversation, payload, reply
):
    def result(turn):
        def commit():
            pack["commits"] += 1

        return RouteResult(
            intent="handoff", intent_payload=payload, reply_text=reply, commit=commit
        )

    pack["result"] = result
    routed = route_voice_turn(
        web_conversation, actor=owner, content="zzpack", channel="web", input_mode="voice"
    )
    assert routed.classification == {"intent": "chat", "intent_payload": {}}
    assert routed.reply_text is None
    assert pack["commits"] == 0


def test_a_kernel_route_can_never_return_a_handoff(owner, web_conversation, monkeypatch):
    home = wake_routes.CODE_ROUTES[0]

    def handler(turn):
        return RouteResult(intent="handoff", intent_payload=_handoff(), reply_text=REPLY)

    monkeypatch.setattr(
        wake_routes, "CODE_ROUTES", (WakeRoute(**{**home.__dict__, "handler": handler}),)
    )
    routed = route_voice_turn(
        web_conversation, actor=owner, content="zzpack", channel="web", input_mode="voice"
    )
    assert routed.classification == {"intent": "chat", "intent_payload": {}}


def test_the_cap_still_runs_on_a_pack_result(pack, owner, web_conversation, monkeypatch):
    from assistant import services

    def strict(classification, *, input_mode):
        return {"intent": "chat", "intent_payload": {}}

    monkeypatch.setattr(services, "apply_voice_capability_cap", strict)

    def result(turn):
        def commit():
            pack["commits"] += 1

        return RouteResult(
            intent="handoff", intent_payload=_handoff(), reply_text=REPLY, commit=commit
        )

    pack["result"] = result
    routed = route_voice_turn(
        web_conversation, actor=owner, content="zzpack", channel="web", input_mode="voice"
    )
    assert routed.reply_text is None and pack["commits"] == 0


# --- the intent ---------------------------------------------------------------------


def test_handoff_is_a_code_only_proposal():
    assert Message.Intent.HANDOFF in CODE_ONLY_INTENTS
    assert INTENT_EFFECTS[Message.Intent.HANDOFF] == "proposal"
    with pytest.raises(IntentParseError, match="unrecognized intent value"):
        parse_intent('{"intent": "handoff", "tool_name": null}')


def test_the_payload_check_needs_a_registered_route(registry):
    payload = _handoff()
    assert extensions.registered_handoff_ok(payload) is False
    assert validate_handoff_payload(payload, route=None) is False
    extensions.register_wake_route(_route(), pack=PACK)
    assert extensions.registered_handoff_ok(payload) is True
    assert validate_handoff_payload(payload, route=_route()) is True
    assert extensions.registered_handoff_ok("x") is False
    assert extensions.registered_handoff_ok({**payload, "route": 3}) is False


# --- the empty registry ------------------------------------------------------------


def test_the_empty_registry_changes_nothing(registry, chat_setup, owner, web_client, personal):
    validate_routes()
    conversation = create_conversation(workspace=personal, actor=owner)
    events = _voice(web_client(owner), conversation, "Friday, bana bir saat mekanizması tasarla")
    assert "router.intent" in _purposes()
    assert _drafts(events) == []
    assert _user_message(conversation).route is None


@pytest.mark.skipif(
    any(config.label == "workshop" for config in django_apps.get_app_configs()),
    reason="the kernel-only job (no pack installed)",
)
def test_kernel_only_no_pack_route_is_registered():
    assert extensions.registered_wake_routes() == []
