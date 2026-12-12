"""Todoist -- the owner's tasks (Phase 15 branch 6b, D5).

A declarative HTTP bridge (`connectors.bridges.http`) against Todoist's
unified API v1 (`https://api.todoist.com/api/v1`; REST v2 and Sync v9 were
shut down in 2025). Keyed: the owner's personal API token lives in the
credential vault as `todoist / api_token` and is sent as a bearer token.

- `todoist_tasks` (read, flow read): active tasks matching a Todoist
  filter (`GET /tasks/filter`, default `today | overdue`).
- `todoist_projects` (read, flow read): the project list, so a task can
  be filed in one.
- `todoist_add_task` (gated write): one new task (`POST /tasks`); a card on
  `/approvals` every time, nothing sent before the owner approves it.

Personal data class, personal workspaces only. Responses are projected to
the declared fields; credentialed results are never cached.
"""

from rest_framework import serializers

from connectors.bridges.http import HttpBridge, HttpOperation
from connectors.manifest import (
    KIND_NATIVE,
    STATUS_ACTIVE,
    TOOL_READ,
    TOOL_WRITE,
    WORKSPACE_PERSONAL,
    ConnectorManifest,
    ToolPolicy,
)
from core.channels import CHANNEL_WEB
from tools.registry import PollItems

HOST = "api.todoist.com"
CREDENTIAL = "api_token"
DUE_LANGS = ("en", "tr", "de", "fr", "es", "it", "nl", "pt")
# Todoist's API priority: 1 normal ... 4 urgent (the app shows 4 as "p1").
PRIORITY_LABELS = {1: "normal (p4)", 2: "orta (p3)", 3: "yüksek (p2)", 4: "acil (p1)"}
_ID = r"\A[A-Za-z0-9]{1,40}\Z"


class TasksArgs(serializers.Serializer):
    query = serializers.CharField(
        min_length=1, max_length=300, required=False, default="today | overdue"
    )
    limit = serializers.IntegerField(min_value=1, max_value=50, required=False, default=20)


class ProjectsArgs(serializers.Serializer):
    pass


class AddTaskArgs(serializers.Serializer):
    content = serializers.CharField(min_length=1, max_length=500)
    description = serializers.CharField(max_length=4000, required=False, allow_blank=True)
    project_id = serializers.RegexField(_ID, required=False, allow_blank=True)
    due_string = serializers.CharField(max_length=100, required=False, allow_blank=True)
    due_lang = serializers.ChoiceField(choices=DUE_LANGS, required=False, allow_blank=True)
    priority = serializers.IntegerField(min_value=1, max_value=4, required=False, default=1)


def render_add_task(arguments):
    """Decision-dialog rows: exactly what is created."""
    due = arguments.get("due_string") or "—"
    if arguments.get("due_string") and arguments.get("due_lang"):
        due = f"{due} ({arguments['due_lang']})"
    priority = int(arguments.get("priority") or 1)
    return [
        {"label": "Hizmet", "value": "Todoist"},
        {"label": "Görev", "value": arguments["content"]},
        {"label": "Açıklama", "value": arguments.get("description") or "—"},
        {"label": "Proje", "value": arguments.get("project_id") or "Gelen kutusu"},
        {"label": "Tarih", "value": due},
        {"label": "Öncelik", "value": PRIORITY_LABELS.get(priority, str(priority))},
    ]


_TASK = {
    "id": "id",
    "content": "content",
    "description": "description",
    "project_id": "project_id",
    "priority": "priority",
    "due_date": "due.date",
    "due_string": "due.string",
    "is_recurring": "due.is_recurring",
    "labels": ("labels", ""),
}

TASKS = HttpOperation(
    server_tool="tasks",
    host=HOST,
    path="/api/v1/tasks/filter",
    query={"query": "arg:query", "limit": "arg:limit"},
    projection={"tasks": ("results", _TASK)},
    list_cap=50,
    max_bytes=524_288,
    cache_seconds=0,
    credential=CREDENTIAL,
    auth="bearer",
)

PROJECTS = HttpOperation(
    server_tool="projects",
    host=HOST,
    path="/api/v1/projects",
    query={"limit": "200"},
    projection={
        "projects": (
            "results",
            {
                "id": "id",
                "name": "name",
                "is_inbox": "inbox_project",
                "is_archived": "is_archived",
                "parent_id": "parent_id",
            },
        )
    },
    list_cap=100,
    max_bytes=524_288,
    cache_seconds=0,
    credential=CREDENTIAL,
    auth="bearer",
)

ADD_TASK = HttpOperation(
    server_tool="add_task",
    host=HOST,
    path="/api/v1/tasks",
    method="POST",
    body={
        "content": "arg:content",
        "description": "arg:description",
        "project_id": "arg:project_id",
        "due_string": "arg:due_string",
        "due_lang": "arg:due_lang",
        "priority": "arg:priority",
    },
    projection={
        "id": "id",
        "content": "content",
        "project_id": "project_id",
        "due_date": "due.date",
    },
    max_bytes=65_536,
    cache_seconds=0,
    credential=CREDENTIAL,
    auth="bearer",
)

BRIDGE = HttpBridge((TASKS, PROJECTS, ADD_TASK), server_name="todoist")

# sha256 of each operation's declared shape (`connectors/tests/test_keyed_catalogue.py`).
TASKS_PIN = "7d940921556147cfedfb7893927b33493fda7b18f1c9203596ef840a332b10d1"
PROJECTS_PIN = "2648829731bf1772d3bd9ed54d98cd4a82a6f262426d7afb65d55fe70dae5eb0"
ADD_TASK_PIN = "bcd19e2a7ae9f116b9c66dbd932a71ce766e6249e1f6d3f6e0f43b9c15ab26fd"

MANIFEST = ConnectorManifest(
    name="todoist",
    version=1,
    display_name="Todoist",
    kind=KIND_NATIVE,
    status=STATUS_ACTIVE,
    data_class="personal",
    workspace_types=frozenset({WORKSPACE_PERSONAL}),
    read_channels=frozenset({CHANNEL_WEB}),
    tools=(
        ToolPolicy(
            name="todoist_tasks",
            server_tool="tasks",
            kind=TOOL_READ,
            description=(
                "The owner's active Todoist tasks matching a Todoist filter query "
                "(default 'today | overdue'; e.g. 'tomorrow', '#Work', 'p1'): content, "
                "project, priority (4 = urgent), due date and labels."
            ),
            argument_serializer=TasksArgs,
            schema_sha256=TASKS_PIN,
            label="Todoist görevleri",
            flow_read=True,
            # Phase 20 D5: a poll trigger may watch it (the task id).
            poll_items=PollItems(list_path="tasks", key="id", max_items=50, limit_arg="limit"),
        ),
        ToolPolicy(
            name="todoist_projects",
            server_tool="projects",
            kind=TOOL_READ,
            description="The owner's Todoist projects (id and name), to file a new task.",
            argument_serializer=ProjectsArgs,
            schema_sha256=PROJECTS_PIN,
            label="Todoist projeleri",
            flow_read=True,
        ),
        ToolPolicy(
            name="todoist_add_task",
            server_tool="add_task",
            kind=TOOL_WRITE,
            description=(
                "Add one task to the owner's Todoist (content, optional description, "
                "project id, natural-language due date such as 'tomorrow 9am', priority "
                "1-4 where 4 is urgent). Needs the owner's approval each time."
            ),
            argument_serializer=AddTaskArgs,
            schema_sha256=ADD_TASK_PIN,
            gate_name="todoist_add_task",
            renderer=render_add_task,
            label="Todoist görevi ekle",
            records_work_log=False,
            draft_arguments=True,
        ),
    ),
)
