"""`GET /api/v1/setup` -- the owner's setup page, `/kurulum` (Phase 23 D10).

Six items in a fixed order: brain, start, voice, the Mac app, Google, the
briefing. Each carries one `reason` of the closed table `REASONS`, which also
gives its state. `next` names the first item the owner has to do something
about; the page shows that one's next step and no other. The words and the
steps are the web UI's (`tr.setup`).

Nothing is checked here that is not checked elsewhere: `ops.preflight` (brain,
Redis, worker, node gateway), `ai_core.brain` (state, month, a local server's
own model list), the gateway's list of usable speech rows and
`nodes.selectors` (what the `nodes.link` probe of `core.probes` reads too, but
with the time the Mac was last seen). No model is called, nothing is written,
and no check's detail text leaves this module: only the codes below, and a time.

What a container cannot see is not claimed: whether the Mac app is installed or
open is judged by its link alone, and the page says so. Google sign-in and the
spoken briefing are later phases; they are never `next`.

Cheap: the checks that wait for another process are bounded
(`PROBE_SECONDS`) and kept for `PROBE_CACHE_SECONDS`. There is no throttle on
purpose: throttles fail closed without Redis, and that is when this page has
something to say.

It lives in the composition root like `config.activity`: it reads several apps
side by side, and no app may import `ops`.
"""

import logging

from django.core.cache import cache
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

logger = logging.getLogger(__name__)

READY = "ready"
MISSING = "missing"
TROUBLE = "trouble"
LATER = "later"

# The web UI has words for each (frontend/src/components/setup/catalog.test.ts
# reads this table).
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
    "voice.server_silent": TROUBLE,
    "voice.model_missing": TROUBLE,
    "mac.ready": READY,
    "mac.not_paired": MISSING,
    "mac.away": TROUBLE,
    "mac.stopped": TROUBLE,
    "google.later": LATER,
    "briefing.later": LATER,
}

# How long one check may wait for another process, and how long its answer is
# kept. The page asks every 30 seconds.
PROBE_SECONDS = 2
PROBE_CACHE_SECONDS = 15
PROBE_CACHE_KEY = "setup:probes"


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
    only for its model list; a cloud row is not asked at all."""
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
    for row in chosen:
        if effective_locality(row) != LOCAL:
            continue
        gap = brain.local_row_gap(row, read_seconds=PROBE_SECONDS)
        if gap:
            return "voice.server_silent" if gap == brain.NO_SERVER else "voice.model_missing"
    return "voice.ready"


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


def probe_reasons():
    """The two answers that need another process. The cache is Redis, which may
    be the very thing that is down: then every request asks again."""
    try:
        kept = cache.get(PROBE_CACHE_KEY)
    except Exception:  # noqa: BLE001 -- any cache backend error
        logger.warning("setup page: the cache does not answer")
        kept = None
    if isinstance(kept, dict) and kept.keys() == {"start", "voice"}:
        return kept
    found = {"start": start_reason(), "voice": voice_reason()}
    try:
        cache.set(PROBE_CACHE_KEY, found, timeout=PROBE_CACHE_SECONDS)
    except Exception:  # noqa: BLE001 -- as above
        logger.warning("setup page: the cache does not store")
    return found


def setup_items(owner):
    probes = probe_reasons()
    mac, last_seen_at = mac_item(owner)
    reasons = {
        "brain": brain_reason(),
        "start": probes["start"],
        "voice": probes["voice"],
        "mac": mac,
        "google": "google.later",
        "briefing": "briefing.later",
    }
    return [
        {
            "id": name,
            "state": REASONS[reason],
            "reason": reason,
            "last_seen_at": last_seen_at if name == "mac" else None,
        }
        for name, reason in reasons.items()
    ]


class SetupView(APIView):
    permission_classes = [IsAuthenticated, IsWebChannel, IsOwner]
    # PersonalAccessTokenAuthentication must precede JWTAuthentication
    # (accounts/authentication.py); a token gets a deliberate 403.
    authentication_classes = [
        PersonalAccessTokenAuthentication,
        *api_settings.DEFAULT_AUTHENTICATION_CLASSES,
    ]

    def get(self, request):
        items = setup_items(request.user)
        todo = [item["id"] for item in items if item["state"] in (MISSING, TROUBLE)]
        response = Response({"items": items, "next": todo[0] if todo else None})
        response["Cache-Control"] = "private, no-store"
        return response
