"""Knowledge skills from a page or a file -- the `/öğren` learn job (Phase 18
D4, ADR-022 decision 3).

**Input.** One `SkillLearnJob`, started by `skills.ports.start_learn`: the
extracted text of one to three pages the owner typed in a `/öğren` chat
message (fetched by `assistant` through `web_fetch`, rule (a) only), or of
one `.md`/`.txt` file uploaded on `/skills`. Third-party text, always.

**References are deterministic.** The text is split at headings into at
most `MAX_CHUNKS` chunks of at most `CHUNK_MAX_CHARS` characters
(`references/part-NN.md`), verbatim -- never model-written. A chunk never
mixes two sources; text past the last chunk is not kept (`truncated`).

**One gateway call**, purpose `skills.learn` (the shared `skills` budget
plus `skills_learn_daily`), inside `unattended_run(allowed_purposes=
{"skills.learn"})` with a `DenialRecorder`. It sees at most
`MODEL_INPUT_MAX_CHARS` of the text **fenced as untrusted** (no raw `<` or
`>` survives inside the fence) and the reference list, and answers strict
JSON `{"name", "description", "index"}`: the index body (at most
`INDEX_MAX_CHARS`) says when to use the skill and which reference covers
what. Friday renders SKILL.md with informational metadata (`friday-kind:
knowledge`, `friday-source`, the source label) -- trust never comes from it:
the skill's `origin=learn` makes every reference untrusted data forever.

**Proposal, never more.** Parser + scanner (the third-party rules for the
references, the full dangerous set for SKILL.md) + `ports.propose_version(
proposed_by=learn)` -> one `pending` version of a **new** skill (a taken
name gets a `-2`... suffix). The owner approves it on `/skills`; nothing
here approves, activates or uses anything. The provenance keeps each
source's display URL or file name, fetch time and the extracted text's
sha256, the job id, the `ModelUsage` id and `untrusted_references` (every
reference path). The job's source text is deleted when the job ends.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from ai_core.exceptions import BudgetExceeded, GatewayError
from ai_core.gateway import InferenceGateway
from ai_core.models import PromptTemplate
from audit.unattended import DenialRecorder
from core import probes
from core.unattended import UnattendedDenied, unattended_run, unattended_step
from skills import ports
from skills.models import InstructionSkill, InstructionSkillVersion, SkillLearnJob
from skills.skill_md import MAX_DESCRIPTION_CHARS, MAX_REFERENCES, NAME_RE, render_skill_md

logger = logging.getLogger(__name__)

PURPOSE = "skills.learn"
PROMPT_NAME = "friday_skills_learn"
AUDIT_SOURCE = "skills.learn"
ALLOWED_PURPOSES = frozenset({PURPOSE})

CHUNK_MAX_CHARS = 6000
MAX_CHUNKS = MAX_REFERENCES
MODEL_INPUT_MAX_CHARS = 24000
INDEX_MAX_CHARS = 3000
LABEL_MAX_CHARS = 200
REFERENCE_PREFIX = "references/part-"
_NAME_SUFFIX_TRIES = 20

KIND_METADATA = "friday-kind"
SOURCE_METADATA = "friday-source"
LABEL_METADATA = "friday-source-label"

Outcome = SkillLearnJob.Outcome
Status = SkillLearnJob.Status
ProposedBy = InstructionSkillVersion.ProposedBy
Decision = InstructionSkillVersion.Decision

_HEADING_RE = re.compile(r"^#{1,6}[ \t]", re.MULTILINE)
_ANSWER_KEYS = frozenset({"name", "description", "index"})


class LearnParseError(ValueError):
    pass


@dataclass
class _Result:
    outcome: str = Outcome.FAILED
    reason: str = ""
    version_id: object = None
    usage_id: object = None
    references: int = 0
    truncated: bool = False
    drops: dict = field(default_factory=dict)


# --- references (deterministic, verbatim) ---------------------------------------


def _sections(text):
    """`text` cut at every heading line, in order; joined they are `text`."""
    starts = [match.start() for match in _HEADING_RE.finditer(text)]
    if not starts or starts[0] != 0:
        starts = [0, *starts]
    ends = [*starts[1:], len(text)]
    return [text[a:b] for a, b in zip(starts, ends, strict=True) if b > a]


def _pieces(section):
    """`section` in pieces of at most `CHUNK_MAX_CHARS`, cut at a blank
    line, else a line break, else a space, else hard; joined they are
    `section`."""
    pieces = []
    rest = section
    while len(rest) > CHUNK_MAX_CHARS:
        cut = -1
        for separator in ("\n\n", "\n", " "):
            cut = rest.rfind(separator, 1, CHUNK_MAX_CHARS)
            if cut > 0:
                break
        if cut <= 0:
            cut = CHUNK_MAX_CHARS
        pieces.append(rest[:cut])
        rest = rest[cut:]
    if rest:
        pieces.append(rest)
    return pieces


def chunk_text(text):
    """One source's text as chunks of at most `CHUNK_MAX_CHARS`, split at
    headings (sections packed together while they fit). Verbatim: joined
    they are `text`; whitespace-only chunks are left out."""
    chunks, current = [], ""
    for section in _sections(text):
        for piece in _pieces(section):
            if current and len(current) + len(piece) > CHUNK_MAX_CHARS:
                chunks.append(current)
                current = ""
            current += piece
    if current:
        chunks.append(current)
    return [chunk for chunk in chunks if chunk.strip()]


def build_references(texts):
    """`({"references/part-NN.md": chunk}, truncated)` over the sources in
    order (a chunk never mixes two sources); at most `MAX_CHUNKS` chunks,
    `truncated` when text was left out."""
    chunks, truncated = [], False
    for text in texts:
        for chunk in chunk_text(text):
            if len(chunks) >= MAX_CHUNKS:
                truncated = True
                break
            chunks.append(chunk)
    references = {
        f"{REFERENCE_PREFIX}{index:02d}.md": chunk for index, chunk in enumerate(chunks, 1)
    }
    return references, truncated


# --- the model's input and answer --------------------------------------------------


def _data(value) -> str:
    """JSON for inside a fence: no raw `<` or `>` survives, so the source
    can never close (or open) a block."""
    return json.dumps(value, ensure_ascii=False).replace("<", "\\u003c").replace(">", "\\u003e")


def _first_line(chunk):
    for line in chunk.split("\n"):
        if line.strip():
            return line.strip()[:120]
    return ""


def build_input(job, references):
    """The user message: the first `MODEL_INPUT_MAX_CHARS` of the reference
    text fenced as untrusted data, then the reference list."""
    text = "\n\n".join(references.values())[:MODEL_INPUT_MAX_CHARS]
    sources = [{"label": s.get("label", ""), "kind": job.kind} for s in job.sources or [] if s]
    listing = [
        {"path": path, "chars": len(chunk), "starts_with": _first_line(chunk)}
        for path, chunk in references.items()
    ]
    return (
        "<untrusted_source>\n"
        + _data({"sources": sources, "text": text})
        + "\n</untrusted_source>\n\n<references>\n"
        + _data(listing)
        + "\n</references>"
    )


def parse_answer(raw_text):
    """`{"name", "description", "index"}` (strings) and nothing else."""
    try:
        payload = json.loads(raw_text)
    except (TypeError, ValueError) as exc:
        raise LearnParseError("invalid JSON") from exc
    if not isinstance(payload, dict) or set(payload) != _ANSWER_KEYS:
        raise LearnParseError("unexpected shape")
    if not all(isinstance(payload[key], str) for key in _ANSWER_KEYS):
        raise LearnParseError("strings only")
    return payload["name"], payload["description"], payload["index"]


def _check_answer(name, description, index):
    """`(name, description, index)` cleaned, or a closed drop token."""
    name = name.strip().lower()
    if not NAME_RE.match(name):
        return "invalid_name"
    description = " ".join(description.split())
    if not description or len(description) > MAX_DESCRIPTION_CHARS:
        return "invalid_description"
    index = index.strip()
    if not index:
        return "body_empty"
    if len(index) > INDEX_MAX_CHARS:
        return "index_too_long"
    return name, description, index


def free_name(workspace, name):
    """`name`, or `name-2`, `name-3`, ... -- a name no skill of the
    workspace has (a learned skill is always new). None when none is free."""
    taken = set(InstructionSkill.objects.filter(workspace=workspace).values_list("name", flat=True))
    if name not in taken:
        return name
    for number in range(2, _NAME_SUFFIX_TRIES + 2):
        suffix = f"-{number}"
        candidate = name[: 64 - len(suffix)].rstrip("-") + suffix
        if NAME_RE.match(candidate) and candidate not in taken:
            return candidate
    return None


def source_label(job):
    labels = [s.get("label", "") for s in job.sources or [] if isinstance(s, dict)]
    labels = [label for label in labels if label]
    if not labels:
        return ""
    label = labels[0].replace('"', "'")[:LABEL_MAX_CHARS]
    if len(labels) > 1:
        label = f"{label} +{len(labels) - 1}"
    return label


def render_index(job, name, description, index):
    """The SKILL.md text Friday writes around the model's index. The
    metadata is informational only (trust is `origin=learn`)."""
    metadata = {KIND_METADATA: "knowledge", SOURCE_METADATA: job.kind}
    label = source_label(job)
    if label:
        metadata[LABEL_METADATA] = label
    return render_skill_md({"name": name, "description": description, "metadata": metadata}, index)


def _prompt_version():
    template = (
        PromptTemplate.objects.filter(name=PROMPT_NAME).select_related("active_version").first()
    )
    if template is None or template.active_version_id is None:
        return None
    return template.active_version


def pending_learn_count(workspace):
    return InstructionSkillVersion.objects.filter(
        workspace=workspace, decision=Decision.PENDING, proposed_by=ProposedBy.LEARN
    ).count()


# --- the build ---------------------------------------------------------------------


def _build(job, result):
    """The one `skills.learn` call and its strictly checked application."""
    workspace = job.workspace
    references, truncated = build_references(
        [text for text in job.source_texts or [] if isinstance(text, str)]
    )
    result.references, result.truncated = len(references), truncated
    if not references:
        result.outcome = Outcome.EMPTY
        return
    if pending_learn_count(workspace) >= int(settings.SKILLS_MAX_PENDING_LEARN):
        result.outcome = Outcome.SKIPPED_CAP
        return
    prompt = _prompt_version()
    if prompt is None:
        result.outcome = Outcome.NO_PROMPT
        return
    personal_data = probes.data_class_of(workspace) == probes.DATA_CLASS_PERSONAL
    gateway = InferenceGateway()
    if not gateway.has_eligible_provider(purpose=PURPOSE, personal_data=personal_data):
        result.outcome = Outcome.NO_PROVIDER
        return
    usage_ids = []
    report = {
        "skills_learn": {
            "job_id": str(job.pk),
            "kind": job.kind,
            "sources": len(job.sources or []),
            "references": len(references),
            "truncated": truncated,
        }
    }
    messages = [
        {"role": "system", "content": prompt.content},
        {"role": "user", "content": build_input(job, references)},
    ]
    try:
        answer = gateway.complete(
            PURPOSE,
            messages,
            actor=job.created_by,
            workspace=workspace,
            prompt_version=prompt,
            personal_data=personal_data,
            context_report=report,
            on_usage=lambda usage: usage_ids.append(usage.pk),
        )
    except BudgetExceeded:
        result.usage_id = usage_ids[0] if usage_ids else None
        result.outcome = Outcome.SKIPPED_BUDGET
        return
    except GatewayError as exc:
        result.usage_id = usage_ids[0] if usage_ids else None
        no_provider = getattr(exc, "error_type", "") == "no_provider"
        result.outcome = Outcome.NO_PROVIDER if no_provider else Outcome.GATEWAY_ERROR
        return
    result.usage_id = (usage_ids[0] if usage_ids else None) or getattr(answer.usage, "pk", None)
    try:
        fields = parse_answer(answer.text)
    except LearnParseError:
        result.outcome = Outcome.PARSE_ERROR
        return
    checked = _check_answer(*fields)
    if isinstance(checked, str):
        result.outcome, result.reason = Outcome.DROPPED, checked
        return
    name, description, index = checked
    name = free_name(workspace, name)
    if name is None:
        result.outcome, result.reason = Outcome.DROPPED, "name_taken"
        return
    provenance = {
        "kind": "learn",
        "job": str(job.pk),
        "learn_source": job.kind,
        "sources": list(job.sources or []),
        "usage": str(result.usage_id) if result.usage_id else None,
        "untrusted_references": sorted(references),
        "truncated": truncated,
    }
    try:
        result.version_id = ports.propose_version(
            workspace=workspace,
            text=render_index(job, name, description, index),
            proposed_by=ProposedBy.LEARN,
            provenance=provenance,
            references=references,
            third_party_refs=frozenset(references),
        )
    except ports.SkillProposalRefused as exc:
        if exc.code == "limit":
            result.outcome = Outcome.SKIPPED_CAP
        else:
            result.outcome, result.reason = Outcome.DROPPED, exc.code[:40]
        return
    result.outcome = Outcome.PROPOSED


def build(job_id):
    """Run one queued learn job (`skills.tasks.learn`). Idempotent: a job
    that is not `queued` (already run, or expired by the prune) is left
    alone. The job's source text is deleted when it ends, whatever the
    outcome. Returns the job, or None."""
    claimed = SkillLearnJob.objects.filter(pk=job_id, status=Status.QUEUED).update(
        status=Status.RUNNING, started_at=timezone.now()
    )
    if not claimed:
        return None
    job = SkillLearnJob.objects.select_related("workspace", "created_by").get(pk=job_id)
    recorder = DenialRecorder(workspace=job.workspace, source=AUDIT_SOURCE)
    result = _Result()
    denials = 0
    try:
        with unattended_run(
            str(job.pk), allowed_purposes=ALLOWED_PURPOSES, on_denied=recorder
        ) as context:
            try:
                with unattended_step("learn"):
                    _build(job, result)
            finally:
                denials = len(context.denials)
                recorder.flush()
    except UnattendedDenied:
        result.outcome = Outcome.DENIED
    except Exception as exc:
        logger.warning("Learn job %s failed (%s)", job.pk, exc.__class__.__name__)
        result.outcome = Outcome.FAILED
    finally:
        recorder.flush()
    now = timezone.now()
    with transaction.atomic():
        SkillLearnJob.objects.filter(pk=job.pk).update(
            status=Status.DONE if result.outcome == Outcome.PROPOSED else Status.FAILED,
            outcome=result.outcome,
            reason=result.reason,
            references_count=result.references,
            truncated=result.truncated,
            finished_at=now,
            denials=denials,
            model_usage_id=result.usage_id,
            version_id=result.version_id,
            # The text is deleted when the job ends (D3/D4 retention).
            source_texts=[],
            text_deleted_at=now,
        )
    job.refresh_from_db()
    return job
