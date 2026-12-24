"""The kernel's registration point for module-pack wake routes (Phase 7b
brief D2, ADR-027 decision 2), mirroring `ops.extensions`.

`assistant` never imports a module pack (import-linter: kernel apps must not
import the module packs). A pack registers its routes from its
`AppConfig.ready()`; `assistant.wake_routes.route_voice_turn` tries them, in
registration order, after every kernel route (phrase routes, `tool.*`
aliases, `home.control`) and before the `skill.*` aliases. With no pack
installed the registry is empty and nothing changes.

A pack route is narrower than a kernel route, and `register_wake_route`
refuses (`ImproperlyConfigured`, so a bad pack refuses to boot) anything
else:

- `pack` is a lowercase app label, not a kernel namespace (`tool`, `skill`,
  or the first segment of a kernel route); the route's name is
  `<pack>.<name>`, well-formed, and neither a kernel route's nor an already
  registered route's;
- its effect is `read` or `proposal` and it declares **no** extra effect
  (`direct_home` stays `home.control`'s alone, ADR-018);
- it is matched by code and has no phrase (it can never clash with or
  shadow a kernel phrase or an owner alias);
- `handoff_pages` are shell paths (`/[a-z][a-z0-9-]{0,31}`) and
  `handoff_labels` Friday-authored labels (1..40 characters, no control or
  format character); a route declares both or neither.

Then `validate_routes` re-runs over the kernel table and every registered
route. A route's results are checked again on every turn (`_finish`): a
pack route may only answer `chat` or a valid `handoff`.
"""

import re

from django.core.exceptions import ImproperlyConfigured

_REGISTRY: dict = {}
_PACK_LABEL = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_RESERVED_NAMESPACES = frozenset({"tool", "skill"})


def _refuse(message):
    raise ImproperlyConfigured(f"pack wake route refused: {message}")


def _check(route, pack):
    from assistant.services import HANDOFF_PAGE, handoff_label_ok
    from assistant.wake_routes import (
        _ROUTE_NAME,
        ALLOWED_EFFECTS,
        CODE_ROUTES,
        ROUTES,
        WakeRoute,
    )

    if not isinstance(pack, str) or not _PACK_LABEL.match(pack):
        _refuse(f"pack label {pack!r} is not a lowercase app label")
    kernel_names = {kernel.name for kernel in (*ROUTES, *CODE_ROUTES)}
    reserved = _RESERVED_NAMESPACES | {name.split(".", 1)[0] for name in kernel_names}
    if pack in reserved:
        _refuse(f"pack label {pack!r} is a kernel route namespace")
    if not isinstance(route, WakeRoute):
        _refuse(f"{route!r} is not a WakeRoute")
    name = route.name
    if not isinstance(name, str) or not _ROUTE_NAME.match(name):
        _refuse(f"route name {name!r} is malformed")
    if not name.startswith(f"{pack}."):
        _refuse(f"route name {name!r} does not start with {pack + '.'!r}")
    if name in kernel_names:
        _refuse(f"route name {name!r} is a kernel route")
    if name in _REGISTRY:
        _refuse(f"route name {name!r} is already registered")
    if route.effect not in ALLOWED_EFFECTS:
        _refuse(f"{name} has effect {route.effect!r}; only read or proposal")
    if tuple(route.extra_effects or ()):
        _refuse(f"{name} declares extra effects; a pack route never may")
    if not route.matched_by_code or route.default_phrases:
        _refuse(f"{name} must be matched by code and take no phrase")
    if not callable(route.handler):
        _refuse(f"{name} has no handler")
    pages, labels = route.handoff_pages, route.handoff_labels
    if not isinstance(pages, tuple) or not isinstance(labels, tuple):
        _refuse(f"{name} handoff pages and labels must be tuples")
    if bool(pages) != bool(labels):
        _refuse(f"{name} must declare both handoff pages and labels, or neither")
    for page in pages:
        if not isinstance(page, str) or not HANDOFF_PAGE.match(page):
            _refuse(f"{name} handoff page {page!r} is not a shell path")
    for label in labels:
        if not handoff_label_ok(label):
            _refuse(f"{name} handoff label {label!r} is not a 1..40 character label")


def register_wake_route(route, *, pack: str) -> None:
    """Register one pack wake route (from the pack's `AppConfig.ready()`)."""
    from assistant.wake_routes import CODE_ROUTES, ROUTES, validate_routes

    _check(route, pack)
    validate_routes((*ROUTES, *CODE_ROUTES, *_REGISTRY.values(), route))
    _REGISTRY[route.name] = route


def unregister_wake_route(name: str) -> None:
    """Remove a registered route (tests)."""
    _REGISTRY.pop(name, None)


def registered_wake_routes():
    """`[route, ...]` in registration order."""
    return list(_REGISTRY.values())


def get_wake_route(name):
    """The registered pack route of that name, or None."""
    return _REGISTRY.get(name)


def registered_handoff_ok(payload) -> bool:
    """The chat view's check before building the SSE card: the payload is
    the closed `handoff` payload of a route registered right now."""
    from assistant.services import validate_handoff_payload

    name = payload.get("route") if isinstance(payload, dict) else None
    route = get_wake_route(name) if isinstance(name, str) else None
    return validate_handoff_payload(payload, route=route)
