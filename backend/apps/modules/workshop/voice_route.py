"""The Workshop voice route `workshop.design` (Phase 7b brief D4, ADR-027
decision 2): "Friday, bana bir saat mekanizması tasarla" -> a fixed reply,
a `WorkshopDraft` holding the words and an "Atölyede aç" card. It
**proposes only**: no `WorkshopCall`, no gateway call, nothing sent; the
owner's own click on "Gönder" on `/workshop` is the only start.

Registered with the kernel's registration point (`assistant.extensions`)
from `WorkshopConfig.ready()` while WORKSHOP_VOICE_ROUTE is true. The kernel
tries it on voice turns of the workspace owner only (typed turns are never
routed), after every kernel route and before `skill.*` aliases.

**Matcher** (pure; a closed list, no model call, no fuzzy match), over the
normalized utterance (`normalize_utterance`: one leading wake phrase and
trailing fillers stripped) compared with `match_key`:

- (a) a *leading* place word -- `atölyede`, `atölyeye`, `atölye`,
  `workshop ta` / `workshop da` (the normalizer splits `workshop'ta`),
  `in the workshop` -- followed by at least two words, among them a
  make/design verb from a closed list (`yap`, `çiz`, `kur`, `tasarla`,
  `make`, `build`, `design`, ...) or a Workshop object word, so "atölyede
  ne var" or "atölye toplantısını takvime ekle" stay ordinary turns;
- (b) a design verb -- a trailing Turkish `tasarla`, `tasarlar mısın`,
  `tasarlayabilir misin`, `tasarlasana`, `tasarlayalım`, `tasarlayın`, or a
  leading English `design me` / `design a` / `design an` -- only together
  with a word from the closed Workshop object list *of the same language*,
  so "bana bir logo tasarla" stays an ordinary turn.

Object words: a few long Turkish stems (`mekanizma`, `makine`, `tutucu`)
match as word prefixes; every other Turkish stem matches exactly or with
one suffix from a small closed list (so "saati", "kutusu", "dişliler" pass
and "standart", "kutup", "kasaba" do not; "parça" takes no "-lı" adjective
suffix, so "parçalı grafik" stays an ordinary turn); English words match exactly or
with a plural -s / -es ("robotics", "standard", "party" do not).

**Handler** (pure computation plus a couple of indexed queries; the pack's
drill keeps any network, model, task or build-run import out of this
module): a non-personal workspace is a miss (None); the prefill text is
the turn's original words with one leading wake phrase removed, through the
pack's own `clean_instruction`; too long -> a fixed reply, no draft; at
WORKSHOP_MAX_LIVE_DRAFTS live drafts -> a fixed reply, no draft; otherwise
the `handoff` result whose `commit()` creates the draft (run by the kernel
only after the ADR-015 cap kept the route, inside a savepoint).
"""

import re
import uuid

from django.conf import settings

from apps.modules.workshop import drafts
from apps.modules.workshop.builder import WorkshopPromptTooLong, clean_instruction
from apps.modules.workshop.models import WorkshopDraft
from apps.modules.workshop.services import WorkshopError
from assistant.extensions import get_wake_route, register_wake_route, unregister_wake_route
from assistant.models import Message
from assistant.wake_routes import (
    EFFECT_PROPOSAL,
    RouteResult,
    WakeRoute,
    match_key,
    normalize_utterance,
)
from workspaces.models import Workspace

PACK = "workshop"
ROUTE_NAME = "workshop.design"
PAGE = "/workshop"
LABEL = "Atölyede aç"

REPLY = "Atölye için bir taslak hazırladım. Göndermek için Atölye sayfasında Gönder'e bas."
TOO_LONG_REPLY = "Bu istek Atölye için çok uzun."
TOO_MANY_REPLY = "Atölyede bekleyen çok taslak var; önce birkaçını kapat."

# (a) Leading place words (already `match_key` form), each with the number
# of words after it the utterance must still have.
PLACE_PREFIXES = (
    ("atölyede",),
    ("atölyeye",),
    ("atölye",),
    ("workshop", "ta"),
    ("workshop", "da"),
    ("in", "the", "workshop"),
)
PLACE_MIN_FOLLOWING_WORDS = 2

# (b) Design verbs: trailing Turkish forms and leading English forms.
TURKISH_TRAILING_VERBS = (
    ("tasarla",),
    ("tasarlar", "misin"),
    ("tasarlayabilir", "misin"),
    ("tasarlasana",),
    ("tasarlayalim",),
    ("tasarlayin",),
)
ENGLISH_LEADING_VERBS = (
    ("design", "me"),
    ("design", "a"),
    ("design", "an"),
)

# Make/design verbs that, after a leading place word, mark a Workshop
# request (exact `match_key` words).
PLACE_VERBS = frozenset(
    {
        "yap",
        "yapar",
        "yapsana",
        "yapalim",
        "yapin",
        "çiz",
        "çizer",
        "çizsene",
        "kur",
        "kurar",
        "kursana",
        "üret",
        "tasarla",
        "tasarlar",
        "tasarlasana",
        "tasarlayalim",
        "tasarlayin",
        "make",
        "build",
        "design",
    }
)

# The closed Workshop object list. Long Turkish stems match as word
# prefixes ("mekanizması", "makineler", "tutucusu"); the other Turkish
# stems match exactly or with one suffix from TURKISH_SUFFIXES; English
# words match exactly or with a plural -s / -es.
WORKSHOP_PREFIX_STEMS = (
    "mekanizma",
    "makine",
    "tutucu",
)
WORKSHOP_OBJECT_STEMS = (
    "dişli",
    "çark",
    "saat",
    "maket",
    "model",
    "parça",
    "kutu",
    "kasa",
    "robot",
    "araba",
    "köprü",
    "kule",
    "vinç",
    "vinc",
    "stand",
    "raf",
)
WORKSHOP_OBJECT_WORDS = (
    "mechanism",
    "gear",
    "clock",
    "model",
    "part",
    "box",
    "machine",
    "robot",
    "bracket",
    "holder",
    "bridge",
    "tower",
    "crane",
)

# Closed Turkish suffixes (`match_key`-folded: ı -> i): possessive,
# accusative, dative, locative, plural, "-li" and "-ci".
TURKISH_SUFFIXES = (
    "",
    "i",
    "u",
    "ü",
    "si",
    "su",
    "sü",
    "yi",
    "yu",
    "yü",
    "ni",
    "nu",
    "nü",
    "ini",
    "unu",
    "ünü",
    "sini",
    "sunu",
    "sünü",
    "a",
    "e",
    "ya",
    "ye",
    "da",
    "de",
    "ta",
    "te",
    "lar",
    "ler",
    "lari",
    "leri",
    "li",
    "lu",
    "lü",
    "ci",
    "cu",
    "cü",
)

# The "-li" adjective suffixes ("with ..."): stems whose "-li" form is an
# adjective about something else ("parçalı grafik" is a segmented chart,
# not a part) take every other suffix but not these.
ADJECTIVE_SUFFIXES = frozenset({"li", "lu", "lü"})
STEMS_WITHOUT_ADJECTIVE = frozenset({"parça"})

_PREFIX_STEM_KEYS = tuple(match_key(stem) for stem in WORKSHOP_PREFIX_STEMS)
_TURKISH_OBJECT_KEYS = frozenset(
    match_key(stem + suffix)
    for stem in WORKSHOP_OBJECT_STEMS
    for suffix in TURKISH_SUFFIXES
    if not (stem in STEMS_WITHOUT_ADJECTIVE and suffix in ADJECTIVE_SUFFIXES)
)
_WORD_KEYS = frozenset(match_key(word) for word in WORKSHOP_OBJECT_WORDS)
_PLACE_VERB_KEYS = frozenset(match_key(verb) for verb in PLACE_VERBS)
# One leading wake phrase (and the punctuation after it) on the original
# words -- the prefill keeps the owner's casing and punctuation otherwise.
_LEADING_WAKE = re.compile(r"^\s*(?:hey\s+friday|friday)(?![^\W_])[\s,.;:!?\-–—]*", re.IGNORECASE)


def _is_turkish_object(key):
    return key in _TURKISH_OBJECT_KEYS or any(key.startswith(stem) for stem in _PREFIX_STEM_KEYS)


def _is_english_object(key):
    if key in _WORD_KEYS or (key.endswith("s") and key[:-1] in _WORD_KEYS):
        return True
    return key.endswith("es") and key[:-2] in _WORD_KEYS


def _is_object_word(key):
    return _is_turkish_object(key) or _is_english_object(key)


def utterance_keys(text):
    """The normalized utterance as `match_key` words."""
    return [match_key(word) for word in normalize_utterance(text).split()]


def matches(text):
    """True when the utterance is a Workshop design request (D4 (a)/(b))."""
    keys = utterance_keys(text)
    if not keys:
        return False
    for prefix in PLACE_PREFIXES:
        rest = keys[len(prefix) :]
        if tuple(keys[: len(prefix)]) == prefix and len(rest) >= PLACE_MIN_FOLLOWING_WORDS:
            return any(key in _PLACE_VERB_KEYS or _is_object_word(key) for key in rest)
    for verb in TURKISH_TRAILING_VERBS:
        size = len(verb)
        if len(keys) > size and tuple(keys[-size:]) == verb:
            return any(_is_turkish_object(key) for key in keys[:-size])
    for verb in ENGLISH_LEADING_VERBS:
        size = len(verb)
        if len(keys) > size and tuple(keys[:size]) == verb:
            return any(_is_english_object(key) for key in keys[size:])
    return False


def prefill_text(content):
    """The turn's own words with one leading wake phrase removed."""
    return _LEADING_WAKE.sub("", str(content or ""), count=1)


def _source(channel):
    if channel == Message.Channel.NODE_VOICE:
        return WorkshopDraft.Source.NODE_VOICE
    return WorkshopDraft.Source.VOICE


def handle(turn):
    """The route's handler (its matcher too): None on a miss."""
    workspace = turn.workspace
    if getattr(workspace, "type", None) != Workspace.Type.PERSONAL:
        return None
    if not matches(turn.content):
        return None
    try:
        text = clean_instruction(prefill_text(turn.content))
    except WorkshopPromptTooLong:
        return RouteResult(reply_text=TOO_LONG_REPLY)
    except WorkshopError:
        return None
    if drafts.at_cap(workspace, now=turn.now):
        return RouteResult(reply_text=TOO_MANY_REPLY)
    draft_id = uuid.uuid4()
    actor = turn.actor
    source = _source(turn.channel)
    now = turn.now

    def commit():
        drafts.create_draft(
            draft_id=draft_id, workspace=workspace, actor=actor, text=text, source=source, now=now
        )

    return RouteResult(
        intent=Message.Intent.HANDOFF,
        intent_payload={
            "route": ROUTE_NAME,
            "page": PAGE,
            "draft_id": str(draft_id),
            "label": LABEL,
        },
        reply_text=REPLY,
        commit=commit,
    )


ROUTE = WakeRoute(
    name=ROUTE_NAME,
    effect=EFFECT_PROPOSAL,
    default_phrases=(),
    handler=handle,
    matched_by_code=True,
    handoff_pages=(PAGE,),
    handoff_labels=(LABEL,),
)


def sync_registration():
    """Registered iff WORKSHOP_VOICE_ROUTE (called from `ready()`)."""
    enabled = bool(getattr(settings, "WORKSHOP_VOICE_ROUTE", True))
    registered = get_wake_route(ROUTE_NAME) is not None
    if enabled and not registered:
        register_wake_route(ROUTE, pack=PACK)
    elif not enabled and registered:
        unregister_wake_route(ROUTE_NAME)
