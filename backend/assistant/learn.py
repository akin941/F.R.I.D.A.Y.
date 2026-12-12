"""`/öğren <url> [<url> <url>]` in chat (Phase 18 D4, ADR-022 decision 3).

The owner names one to three pages in a typed web message; Friday reads
each through `web_fetch` and hands the extracted text to
`skills.ports.start_learn`, which builds a **pending** knowledge skill in
the background. The turn's reply is always a Friday template -- this turn
makes **no chat completion** (no `router.intent` call either), so the up to
40 000 characters of each page never enter a chat prompt.

- Web turns only: a voice turn or a channel turn answers "Bunu web'den
  yaz." and reads nothing.
- Each URL must come verbatim from this message -- ADR-021 decision 5 rule
  (a) only: the read's `ToolCallContext` carries the message as
  `source_text` and **no** conversation id, so a link a page or a search
  result listed earlier (rule (b)) is never admitted, and nothing is
  recorded as "seen" either.
- The read goes through `tools.registry.run_read_tool` (binding, rate
  limit, SSRF guard, `connector.read` audit unchanged) with the learn
  opt-in `result_max_chars` (`SKILLS_LEARN_SOURCE_MAX_CHARS`). Only the
  structured result's extracted `text` field is taken: no title, no links,
  no JSON, and never a `render_connector_block`.
- With the `web` binding off the reply says where to enable it; a `/öğren`
  with no URL points to "Dosyadan öğren" on `/skills`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from django.conf import settings

from core.channels import CHANNEL_WEB
from core.owner_web import OwnerWebRequired, require_owner_web

LEARN_ROUTE = "skills.learn"
LEARN_TOOL = "web_fetch"
MAX_URLS = 3
URL_MAX_CHARS = 2000

_PREFIX = re.compile(r"^\s*/(?:öğren|ogren|learn)(?=\s|$)", re.IGNORECASE)

REPLY_STARTED = "Okudum; beceri taslağı hazır olunca /skills'te onayına sunacağım."
REPLY_WEB_ONLY = "Bunu web'den yaz."
REPLY_NO_URL = (
    "Bir sayfadan öğrenmem için adresini yaz: /öğren https://… (en fazla üç adres). "
    "Bir .md ya da .txt dosyasından öğrenmek için: /skills sayfasında “Dosyadan öğren”."
)
REPLY_TOO_MANY = "En fazla üç adresten öğrenebilirim; adresleri azaltıp yeniden yaz."
REPLY_NOT_A_URL = "Bunlar okunabilir web adresleri değil. Örnek: /öğren https://ornek.com/sayfa"
REPLY_OWNER_ONLY = "Bu çalışma alanında yalnızca sahibi Friday'e bir şey öğretebilir."
REPLY_DAILY_CAP = "Bugünlük öğrenme sınırına ulaştın; yarın yeniden dene."
REPLY_WEB_OFF = (
    "Web okuma kapalı. Açmak için Bağlantılar sayfasında (/connectors) "
    "“web” bağlantısını etkinleştir."
)
REPLY_REDIRECT = (
    "Bu adres başka bir adrese yönlendiriyor; o adresi /öğren ile kendin yazarsan okurum."
)
REPLY_EMPTY = "Bu sayfada okunacak metin bulamadım."
REPLY_READ_FAILED = "Sayfayı okuyamadım ({code}). Biraz sonra yeniden dene."
REPLY_START_FAILED = "Öğrenmeyi başlatamadım ({code})."


@dataclass
class LearnTurn:
    """The outcome of one `/öğren` turn: Friday's fixed reply, a closed
    outcome token, and the reads' bookkeeping (tool, source, size,
    truncation -- never content) for `Message.connector_reads`."""

    reply: str
    outcome: str
    reads: list = field(default_factory=list)
    job_id: str = ""

    @property
    def intent_payload(self):
        payload = {"tool_name": LEARN_TOOL, "outcome": self.outcome, "learn": True}
        if self.job_id:
            payload["learn_job"] = self.job_id
        return payload


def split_learn_prefix(content):
    """`/öğren rest` (alias `/learn`, `/ogren`) -> (True, rest); anything
    else -> (False, content)."""
    match = _PREFIX.match(content or "")
    if not match:
        return False, content
    return True, content[match.end() :].strip()


def _urls(rest):
    """The URL tokens of the command (whitespace-separated, as typed).
    A token without a scheme is read as `https://`. Returns `(typed,
    url)` pairs."""
    pairs = []
    for token in (rest or "").split():
        typed = token.strip()
        url = typed if re.match(r"^https?://", typed, re.IGNORECASE) else f"https://{typed}"
        pairs.append((typed, url))
    return pairs


def _web_fetch_spec(workspace, channel, context):
    from tools.registry import list_read_tools

    return next(
        (
            spec
            for spec in list_read_tools(workspace=workspace, channel=channel, context=context)
            if spec.name == LEARN_TOOL
        ),
        None,
    )


def run_learn_turn(conversation, *, actor, content, rest, channel, input_mode, message_id=""):
    """Run one `/öğren` turn. Never raises for a refusal: every outcome is a
    Friday template (`LearnTurn.reply`)."""
    from assistant.models import Message
    from skills import ports
    from tools.registry import ReadToolError, ToolCallContext, run_read_tool

    if channel != CHANNEL_WEB or input_mode == Message.InputMode.VOICE:
        return LearnTurn(reply=REPLY_WEB_ONLY, outcome="web_only")
    pairs = _urls(rest)
    if not pairs:
        return LearnTurn(reply=REPLY_NO_URL, outcome="no_url")
    if len(pairs) > MAX_URLS:
        return LearnTurn(reply=REPLY_TOO_MANY, outcome="too_many_urls")
    if any(len(url) > URL_MAX_CHARS for _, url in pairs):
        return LearnTurn(reply=REPLY_NOT_A_URL, outcome="invalid_arguments")
    workspace = conversation.workspace
    try:
        require_owner_web(actor=actor, workspace=workspace, channel=channel)
    except OwnerWebRequired:
        return LearnTurn(reply=REPLY_OWNER_ONLY, outcome="owner_required")
    if not ports.learn_allowed(workspace):
        return LearnTurn(reply=REPLY_DAILY_CAP, outcome="daily_cap")
    # Rule (a) only: the owner's own message is the provenance; no
    # conversation id, so no URL "seen" in this conversation is admitted
    # and nothing is recorded as seen.
    context = ToolCallContext(
        source_text=content,
        input_mode=input_mode,
        message_id=str(message_id or ""),
        result_max_chars=int(settings.SKILLS_LEARN_SOURCE_MAX_CHARS),
    )
    spec = _web_fetch_spec(workspace, channel, context)
    if spec is None:
        return LearnTurn(reply=REPLY_WEB_OFF, outcome="not_available")
    sources, reads = [], []
    for typed, url in pairs:
        try:
            result = run_read_tool(
                spec,
                workspace=workspace,
                actor=actor,
                args={"url": url},
                channel=channel,
                context=context,
            )
        except ReadToolError as exc:
            if getattr(exc, "reply", ""):
                return LearnTurn(reply=exc.reply, outcome=exc.code, reads=reads)
            if exc.code == "invalid_arguments":
                return LearnTurn(reply=REPLY_NOT_A_URL, outcome=exc.code, reads=reads)
            return LearnTurn(
                reply=REPLY_READ_FAILED.format(code=exc.code), outcome=exc.code, reads=reads
            )
        structured = result.structured if isinstance(result.structured, dict) else {}
        reads.append(
            {
                "tool": spec.name,
                "source": spec.source,
                "data_class": spec.data_class,
                "size": int(result.size or 0),
                "truncated": bool(result.truncated),
                "mode": "learn",
            }
        )
        if structured.get("redirected_to"):
            return LearnTurn(reply=REPLY_REDIRECT, outcome="redirected", reads=reads)
        # Only the extracted text -- no title, no links, no JSON.
        text = structured.get("text")
        if not isinstance(text, str) or not text.strip():
            return LearnTurn(reply=REPLY_EMPTY, outcome="empty", reads=reads)
        sources.append(
            {
                "label": typed,
                "url": typed,
                "text": text,
                "sha256": ports.text_sha256(text),
                "truncated": bool(structured.get("truncated")),
            }
        )
    try:
        job = ports.start_learn(
            workspace=workspace,
            actor=actor,
            channel=channel,
            sources=sources,
            kind="web",
        )
    except ports.LearnRefused as exc:
        if exc.code == "daily_cap":
            return LearnTurn(reply=REPLY_DAILY_CAP, outcome=exc.code, reads=reads)
        return LearnTurn(
            reply=REPLY_START_FAILED.format(code=exc.code), outcome=exc.code, reads=reads
        )
    return LearnTurn(reply=REPLY_STARTED, outcome="started", reads=reads, job_id=str(job.pk))
