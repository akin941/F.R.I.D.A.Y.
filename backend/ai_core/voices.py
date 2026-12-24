"""The TTS voice catalogue's row rules (Phase 19 D8, ADR-023).

speaches picks the Piper voice from the request's MODEL id and ignores its
`voice` field (measured 2026-11-27, docs/runbooks/voice-setup.md), so every
local voice is its own `ModelProvider` row. This module holds the two pure
rules the seed, the 0024 backfill (a frozen copy) and the `voice` app share
(plus `label_for`, the catalogue's display label):

- `parse_extra_voices(value)`: `VOICE_TTS_EXTRA_VOICES`, a comma list of
  `<lang>:<model id>` -> `ExtraVoice(language, model_id, row_name)` with the
  row name `voice-tts-<slug>` (lower-case, `[a-z0-9-]`, at most 100 chars);
  malformed entries are dropped (preflight `voice_catalogue` names them).
- `tts_language_of(model_id)`: the language a Piper-style model id names
  (`...piper-tr_TR-dfki-medium` -> `tr`), else "" (multilingual / unknown:
  offered for every language).

and the two settings readers `voice` and `ops` preflight share (`ops` may
not import `voice`, ADR-002, so they live here, once):

- `languages()`: the languages a voice can be chosen for -- the TTS route
  languages plus the STT language.
- `voice_ids_for(provider_name)`: the closed voice-id list of a TTS row
  (`OPENROUTER_TTS_VOICES` for `openrouter-tts`; [] = the row's one voice).

No database, no network, no business import (settings only).
"""

import re
from dataclasses import dataclass

from django.conf import settings

ROW_PREFIX = "voice-tts-"
_NAME_MAX = 100
# The base local rows `seed_ai_defaults` creates itself: an extra voice
# never takes one of their names.
RESERVED_ROW_NAMES = frozenset({"voice-tts-local", "voice-tts-local-en"})
# The seeded cloud TTS row whose voice ids are a closed settings list
# (`OPENROUTER_TTS_VOICES`); every other row speaks one voice (speaches
# picks the Piper voice by model id), so its only voice id is "" (its own).
OPENROUTER_TTS_ROW = "openrouter-tts"
_LANGUAGE = re.compile(r"^[a-z]{2,3}$")
# A model id is a Hugging Face-style path: letters, digits, `._-/`.
_MODEL_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,99}$")
# Piper voice ids are `<lang>_<REGION>-<name>-<quality>`; the model id may
# carry a repository prefix (`speaches-ai/piper-tr_TR-dfki-medium`).
_PIPER_LOCALE = re.compile(r"(?:^|[/-])([a-z]{2,3})_[A-Z]{2}-")


@dataclass(frozen=True)
class ExtraVoice:
    language: str
    model_id: str
    row_name: str


def tts_language_of(model_id):
    """`tr` for `speaches-ai/piper-tr_TR-dfki-medium`, "" when the model id
    names no Piper locale."""
    match = _PIPER_LOCALE.search(str(model_id or ""))
    return match.group(1) if match else ""


def row_name_for(model_id):
    """`voice-tts-<slug>`: the model id's last path segment, a leading
    `piper-` dropped, lower-cased, every other character a hyphen."""
    slug = re.sub(r"[^a-z0-9]+", "-", label_for(model_id).lower()).strip("-")
    return (ROW_PREFIX + slug)[:_NAME_MAX]


def label_for(model_id):
    """A short display label for a voice row: the model id's last path
    segment without a leading `piper-` (`tr_TR-dfki-medium`)."""
    tail = str(model_id or "").rsplit("/", 1)[-1]
    if tail.lower().startswith("piper-"):
        tail = tail[len("piper-") :]
    return tail[:100]


def parse_extra_voices(value):
    """`(voices, rejected)`: the well-formed `<lang>:<model id>` entries of
    a comma list (or an iterable of entries), first occurrence of each row
    name wins; `rejected` lists the malformed entries (for preflight)."""
    if isinstance(value, str):
        entries = value.split(",")
    else:
        entries = list(value or ())
    voices, rejected, seen = [], [], set()
    for raw in entries:
        entry = str(raw).strip()
        if not entry:
            continue
        language, sep, model_id = entry.partition(":")
        language, model_id = language.strip().lower(), model_id.strip()
        if not sep or not _LANGUAGE.match(language) or not _MODEL_ID.match(model_id):
            rejected.append(entry[:120])
            continue
        name = row_name_for(model_id)
        if name == ROW_PREFIX or name in RESERVED_ROW_NAMES or name in seen:
            rejected.append(entry[:120])
            continue
        seen.add(name)
        voices.append(ExtraVoice(language=language, model_id=model_id, row_name=name))
    return voices, rejected


def languages():
    """The languages a voice can be chosen for: the `VOICE_TTS_ROUTES`
    languages plus `VOICE_STT_LANGUAGE` (the set `/voice/speech` accepts),
    sorted."""
    known = set(getattr(settings, "VOICE_TTS_ROUTES", None) or {})
    stt = getattr(settings, "VOICE_STT_LANGUAGE", "") or ""
    if stt:
        known.add(stt)
    return sorted(known)


def voice_ids_for(provider_name):
    """The closed voice-id list of a TTS row ([] = the row's one voice, "")."""
    if provider_name == OPENROUTER_TTS_ROW:
        return list(getattr(settings, "OPENROUTER_TTS_VOICES", None) or ())
    return []
