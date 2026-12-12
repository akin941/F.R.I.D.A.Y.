import pytest

from flows.schema import (
    DefinitionError,
    definition_sha256,
    read_tools_used,
    validate_definition,
)

TOOLS = {"github_prs", "weather"}


def definition(*steps):
    return {"schema": 1, "trigger": {"kind": "manual"}, "steps": list(steps)}


GOOD = definition(
    {"id": "prs", "kind": "read", "tool": "github_prs", "args": {"state": "open"}},
    {"id": "summary", "kind": "transform", "set": {"count": "{{ steps.prs.data | length }}"}},
    {
        "id": "each",
        "kind": "foreach",
        "items": "{{ steps.prs.data }}",
        "as": "pr",
        "steps": [{"id": "say", "kind": "notify", "text": "PR: {{ pr.title }}"}],
    },
    {
        "id": "done",
        "kind": "notify",
        "text": "{{ steps.summary.count }} PR",
        "when": {"left": "{{ steps.summary.count }}", "op": "gt", "right": 0},
    },
)


def problems(value):
    with pytest.raises(DefinitionError) as exc:
        validate_definition(value, read_tools=TOOLS)
    return {code for _, code in exc.value.problems}


def test_a_valid_definition_round_trips():
    assert validate_definition(GOOD, read_tools=TOOLS) == GOOD
    assert read_tools_used(GOOD) == ["github_prs"]


def test_the_sha256_is_over_canonical_json():
    reordered = {"steps": GOOD["steps"], "trigger": {"kind": "manual"}, "schema": 1}
    assert definition_sha256(GOOD) == definition_sha256(reordered)
    assert len(definition_sha256(GOOD)) == 64


@pytest.mark.parametrize(
    ("value", "code"),
    [
        ("nope", "not_an_object"),
        ({**GOOD, "extra": 1}, "unknown_keys"),
        ({**GOOD, "schema": 2}, "unsupported_schema"),
        ({**GOOD, "trigger": {"kind": "cron"}}, "unknown_trigger"),
        ({**GOOD, "trigger": {"kind": "manual", "x": 1}}, "unknown_keys"),
        (definition(), "required"),
        (definition({"id": "a", "kind": "shell", "cmd": "rm"}), "unknown_kind"),
        (definition({"id": "A", "kind": "notify", "text": "x"}), "bad_id"),
        (definition({"id": "steps", "kind": "notify", "text": "x"}), "duplicate_id"),
        (
            definition(
                {"id": "a", "kind": "notify", "text": "x"},
                {"id": "a", "kind": "notify", "text": "y"},
            ),
            "duplicate_id",
        ),
        (definition({"id": "a", "kind": "read", "tool": "mail_send"}), "unknown_tool"),
        (definition({"id": "a", "kind": "read", "tool": "weather", "args": []}), "not_an_object"),
        (definition({"id": "a", "kind": "notify", "text": "{{ os.x }}"}), "template_error"),
        (definition({"id": "a", "kind": "notify", "text": "x" * 501}), "too_long"),
        (definition({"id": "a", "kind": "notify", "text": " "}), "required"),
        (definition({"id": "a", "kind": "transform", "set": {}}), "required"),
        (definition({"id": "a", "kind": "transform", "set": {"Bad Key": 1}}), "bad_field_name"),
        (
            definition({"id": "a", "kind": "notify", "text": "x", "when": {"left": 1, "op": "~"}}),
            "unknown_operator",
        ),
        (
            definition({"id": "a", "kind": "notify", "text": "x", "when": {"left": 1, "op": "eq"}}),
            "required",
        ),
        (
            definition({"id": "a", "kind": "foreach", "items": "[]", "steps": []}),
            "required",
        ),
        (
            definition(
                {
                    "id": "a",
                    "kind": "foreach",
                    "items": "{{ input.x }}",
                    "as": "steps",
                    "steps": [{"id": "b", "kind": "notify", "text": "x"}],
                }
            ),
            "bad_id",
        ),
    ],
)
def test_invalid_definitions_name_the_problem(value, code):
    assert code in problems(value)


def test_unary_conditions_need_no_right_side():
    ok = definition(
        {"id": "a", "kind": "notify", "text": "x", "when": {"left": "{{ input.x }}", "op": "empty"}}
    )
    validate_definition(ok, read_tools=TOOLS)


def test_foreach_depth_is_limited():
    inner = {"id": "c", "kind": "notify", "text": "x"}
    level2 = {"id": "b", "kind": "foreach", "items": "{{ item.x }}", "steps": [inner]}
    level3 = {
        "id": "z",
        "kind": "foreach",
        "items": "{{ item.y }}",
        "steps": [{"id": "d", "kind": "notify", "text": "x"}],
    }
    two = definition({"id": "a", "kind": "foreach", "items": "{{ input.x }}", "steps": [level2]})
    validate_definition(two, read_tools=TOOLS)
    three = definition(
        {
            "id": "a",
            "kind": "foreach",
            "items": "{{ input.x }}",
            "steps": [{**level2, "steps": [level3]}],
        }
    )
    assert "too_deep" in problems(three)


def test_the_foreach_variable_is_only_visible_inside_the_loop():
    outside = definition(
        {
            "id": "a",
            "kind": "foreach",
            "items": "{{ input.x }}",
            "as": "pr",
            "steps": [{"id": "b", "kind": "notify", "text": "{{ pr.t }}"}],
        },
        {"id": "c", "kind": "notify", "text": "{{ pr.t }}"},
    )
    assert "template_error" in problems(outside)


def test_size_and_step_limits(settings):
    settings.FLOWS_MAX_STEPS = 2
    many = definition(*[{"id": f"s{i}", "kind": "notify", "text": "x"} for i in range(3)])
    assert "too_many_steps" in problems(many)
    huge = definition({"id": "a", "kind": "transform", "set": {"x": "y" * 40000}})
    assert "too_large" in problems(huge)
