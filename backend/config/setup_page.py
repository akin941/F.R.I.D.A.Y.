"""`GET /api/v1/setup` -- the owner's setup page, `/kurulum` (Phase 23 D10).

Six items in a fixed order: brain, start, voice, the Mac app, Google, the
briefing. Each carries one `reason` of the closed table `REASONS`, which also
gives its state. `next` names the first item the owner has to do something
about (`next_item`); the page shows that one's next step and no other. The
words and the steps are the web UI's (`tr.setup`).

Nothing is checked here that is not checked elsewhere: `ops.preflight` (brain,
Redis, worker, node gateway), `ai_core.brain` (state, month, a local server's
own model list), the gateway's list of usable speech rows and
`nodes.selectors` (what the `nodes.link` probe of `core.probes` reads too, but
with the time the Mac was last seen). No model is called, nothing is written,
and no check's detail text leaves this module: only the codes below, and a time.

What a container cannot see is not claimed: whether the Mac app is installed or
open is judged by its link alone, and the page says so. What the owner switched
off for `make friday` (`FRIDAY_START_VOICE`, `FRIDAY_START_MAC_APP`) is "off",
not a fault, unless it works all the same; an engaged kill switch is still
named. Google sign-in and the spoken briefing are later phases. None of these is
ever `next`.

Cheap: the checks that wait for another process are bounded
(`PROBE_SECONDS`) and kept for `PROBE_KEEP_SECONDS` in this process's memory,
not in Redis, which may be the very thing that hangs. For the same reason there
is no throttle: throttles fail closed without Redis, and that is when this page
has something to say. `?fresh=1` (the owner pressed "Yeniden bak") accepts only
an answer younger than `PROBE_FRESH_SECONDS`.

It lives in the composition root like `config.activity`: it reads several apps
side by side, and no app may import `ops`.
"""

import time
from threading import Lock

from django.conf import settings
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.settings import api_settings
from rest_framework.views import APIView

from accounts.authentication import PersonalAccessTokenAuthentication
from ai_core import brain
from ai_core.gateway import InferenceGateway
from ai_core.models import ModelProvider
from ai_core.routing import LOCAL, effective_locality
from core.permissions import IsOwner, IsWebChannel
from nodes.models import Node
from nodes.selectors import node_presence_page
from ops import preflight
from voice.services import PURPOSE_STT, PURPOSE_TTS

READY = "ready"
MISSING = "missing"
TROUBLE = "trouble"
OFF = "off"
LATER = "later"

# The web UI has words for each (frontend/src/components/setup/catalog.test.ts
# reads this table). One exception: "mac.stopped" is OFF when the owner also
# switched the app off (`setup_items`).
REASONS = {
    "brain.ready": READY,
    "brain.missing": MISSING,
    "brain.local_only": MISSING,
    "brain.other": MISSING,
    "brain.restricted": TROUBLE,
    "brain.limit_spent": TROUBLE,
    "brain.partly": TROUBLE,
    "start.ready": READY,
    "start.background_down": TROUBLE,
    "start.gateway_down": TROUBLE,
    "voice.ready": READY,
    "voice.missing": MISSING,
    "voice.cloud": READY,
    "voice.server_silent": TROUBLE,
    "voice.key_refused": TROUBLE,
    "voice.model_missing": TROUBLE,
    "voice.unconfirmed": TROUBLE,
    "voice.off": OFF,
    "mac.ready": READY,
    "mac.not_paired": MISSING,
    "mac.away": TROUBLE,
    "mac.stopped": TROUBLE,
    "mac.off": OFF,
    "google.later": LATER,
    "briefing.later": LATER,
}

# Friday works without these.
OPTIONAL = ("voice", "mac")
# The values that switch a part off, as deploy/host/friday_start.py reads them.
OFF_VALUES = ("false", "0", "no", "off")

# How long one check may wait for another process, and how long its answer is
# kept. The page asks every 30 seconds.
PROBE_SECONDS = 2
PROBE_KEEP_SECONDS = 15
PROBE_FRESH_SECONDS = 2


def brain_reason():
    without_brain = {
        brain.NOT_CONNECTED: "brain.missing",
        brain.LOCAL_ONLY: "brain.local_only",
        brain.OTHER: "brain.other",
        brain.RESTRICTED: "brain.restricted",
    }
    state = brain.state()
    if state in without_brain:
        return without_brain[state]
    month = brain.month()
    if month is not None and month.exhausted:
        return "brain.limit_spent"
    return "brain.ready" if _passed(preflight.check_brain()) else "brain.partly"


def _passed(rows):
    return all(row.status == preflight.PASS for row in rows)


def _failed(rows):
    """A check that is not configured here only warns; that is no fault."""
    return any(row.status == preflight.FAIL for row in rows)


def start_reason():
    """The page itself shows that the web UI, the server and the database run.
    Without Redis the worker cannot answer either, so it is not asked."""
    with preflight.time_limit(PROBE_SECONDS):
        if _failed(preflight.check_redis()) or _failed(preflight.check_celery()):
            return "start.background_down"
        if _failed(preflight.check_node_gateway()):
            return "start.gateway_down"
    return "start.ready"


def voice_reason():
    """The rows a voice turn would use first. A local speech server is asked
    only for its model list, and only a list that names the model is "ready";
    a cloud row is not asked at all."""
    troubles = {
        brain.SILENT: "voice.server_silent",
        brain.REFUSED: "voice.key_refused",
        brain.NOT_LISTED: "voice.model_missing",
        brain.UNCLEAR: "voice.unconfirmed",
    }
    gateway = InferenceGateway()
    chosen = []
    for purpose, capability in (
        (PURPOSE_STT, ModelProvider.Capability.STT),
        (PURPOSE_TTS, ModelProvider.Capability.TTS),
    ):
        rows = [
            row
            for row in gateway.eligible_providers(purpose=purpose, capability=capability)
            if row.provider_type != ModelProvider.ProviderType.FAKE
        ]
        if not rows:
            return "voice.missing"
        chosen.append(rows[0])
    local = [row for row in chosen if effective_locality(row) == LOCAL]
    for row in local:
        answer = brain.local_row_answer(row, seconds=PROBE_SECONDS)
        if answer != brain.LISTED:
            return troubles[answer]
    return "voice.ready" if len(local) == len(chosen) else "voice.cloud"


def mac_item(owner):
    """`(reason, last seen)` from the owner's own Macs, a connected one first."""
    entries, _ = node_presence_page(owner)
    mac = next((entry for entry in entries if entry["platform"] == Node.Platform.MACOS), None)
    if mac is None:
        return "mac.not_paired", None
    if mac["status"] == "kill_switch":
        return "mac.stopped", None
    if mac["online"]:
        return "mac.ready", None
    return "mac.away", mac["last_heartbeat_at"]


class Probes:
    """The last answers of the two checks that need another process. One
    request asks at a time; those that waited for it take its answer."""

    def __init__(self):
        self._lock = Lock()
        self.clear()

    def clear(self):
        self._found = None
        self._at = 0.0

    def reasons(self, max_age):
        with self._lock:
            if self._found is None or time.monotonic() - self._at >= max_age:
                self._found = {"start": start_reason(), "voice": voice_reason()}
                self._at = time.monotonic()
            return dict(self._found)


probes = Probes()


def _switched_off(value):
    return value.strip().lower() in OFF_VALUES


def setup_items(owner, *, fresh=False):
    found = probes.reasons(PROBE_FRESH_SECONDS if fresh else PROBE_KEEP_SECONDS)
    mac, last_seen_at = mac_item(owner)
    reasons = {
        "brain": brain_reason(),
        "start": found["start"],
        "voice": found["voice"],
        "mac": mac,
        "google": "google.later",
        "briefing": "briefing.later",
    }
    states = {name: REASONS[reason] for name, reason in reasons.items()}
    for name, switch in (
        ("voice", settings.FRIDAY_START_VOICE),
        ("mac", settings.FRIDAY_START_MAC_APP),
    ):
        if _switched_off(switch) and states[name] != READY:
            states[name] = OFF
            # An engaged kill switch stops every node, not only this app: it
            # stays named, though nothing has to be done about it here.
            if reasons[name] != "mac.stopped":
                reasons[name] = f"{name}.off"
    return [
        {
            "id": name,
            "state": states[name],
            "reason": reason,
            "last_seen_at": last_seen_at if reason == "mac.away" else None,
        }
        for name, reason in reasons.items()
    ]


def next_item(items):
    """What Friday needs comes before what it can do without, and in each a
    fault before something not set up yet."""
    todo = [item for item in items if item["state"] in (MISSING, TROUBLE)]
    todo.sort(key=lambda item: (item["id"] in OPTIONAL, item["state"] == MISSING))
    return todo[0]["id"] if todo else None


class SetupView(APIView):
    permission_classes = [IsAuthenticated, IsWebChannel, IsOwner]
    # PersonalAccessTokenAuthentication must precede JWTAuthentication
    # (accounts/authentication.py); a token gets a deliberate 403.
    authentication_classes = [
        PersonalAccessTokenAuthentication,
        *api_settings.DEFAULT_AUTHENTICATION_CLASSES,
    ]

    def get(self, request):
        items = setup_items(request.user, fresh=request.query_params.get("fresh") == "1")
        response = Response({"items": items, "next": next_item(items)})
        response["Cache-Control"] = "private, no-store"
        return response
