"""The experience collector (Phase 18 D3, ADR-022 decision 2).

Every 15 minutes (`assistant.tasks.collect_experience`, no model call) the
collector looks at the owner's personal conversations that have been idle
for `SKILLS_EXPERIENCE_IDLE_MINUTES` and hands each finished multi-step one
to `skills.ports.record_experience` as one bounded record -- `skills` never
reads a chat itself (it may not import `assistant`).

What a record holds, and only that:
- the owner's own messages (role `user`, written by the workspace owner,
  over the web or the CLI), joined, scrubbed with the memory scrubber and
  the workspace's scrub terms, cut to `SKILLS_EXPERIENCE_OWNER_TEXT_MAX_CHARS`;
- a Friday-made step list per owner turn: `Message.intent` and the tool name
  from `Message.intent_payload`; each `Message.connector_reads` entry of the
  turn's reply (tool, source, truncation -- never content); a delegate the
  turn started (status only, from the turn's `agent_delegate`
  `PendingFollowUp`: `assistant` may not import `agents`, and the follow-up
  row is the chat's own record of the child);
- the instruction skills the replies used (`ModelUsage.context_report
  ["skills"]`: name, version, sha256) with the matcher's outcome token
  (`["skills_match"]["outcome"]`);
- the conversation's `personal_data` flag and turn count.

Never an assistant reply, never tool or connector output, never a delegate's
summary: those can carry fenced third-party text.

Skipped, never recorded: a `private` (or `personal_data`, which is always
private too) conversation, one opened over another channel (voice, facade,
low-trust channels), one not created by the workspace owner, a company
workspace's, a voice-only one, and one with fewer than
`SKILLS_EXPERIENCE_MIN_TOOL_TURNS` turns that read, ran a tool or started a
delegate. Marking a conversation private later forgets its source
(`assistant.services.mark_conversation_private` ->
`skills.ports.forget_experience`).
"""

from __future__ import annotations

import logging
from datetime import timedelta

from django.conf import settings
from django.db.models import F, Max, Q
from django.utils import timezone

from assistant.models import Conversation, Message, MessageChannel, PendingFollowUp
from memory.ingestion.scrubber import scrub_text, truncate_scrubbed
from memory.ingestion.services import scrub_terms_for
from skills import ports as skill_ports
from workspaces.models import Workspace

logger = logging.getLogger(__name__)

DELEGATE_TOOL = "agent_delegate"
TOOL_INTENTS = frozenset({Message.Intent.CONNECTOR_READ, Message.Intent.TOOL_REQUEST})
OWNER_CHANNELS = frozenset({MessageChannel.WEB, MessageChannel.CLI})
# At most this many conversations per collector pass, and this many
# messages read per conversation (the newest).
BATCH_SIZE = 200
MAX_MESSAGES = 200
OWNER_TEXT_SEPARATOR = "\n\n"


def _token(value):
    return value if isinstance(value, str) and value else None


def _reply_steps(turn, reply):
    steps = []
    for read in reply.connector_reads or []:
        if not isinstance(read, dict):
            continue
        step = {"turn": turn, "intent": Message.Intent.CONNECTOR_READ}
        if _token(read.get("tool")):
            step["tool"] = read["tool"]
        if _token(read.get("source")):
            step["source"] = read["source"]
        if isinstance(read.get("truncated"), bool):
            step["truncated"] = read["truncated"]
        steps.append(step)
    return steps


def _reply_skills(reply):
    usage = reply.model_usage
    report = getattr(usage, "context_report", None) or {}
    if not isinstance(report, dict):
        return []
    match = report.get("skills_match")
    outcome = match.get("outcome") if isinstance(match, dict) else None
    entries = []
    for entry in report.get("skills") or []:
        if not isinstance(entry, dict) or not _token(entry.get("name")):
            continue
        row = {
            "name": entry["name"],
            "version": entry.get("version"),
            "sha256": entry.get("sha256"),
        }
        if _token(outcome):
            row["match"] = outcome
        entries.append(row)
    return entries


def build_record(conversation, *, owner):
    """The bounded record of one conversation, or None when it does not
    qualify (see the module docstring). Reads only this conversation's own
    rows."""
    messages = list(
        Message.objects.filter(conversation=conversation)
        .select_related("model_usage")
        .order_by("-created_at")[:MAX_MESSAGES]
    )
    messages.reverse()
    delegates = {
        row.source_message_id: row
        for row in PendingFollowUp.objects.filter(
            conversation=conversation, tool_name=DELEGATE_TOOL
        )
    }
    owner_texts, steps, skills_used = [], [], []
    turn = -1
    tool_turns = set()
    typed = False
    for message in messages:
        if message.role == Message.Role.USER:
            if message.created_by_id != owner.pk or message.channel not in OWNER_CHANNELS:
                # Not the owner's own words over the web/CLI: never recorded,
                # and its reply is not attributed to an owner turn.
                turn = None
                continue
            turn = len(owner_texts)
            owner_texts.append(message.content or "")
            if message.input_mode != Message.InputMode.VOICE:
                typed = True
            payload = message.intent_payload if isinstance(message.intent_payload, dict) else {}
            if message.intent:
                step = {"turn": turn, "intent": message.intent}
                if _token(payload.get("tool_name")):
                    step["tool"] = payload["tool_name"]
                steps.append(step)
                if message.intent in TOOL_INTENTS:
                    tool_turns.add(turn)
            followup = delegates.get(message.pk)
            if followup is not None:
                steps.append(
                    {
                        "turn": turn,
                        "delegate": True,
                        "delegate_status": followup.outcome or followup.status,
                    }
                )
                tool_turns.add(turn)
        elif message.role == Message.Role.ASSISTANT and turn is not None and turn >= 0:
            reply_steps = _reply_steps(turn, message)
            if reply_steps:
                steps.extend(reply_steps)
                tool_turns.add(turn)
            for entry in _reply_skills(message):
                if entry not in skills_used:
                    skills_used.append(entry)
    if not typed or len(tool_turns) < int(settings.SKILLS_EXPERIENCE_MIN_TOOL_TURNS):
        return None
    limit = int(settings.SKILLS_EXPERIENCE_OWNER_TEXT_MAX_CHARS)
    scrubbed = scrub_text(
        OWNER_TEXT_SEPARATOR.join(t.strip() for t in owner_texts if t.strip()),
        terms=scrub_terms_for(conversation.workspace),
    )
    return {
        "owner_text": truncate_scrubbed(scrubbed.text, limit),
        "steps": steps,
        "skills_used": skills_used,
        "turn_count": len(owner_texts),
        "personal_data": bool(conversation.personal_data),
    }


def candidates(now):
    """Idle, not private, owner-made web conversations of personal
    workspaces that the collector has not looked at since their last
    message (and whose last message is within the source retention)."""
    idle_before = now - timedelta(minutes=int(settings.SKILLS_EXPERIENCE_IDLE_MINUTES))
    oldest = now - timedelta(days=int(settings.SKILLS_EXPERIENCE_RETENTION_DAYS))
    return (
        Conversation.objects.filter(
            private=False,
            personal_data=False,
            local_only=False,  # already private; said again because this is learned from
            opened_via="",
            workspace__type=Workspace.Type.PERSONAL,
            created_by=F("workspace__owner"),
        )
        .annotate(last_message_at=Max("messages__created_at"))
        .filter(last_message_at__lte=idle_before, last_message_at__gte=oldest)
        .filter(
            Q(experience_recorded_at__isnull=True)
            | Q(experience_recorded_at__lt=F("last_message_at"))
        )
        .select_related("workspace", "workspace__owner")
        .order_by("last_message_at")
    )


def collect(*, now=None):
    """One collector pass. Returns counts. One conversation's failure never
    stops the others (it is looked at again on the next pass)."""
    now = now or timezone.now()
    counts = {"looked": 0, "recorded": 0, "skipped": 0, "failed": 0}
    for conversation in candidates(now)[:BATCH_SIZE]:
        counts["looked"] += 1
        try:
            record = build_record(conversation, owner=conversation.workspace.owner)
            source_id = None
            if record is not None:
                source_id = skill_ports.record_experience(
                    workspace=conversation.workspace,
                    conversation_ref=conversation.pk,
                    **record,
                )
        except Exception as exc:
            logger.warning("Experience collection failed (%s)", exc.__class__.__name__)
            counts["failed"] += 1
            continue
        # Only a still-public conversation is stamped (a concurrent
        # private-mark wins: nothing is recorded after it).
        updated = Conversation.objects.filter(pk=conversation.pk, private=False).update(
            experience_recorded_at=now
        )
        if source_id is not None and not updated:
            skill_ports.forget_experience(
                workspace=conversation.workspace, conversation_ref=conversation.pk
            )
            source_id = None
        counts["recorded" if source_id is not None else "skipped"] += 1
    return counts
