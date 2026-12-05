import pytest

from flows import templates
from flows.templates import TemplateError, check, render

CONTEXT = {
    "input": {"name": "Ada", "tags": ["a", "b"], "n": 3, "empty": ""},
    "steps": {"prs": {"data": [{"title": "Fix"}, {"title": "Add"}], "text": "two"}},
    "now": "2026-12-04T09:00:00+03:00",
}


def test_a_whole_template_keeps_the_json_type():
    assert render("{{ steps.prs.data }}", CONTEXT) == [{"title": "Fix"}, {"title": "Add"}]
    assert render("{{ input.n }}", CONTEXT) == 3
    assert render("{{input.missing}}", CONTEXT) is None


def test_a_mixed_string_renders_text():
    assert render("Hi {{ input.name }}, {{ input.n }} items", CONTEXT) == "Hi Ada, 3 items"
    assert render("x{{ input.missing }}y", CONTEXT) == "xy"


def test_list_indexes_and_nested_values():
    assert render("{{ steps.prs.data.1.title }}", CONTEXT) == "Add"
    assert render("{{ steps.prs.data.9.title }}", CONTEXT) is None
    assert render({"a": ["{{ input.name }}", 1]}, CONTEXT) == {"a": ["Ada", 1]}


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        ("{{ input.tags | length }}", 2),
        ("{{ input.name | upper }}", "ADA"),
        ("{{ input.tags | join }}", "a, b"),
        ('{{ input.tags | join:" / " }}', "a / b"),
        ("{{ input.tags | first }}", "a"),
        ("{{ input.tags | last }}", "b"),
        ("{{ input.empty | default:yok }}", "yok"),
        ("{{ input.name | truncate:1 }}", "A…"),
        ("{{ steps.prs | keys }}", ["data", "text"]),
        ("{{ input.tags | json }}", '["a", "b"]'),
        ("{{ input.missing | length }}", 0),
    ],
)
def test_filters(expression, expected):
    assert render(expression, CONTEXT) == expected


@pytest.mark.parametrize(
    "bad",
    [
        "{{ os.environ }}",
        "{{ input.__class__ }}",
        "{{ input.name | eval }}",
        "{{ input.name() }}",
        '{{ input.tags | join:" }}',
        "{{ input.name",
    ],
)
def test_bad_templates_are_refused(bad):
    with pytest.raises(TemplateError):
        check(bad)


def test_a_misused_filter_is_a_template_error():
    with pytest.raises(TemplateError):
        render("{{ input.n | join }}", CONTEXT)
    with pytest.raises(TemplateError):
        render("{{ input.n | truncate:abc }}", CONTEXT)


def test_extra_roots_are_only_valid_where_declared():
    with pytest.raises(TemplateError):
        check("{{ pr.title }}")
    check("{{ pr.title }}", extra_roots={"pr"})
    assert render("{{ pr.title }}", {**CONTEXT, "pr": {"title": "T"}}, extra_roots={"pr"}) == "T"


def test_rendered_text_is_bounded(monkeypatch):
    monkeypatch.setattr(templates, "MAX_RENDERED_CHARS", 10)
    with pytest.raises(TemplateError):
        render("x {{ input.tags | json }} {{ input.tags | json }}", CONTEXT)
