import pytest

from assistant.intent import IntentParseError, parse_intent


class TestParseIntent:
    @pytest.mark.parametrize(
        "intent",
        ["chat", "memory_query", "knowledge_query", "task_draft"],
    )
    def test_non_tool_intents_parse_with_null_tool_name(self, intent):
        raw = f'{{"intent": "{intent}", "tool_name": null}}'
        assert parse_intent(raw) == {"intent": intent, "tool_name": None}

    def test_tool_request_parses_with_tool_name(self):
        raw = '{"intent": "tool_request", "tool_name": "vault_export"}'
        assert parse_intent(raw) == {"intent": "tool_request", "tool_name": "vault_export"}

    @pytest.mark.parametrize("tool_name", ['"ha_call_service"', "null"])
    def test_the_code_only_home_direct_intent_is_unrecognized(self, tool_name):
        """Phase 13b D10a lock 1: the router can never return `home_direct`."""
        with pytest.raises(IntentParseError, match="unrecognized intent value"):
            parse_intent(f'{{"intent": "home_direct", "tool_name": {tool_name}}}')

    def test_every_other_intent_is_still_allowed(self):
        from assistant.intent import _ALLOWED_INTENTS, CODE_ONLY_INTENTS
        from assistant.models import Message

        # Phase 7b D3: `handoff` is code-only too (a pack route's result).
        assert CODE_ONLY_INTENTS == {"home_direct", "handoff"}
        assert _ALLOWED_INTENTS == set(Message.Intent.values) - {"home_direct", "handoff"}

    def test_malformed_json_raises(self):
        with pytest.raises(IntentParseError):
            parse_intent("not json")

    def test_non_object_json_raises(self):
        with pytest.raises(IntentParseError):
            parse_intent("[1, 2, 3]")

    def test_unexpected_top_level_keys_raises(self):
        with pytest.raises(IntentParseError):
            parse_intent('{"intent": "chat", "tool_name": null, "extra": 1}')

    def test_missing_tool_name_key_raises(self):
        with pytest.raises(IntentParseError):
            parse_intent('{"intent": "chat"}')

    def test_unrecognized_intent_raises(self):
        with pytest.raises(IntentParseError):
            parse_intent('{"intent": "delete_everything", "tool_name": null}')

    def test_non_string_intent_raises(self):
        with pytest.raises(IntentParseError):
            parse_intent('{"intent": 1, "tool_name": null}')

    def test_tool_request_with_null_tool_name_raises(self):
        with pytest.raises(IntentParseError):
            parse_intent('{"intent": "tool_request", "tool_name": null}')

    def test_tool_request_with_blank_tool_name_raises(self):
        with pytest.raises(IntentParseError):
            parse_intent('{"intent": "tool_request", "tool_name": "   "}')

    def test_tool_request_with_non_string_tool_name_raises(self):
        with pytest.raises(IntentParseError):
            parse_intent('{"intent": "tool_request", "tool_name": 5}')

    def test_non_tool_intent_with_non_null_tool_name_raises(self):
        with pytest.raises(IntentParseError):
            parse_intent('{"intent": "chat", "tool_name": "vault_export"}')
