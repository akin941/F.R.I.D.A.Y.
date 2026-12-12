"""The kernel's registration point for module-pack preflight checks
(Phase 7 brief D13, ADR-026 decision 1).

`ops` never imports a module pack (import-linter: kernel apps must not import
the module packs). A pack registers its checks from its `AppConfig.ready()`;
`manage.py preflight` runs every registered check after the kernel checks
and prints its rows in the same `CheckResult` format. With no pack installed
the registry is empty, which is fine.

A check is a callable taking no arguments and returning an iterable of
`ops.preflight.CheckResult` rows. A check that raises becomes one `fail` row
under its registered name (`ops.preflight.run_registered_checks`).
"""

_REGISTRY: dict = {}


def register_preflight(name: str, fn) -> None:
    """Register (or replace, by name) one module-pack preflight check."""
    if not isinstance(name, str) or not name:
        raise ValueError("A preflight check needs a non-empty name.")
    if not callable(fn):
        raise TypeError("A preflight check must be callable.")
    _REGISTRY[name] = fn


def unregister_preflight(name: str) -> None:
    """Remove a registered check (tests)."""
    _REGISTRY.pop(name, None)


def registered_preflight():
    """`[(name, fn), ...]` in registration order."""
    return list(_REGISTRY.items())
