"""The `nodes.came_online` event kind (Phase 18 D5, `core.events`).

Emitted by `nodes.presence.record_hello` -- a new node session, i.e. the
gateway accepted the node's `hello` -- inside the transaction of its row
update. Subject: the node id; no attrs -- never the versions the node
reported. **Online only in v1**: "went offline" has no emit point (offline
is the expiry of the 45 s presence key, `nodes.bus`) and stays deferred.

The subject candidates are the actor's own nodes in the workspace
(`nodes.selectors.nodes_for`'s rule: `for_actor()` and `owner=actor`;
not imported, `nodes.selectors` imports `nodes.presence`), labelled with the
owner-set node name (Phase 13 D3 relabel) through `core.probes.safe_label`.
"""

import uuid

from core import events, probes
from nodes.models import Node

CAME_ONLINE = "nodes.came_online"


def _uuid(value):
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError):
        return None


def _own_nodes(workspace, actor):
    return Node.objects.for_actor(actor, workspace=workspace).filter(owner=actor)


def subjects(workspace, actor):
    rows = (
        _own_nodes(workspace, actor)
        .order_by("name", "id")
        .values_list("id", "name")[: events.MAX_SUBJECTS]
    )
    return [(str(pk), probes.safe_label(name, "Mac", prefix="Cihaz: ")) for pk, name in rows]


def validate(workspace, actor, subject):
    pk = _uuid(subject)
    if pk is None:
        return False
    return _own_nodes(workspace, actor).filter(pk=pk).exists()


KIND = events.EventKind(
    name=CAME_ONLINE,
    owner_app="nodes",
    subjects=subjects,
    validate=validate,
)


def emit_came_online(node):
    events.emit(CAME_ONLINE, workspace_id=node.workspace_id, subject=node.pk)


def register():
    events.register_kind(KIND)
