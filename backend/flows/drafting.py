"""Flow drafts (Phase 14 branch 5, ADR-019 decision 6).

The owner describes an automation in words; one gateway call (purpose
`flows.draft`) turns it into a draft definition the owner sees in the
`/flows` editor. Nothing is saved here: saving creates a draft version
through `services.create_flow` / `create_version` (the owner's web action)
and approval stays the owner's review of that version.

What the model is given: the owner's request (fenced as data) and a
catalogue of this workspace's tools -- Friday-authored names, descriptions
and argument names, never a server's own text. Its answer is untrusted:
parsed strictly, validated with `schema.validate_definition`, scrubbed,
and returned with the validator's problems for the owner to fix.
"""

import json
import re

from django.conf import settings
from django.core.cache import cache
from django.utils import timezone

from ai_core.exceptions import BudgetExceeded, GatewayError
from ai_core.gateway import InferenceGateway
from ai_core.models import PromptTemplate
from flows import schema
from flows.engine import _scrubbed, proposable_gated_tools, readable_tools
from tools import registry

DRAFT_PURPOSE = "flows.draft"
DRAFT_PROMPT_NAME = "friday_flows_draft"
MAX_REQUEST_CHARS = 2000
MAX_NAME_CHARS = 80
MAX_OUTPUT_TOKENS = 1500
_FENCE_RE = re.compile(r"\A```(?:json)?\s*(.*?)\s*```\Z", re.S)
_TAG_RE = re.compile(r"<(\s*/?\s*)(owner_request|tools)", re.IGNORECASE)


class DraftError(Exception):
    code = "draft_unavailable"

    def __init__(self, code=None):
        if code:
            self.code = code
        super().__init__(self.code)


class DraftUnusable(DraftError):
    """The model's answer was not a usable draft."""

    code = "draft_unusable"


class DraftUnavailable(DraftError):
    """No prompt, no eligible provider, or the budget refused."""

    code = "draft_unavailable"


class DraftThrottled(DraftError):
    code = "throttled"


def _fence(text: str) -> str:
    """The request can neither close its fence nor forge the tool list."""
    return _TAG_RE.sub(lambda m: "‹" + m.group(1) + m.group(2), text)


def _prompt():
    template = (
        PromptTemplate.objects.select_related("active_version")
        .filter(name=DRAFT_PROMPT_NAME)
        .first()
    )
    return template.active_version if template is not None else None


def _argument_names(serializer) -> list[str]:
    if serializer is None:
        return []
    try:
        return sorted(serializer().fields)
    except Exception:  # noqa: BLE001 -- an unusual serializer lists no arguments
        return []


def tool_catalog(workspace) -> dict:
    """The tools a draft may name, in Friday's own words: each read tool's
    name, description, arguments and the arguments that must be literal
    (scope; all of them when the tool declares none), and each proposable
    gated tool's name, label and literal (destination) arguments."""
    reads = []
    for name in readable_tools(workspace):
        spec = registry.get_read_tool(name)
        if spec is None:
            continue
        arguments = _argument_names(spec.argument_serializer)
        literal = sorted(spec.scope_fields) if spec.scope_fields is not None else arguments
        reads.append(
            {
                "name": spec.name,
                "description": spec.description,
                "arguments": arguments,
                "literal_arguments": literal,
                "unattended": "flow" in spec.channels,
            }
        )
    gated = []
    for name in proposable_gated_tools():
        tool = registry.get_tool(name)
        if tool is None:
            continue
        gated.append(
            {
                "name": name,
                "label": tool.label or name,
                "literal_arguments": (
                    sorted(tool.destination_fields)
                    if tool.destination_fields is not None
                    else "all"
                ),
            }
        )
    return {"read_tools": reads, "gated_tools": gated}


def parse_draft(raw: str) -> tuple[str, dict]:
    text = (raw or "").strip()
    fenced = _FENCE_RE.match(text)
    if fenced:
        text = fenced.group(1)
    try:
        payload = json.loads(text)
    except (TypeError, ValueError):
        raise DraftUnusable() from None
    if not isinstance(payload, dict) or set(payload) != {"name", "definition"}:
        raise DraftUnusable()
    name, definition = payload["name"], payload["definition"]
    if not isinstance(name, str) or not name.strip() or not isinstance(definition, dict):
        raise DraftUnusable()
    return name.strip()[:MAX_NAME_CHARS], definition


def _slot_key(workspace) -> str:
    return f"flows:drafts:{workspace.pk}:{timezone.localdate().isoformat()}"


def _take_daily_slot(workspace) -> bool:
    key = _slot_key(workspace)
    try:
        cache.add(key, 0, 2 * 24 * 3600)
        try:
            used = cache.incr(key)
        except ValueError:
            cache.set(key, 1, 2 * 24 * 3600)
            used = 1
    except Exception:  # noqa: BLE001 -- a cache outage is "unavailable", never a 500
        raise DraftUnavailable() from None
    return used <= settings.FLOWS_DRAFTS_PER_DAY


def _give_back_slot(workspace) -> None:
    """A call that produced nothing (no prompt, provider or budget) does
    not count against the day."""
    try:
        cache.decr(_slot_key(workspace))
    except Exception:  # noqa: BLE001 -- best effort
        pass


def draft(*, actor, workspace, request_text: str) -> dict:
    """One draft for the owner's description. The caller has checked the
    owner over the web. Returns `{"name", "definition", "problems"}`;
    raises `DraftUnusable`, `DraftThrottled` or `DraftUnavailable`."""
    from flows import approval

    prompt = _prompt()
    if prompt is None:
        raise DraftUnavailable()
    if not _take_daily_slot(workspace):
        raise DraftThrottled()
    catalog = tool_catalog(workspace)
    messages = [
        {"role": "system", "content": prompt.content},
        {
            "role": "user",
            "content": (
                f"<tools>\n{_fence(json.dumps(catalog, ensure_ascii=False))}\n</tools>\n"
                f"<owner_request>\n{_fence(request_text)}\n</owner_request>"
            ),
        },
    ]
    try:
        result = InferenceGateway().complete(
            DRAFT_PURPOSE,
            messages,
            actor=actor,
            workspace=workspace,
            prompt_version=prompt,
            personal_data=True,
            params={"max_tokens": MAX_OUTPUT_TOKENS},
            context_report={"flows": {"draft": True, "tools": len(catalog["read_tools"])}},
        )
    except (BudgetExceeded, GatewayError):
        _give_back_slot(workspace)
        raise DraftUnavailable() from None
    name, definition = parse_draft(result.text)
    definition = _scrubbed(definition)
    read_tools = readable_tools(workspace)
    problems = []
    try:
        schema.validate_definition(
            definition, read_tools=read_tools, gated_tools=proposable_gated_tools()
        )
    except schema.DefinitionError as exc:
        problems = list(exc.problems)
    else:
        problems = approval.pinning_problems(definition) + approval.unavailable_tools(
            definition, read_tools
        )
    return {
        "name": _scrubbed(name),
        "definition": definition,
        "problems": [{"path": path, "code": code} for path, code in problems],
    }
