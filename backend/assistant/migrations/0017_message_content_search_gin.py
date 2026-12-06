"""Phase 17 D6: the session-search GIN index over `assistant_message.content`.

A functional index on `to_tsvector('simple'::regconfig, content)` --
textually `assistant.search.DOCUMENT_SQL`, which every search query uses, so
the planner can serve the `@@` with it (a test and the
`session_search_index` preflight row run the `EXPLAIN`). Created
`CONCURRENTLY` (no write lock on the message table), which Postgres refuses
inside a transaction: this migration is non-atomic and holds nothing else.
No model state changes -- the index is over an existing column.
"""

from django.db import migrations


class Migration(migrations.Migration):
    atomic = False

    dependencies = [
        ("assistant", "0016_channel_kinds"),
    ]

    operations = [
        migrations.RunSQL(
            sql=(
                "CREATE INDEX CONCURRENTLY IF NOT EXISTS assistant_message_content_search_gin "
                "ON assistant_message USING gin (to_tsvector('simple'::regconfig, content))"
            ),
            reverse_sql="DROP INDEX CONCURRENTLY IF EXISTS assistant_message_content_search_gin",
        ),
    ]
