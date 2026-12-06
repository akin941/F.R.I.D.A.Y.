# Phase 19 branch 1b — test-database spike (reservation alias, MIRROR)

Run 2026-12-06 on branch `feat/p19-budget-reservations`, before the
reservation code was relied on, as the brief's D4 "Before 1b merges"
prerequisite. Environment: Django **5.2.17** and pytest-django **4.12.0**
(`backend/uv.lock`), Postgres from the Compose stack (`localhost:5433`),
`DJANGO_TEST_DATABASE_NAME=test_friday_p19br`, `TMPDIR=/tmp`.

Wiring under test (as landed):

- `config/settings/base.py` builds `DATABASES["ai_reservations"]` from
  `DATABASES["default"]` (`with_reservation_alias`): same NAME/USER/HOST/
  PORT/OPTIONS, `AUTOCOMMIT=True`, `ATOMIC_REQUESTS=False`, CONN_MAX_AGE as
  `default`, and `TEST = {"MIRROR": "default"}` (the default's `TEST.NAME`
  is not copied). `prod.py` and `eval.py` rebuild it after they redefine
  `default` (the eval database must never get a live-DB alias).
- `ai_core.db_router.ReservationRouter`: `allow_migrate` False on the alias,
  `allow_relation` True between `default` and the alias, no read/write
  routing.
- `config/settings/test.py`: `AI_RESERVATION_DB_ALIAS = "default"` for
  ordinary tests; the dedicated tests set it back to `ai_reservations` with
  `pytest.mark.django_db(transaction=True, databases=["default",
  "ai_reservations"])`.
- `backend/conftest.py`: a `django_db_setup` wrapper whose teardown runs
  before pytest-django's own (see 4).

A temporary spike module (`ai_core/tests/test_spike_mirror.py`, deleted
after the run; its checks now live in `ai_core/tests/test_reservations_db.py`
and `test_budget_ceilings.py`) ran four `transaction=True` tests with both
aliases.

## Results

1. **MIRROR resolves to the one test database; no second database is
   created.** Both aliases reported `NAME = test_friday_p19br`; the
   `pg_database` listing during the run contained `test_friday_p19br` and
   no `test_test_friday_p19br`/alias-named database. The two aliases are two
   real connections (different `pg_backend_pid()`), both on
   `current_database() = test_friday_p19br`.
2. **Cross-connection visibility.** A row created through
   `ModelUsage.objects.using("ai_reservations")` was immediately visible
   through `default`, and vice versa (both autocommit in a
   `transaction=True` test).
3. **`transaction=True` cleanup.** The next test saw `ModelUsage` empty on
   both aliases: the flush on `default` (Django excludes mirrors from the
   flush, `_databases_names(include_mirrors=False)`) cleans the shared
   database. Django's `TransactionTestCase._post_teardown` also closes every
   initialized connection of the **main thread** after each such test.
4. **Teardown `DROP DATABASE`.** Main-thread alias connections are already
   closed by (3), so teardown succeeds without help. A connection opened in
   a **worker thread** and left open (the concurrency test's situation)
   broke it: pytest-django warned `Error when trying to teardown test
   databases: OperationalError('database "test_friday_p19br" is being
   accessed by other users ... 1 other session')` and the database was left
   behind. `connections.close_all()` in the main thread cannot reach another
   thread's connection, so the session finalizer (`backend/conftest.py`
   `django_db_setup` wrapper) first runs `pg_terminate_backend` on every
   other backend of the test database, then `connections.close_all()`.
   With it, the same leaking run tore down cleanly (no warning) and the
   database was dropped (verified by a later run's listing). The dedicated
   tests also close their threads' connections themselves.
5. **`--reuse-db`.** The repo does not use it (no Makefile/CI flag), but
   it works with the wiring: a second `--reuse-db` run reused
   `test_friday_p19br` (2.9 s vs 12 s), the mirror pointed at it, and
   nothing was dropped (keepdb).
6. **Two parallel worktree runs.** `DJANGO_TEST_DATABASE_NAME=
   test_friday_p19br` and `=test_friday_p19br_b` were started together
   (thread-leak test on): each run's listing showed both databases (they
   overlapped), each alias mirrored its own run's database, both passed
   4/4, both tore down without a warning, and neither database remained
   afterwards.

## Consequences for the implementation

- Ordinary tests never touch `ai_reservations` (the override); pytest-django
  would refuse the query anyway ("Database queries to 'ai_reservations' are
  not allowed") unless the test lists the alias.
- The finalizer's `pg_terminate_backend` only targets the run's own test
  database (`datname = current_database()`), so parallel runs under other
  names are unaffected.
- No `--keepdb`/`--reuse-db` change is needed.
