"""The flow template language (Phase 14 D4).

`{{ path | filter:arg | filter }}` and nothing else: no attribute access on
Python objects, no calls, no arithmetic, no `eval`. A path walks plain JSON
values (dicts by key, lists by integer index); a missing segment is `None`.
Filters come from a closed table.

- A string that is exactly one template keeps the value's JSON type
  (`"{{ steps.prs.data }}"` is the list itself).
- A string mixing text and templates renders each template to text.
- Anything that is not a string is returned unchanged (a literal).

Pure: imports only the standard library.
"""

import json
import re

TEMPLATE_RE = re.compile(r"\{\{\s*(.*?)\s*\}\}", re.S | re.ASCII)
_WHOLE_RE = re.compile(r"\A\{\{\s*(.*?)\s*\}\}\Z", re.S | re.ASCII)
_SEGMENT_RE = re.compile(r"\A(?:[A-Za-z][A-Za-z0-9_]{0,63}|[0-9]{1,6})\Z", re.ASCII)
ROOTS = frozenset({"input", "steps", "now", "item"})
MAX_RENDERED_CHARS = 20_000
MAX_TRUNCATE = 10_000


class TemplateError(ValueError):
    """A template that cannot be parsed or a filter misused. `code` is the
    closed token the engine stores (`template_error`); the message never
    reaches an API response."""

    code = "template_error"


def _bounded(text: str) -> str:
    if len(text) > MAX_RENDERED_CHARS:
        raise TemplateError("rendered text too long")
    return text


def _json(value) -> str:
    return _bounded(json.dumps(value, ensure_ascii=False, sort_keys=True))


def _to_text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (dict, list)):
        return _json(value)
    return _bounded(str(value))


def _length(value, _arg):
    if value is None:
        return 0
    if isinstance(value, (str, list, dict)):
        return len(value)
    raise TemplateError("length needs a string, list or object")


def _first(value, _arg):
    if isinstance(value, (list, str)) and value:
        return value[0]
    return None


def _last(value, _arg):
    if isinstance(value, (list, str)) and value:
        return value[-1]
    return None


def _join(value, arg):
    if value is None:
        return ""
    if not isinstance(value, list):
        raise TemplateError("join needs a list")
    separator = arg if arg is not None else ", "
    parts, total = [], 0
    for item in value:
        text = _to_text(item)
        total += len(text) + len(separator)
        if total > MAX_RENDERED_CHARS + len(separator):
            raise TemplateError("rendered text too long")
        parts.append(text)
    return separator.join(parts)


def _default(value, arg):
    return arg if value in (None, "", [], {}) else value


def _truncate(value, arg):
    try:
        limit = int(arg)
    except (TypeError, ValueError) as exc:
        raise TemplateError("truncate needs a number") from exc
    if limit < 0 or limit > MAX_TRUNCATE:
        raise TemplateError("truncate limit out of range")
    text = _to_text(value)
    return text if len(text) <= limit else text[:limit].rstrip() + "…"


def _keys(value, _arg):
    if isinstance(value, dict):
        return sorted(value)
    return []


FILTERS = {
    "length": _length,
    "upper": lambda value, _arg: _to_text(value).upper(),
    "lower": lambda value, _arg: _to_text(value).lower(),
    "trim": lambda value, _arg: _to_text(value).strip(),
    "first": _first,
    "last": _last,
    "join": _join,
    "default": _default,
    "truncate": _truncate,
    "json": lambda value, _arg: _json(value),
    "keys": _keys,
}


def _split_filters(expression: str) -> list[str]:
    """Split on `|` outside double quotes."""
    parts, current, quoted = [], [], False
    for char in expression:
        if char == '"':
            quoted = not quoted
        if char == "|" and not quoted:
            parts.append("".join(current).strip())
            current = []
        else:
            current.append(char)
    if quoted:
        raise TemplateError("unterminated quote")
    parts.append("".join(current).strip())
    return parts


def _parse_arg(raw: str | None):
    if raw is None:
        return None
    raw = raw.strip()
    if len(raw) >= 2 and raw[0] == raw[-1] == '"':
        return raw[1:-1]
    return raw


def parse_path(path: str, *, extra_roots=frozenset()) -> list[str]:
    """Validate a dotted path and return its segments."""
    segments = path.split(".")
    if not segments or segments[0] not in ROOTS | frozenset(extra_roots):
        raise TemplateError("unknown root")
    for segment in segments:
        if not _SEGMENT_RE.match(segment):
            raise TemplateError("bad path segment")
    return segments


def parse_expression(expression: str, *, extra_roots=frozenset()):
    """`path | filter:arg ...` -> (segments, [(filter, arg), ...])."""
    parts = _split_filters(expression)
    segments = parse_path(parts[0], extra_roots=extra_roots)
    filters = []
    for part in parts[1:]:
        name, has_arg, arg = part.partition(":")
        name = name.strip()
        if name not in FILTERS:
            raise TemplateError("unknown filter")
        filters.append((name, _parse_arg(arg) if has_arg else None))
    return segments, filters


def _resolve(segments: list[str], context: dict):
    value = context
    for segment in segments:
        if isinstance(value, dict):
            value = value.get(segment)
        elif isinstance(value, list) and segment.isdigit():
            index = int(segment)
            value = value[index] if index < len(value) else None
        else:
            return None
        if value is None:
            return None
    return value


def evaluate(expression: str, context: dict, *, extra_roots=frozenset()):
    segments, filters = parse_expression(expression, extra_roots=extra_roots)
    value = _resolve(segments, context)
    for name, arg in filters:
        value = FILTERS[name](value, arg)
    return value


def render(value, context: dict, *, extra_roots=frozenset()):
    """Render one definition value against `context` (see module doc).
    Dicts and lists are rendered recursively."""
    if isinstance(value, dict):
        return {key: render(item, context, extra_roots=extra_roots) for key, item in value.items()}
    if isinstance(value, list):
        return [render(item, context, extra_roots=extra_roots) for item in value]
    if not isinstance(value, str):
        return value
    whole = _WHOLE_RE.match(value)
    if whole and "{{" not in whole.group(1):
        result = evaluate(whole.group(1), context, extra_roots=extra_roots)
        if isinstance(result, str):
            _bounded(result)
        return result
    rendered = TEMPLATE_RE.sub(
        lambda match: _to_text(evaluate(match.group(1), context, extra_roots=extra_roots)), value
    )
    if len(rendered) > MAX_RENDERED_CHARS:
        raise TemplateError("rendered text too long")
    return rendered


def check(value, *, extra_roots=frozenset()) -> None:
    """Parse every template inside `value` without evaluating it (the
    definition validator). Raises `TemplateError`."""
    if isinstance(value, dict):
        for item in value.values():
            check(item, extra_roots=extra_roots)
        return
    if isinstance(value, list):
        for item in value:
            check(item, extra_roots=extra_roots)
        return
    if not isinstance(value, str):
        return
    if value.count("{{") != value.count("}}"):
        raise TemplateError("unbalanced braces")
    for match in TEMPLATE_RE.finditer(value):
        parse_expression(match.group(1), extra_roots=extra_roots)
