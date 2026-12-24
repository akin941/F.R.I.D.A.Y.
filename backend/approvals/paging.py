"""Cursor paging of the approvals list (`GET /api/v1/approvals/requests`).

Opt-in: a request with neither `limit` nor `before` still gets every row as
a bare array, so a client written before paging never silently loses one.
With either, the answer is `{"results", "next_cursor", "count"}`, where
`before` is the previous page's `next_cursor` (the node audit list's
contract) and `count` is every row matching the filters, so a caller can
show a right total without loading every page.

The order is `(-created_at, -id)`. Neither value ever changes, so a decision
between two pages cannot move a row past the cursor, and a new request lands
before the first page. The cursor is only a position: it is applied to a
queryset that is already scoped and filtered, so one taken from another
workspace or made up selects among the caller's own rows and reveals nothing.
"""

import uuid
from datetime import UTC, datetime, timedelta

from django.db.models import Q

DEFAULT_PAGE_SIZE = 50
MAX_PAGE_SIZE = 100

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_MICROSECOND = timedelta(microseconds=1)


class InvalidPaging(ValueError):
    """A malformed `limit` or `before`; the message is safe to return."""


def encode_cursor(row):
    """URL-safe: `<microseconds since the epoch>.<uuid>`."""
    return f"{(row.created_at - _EPOCH) // _MICROSECOND}.{row.pk}"


def _decode_cursor(raw):
    try:
        stamp, row_id = raw.split(".", 1)
        if not (stamp.isascii() and stamp.isdigit()) or len(stamp) > 18:
            raise ValueError("bad timestamp")
        return _EPOCH + timedelta(microseconds=int(stamp)), uuid.UUID(row_id)
    except (ValueError, OverflowError) as exc:
        raise InvalidPaging("invalid before cursor.") from exc


def _decode_limit(raw):
    if not raw:
        return DEFAULT_PAGE_SIZE
    if not (raw.isascii() and raw.isdigit()) or len(raw) > 3 or not 1 <= int(raw) <= MAX_PAGE_SIZE:
        raise InvalidPaging(f"limit must be between 1 and {MAX_PAGE_SIZE}.")
    return int(raw)


def parse(params):
    """`(limit, before)` of the query parameters, or None when the caller
    did not ask for pages. An empty value counts as not sent."""
    raw_limit, raw_before = params.get("limit"), params.get("before")
    if not raw_limit and not raw_before:
        return None
    return _decode_limit(raw_limit), _decode_cursor(raw_before) if raw_before else None


def page_of(queryset, limit, before):
    """`(rows, next_cursor, count)`: two queries, whatever the depth.
    `queryset` must already be scoped, filtered and ordered."""
    count = queryset.count()
    if before is not None:
        created_at, row_id = before
        queryset = queryset.filter(
            Q(created_at__lt=created_at) | Q(created_at=created_at, id__lt=row_id)
        )
    rows = list(queryset[: limit + 1])
    has_more = len(rows) > limit
    rows = rows[:limit]
    return rows, encode_cursor(rows[-1]) if has_more else None, count
