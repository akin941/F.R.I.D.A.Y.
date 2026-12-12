"""Database router for the reservation alias (Phase 19 D4, ADR-023).

`settings.AI_RESERVATION_DB_ALIAS` (default `ai_reservations`) is a second
connection to the SAME database as `default` (config/settings/base.py
`with_reservation_alias`). The router:

- never migrates on it (`allow_migrate` False): the schema belongs to
  `default`, and the alias is only another door into it;
- lets a row read or written through the alias relate to rows on `default`
  (`allow_relation` True between the two), so a caller may link its own
  row (e.g. `assistant.Message.model_usage`) to the attempt row the gateway
  committed on the alias;
- routes no ordinary read or write (`db_for_read` / `db_for_write` return
  None): only `ai_core.reservations` uses the alias, always explicitly.
"""

from django.conf import settings

_DEFAULT = "default"


def _alias():
    return getattr(settings, "AI_RESERVATION_DB_ALIAS", "") or _DEFAULT


def _reservation_aliases():
    """Every alias that is a copy of `default`: the configured one and the
    built-in name (test settings point the setting back at `default` while
    `DATABASES["ai_reservations"]` still exists)."""
    names = {"ai_reservations", _alias()}
    names.discard(_DEFAULT)
    return names


class ReservationRouter:
    def db_for_read(self, model, **hints):
        return None

    def db_for_write(self, model, **hints):
        return None

    def allow_relation(self, obj1, obj2, **hints):
        same_database = {_DEFAULT} | _reservation_aliases()
        if obj1._state.db in same_database and obj2._state.db in same_database:
            return True
        return None

    def allow_migrate(self, db, app_label, model_name=None, **hints):
        if db in _reservation_aliases():
            return False
        return None
