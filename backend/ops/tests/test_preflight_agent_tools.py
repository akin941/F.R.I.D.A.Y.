"""Phase 17 D6/D10: the `session_search_index` preflight row -- the GIN
index exists and the search's own WHERE clause is planned over it."""

import pytest

from assistant import search
from ops import preflight
from ops.preflight import FAIL, PASS

pytestmark = pytest.mark.django_db


def test_the_agent_tools_group_is_registered():
    assert ("agent_tools", preflight.check_agent_tools) in preflight.CHECKS


def test_passes_when_the_index_exists_and_is_used():
    (row,) = preflight.check_agent_tools()
    assert row.name == "session_search_index"
    assert row.status == PASS, row.detail
    assert search.INDEX_NAME in row.detail


def test_fails_when_the_index_is_missing(monkeypatch):
    monkeypatch.setattr(search, "index_exists", lambda: False)
    row = preflight._check_session_search_index()
    assert row.status == FAIL
    assert "missing" in row.detail


def test_fails_when_the_plan_does_not_use_it(monkeypatch):
    monkeypatch.setattr(search, "plan_uses_index", lambda: False)
    row = preflight._check_session_search_index()
    assert row.status == FAIL
    assert "does not use it" in row.detail


def test_a_crash_becomes_a_fail_row(monkeypatch):
    def boom():
        raise RuntimeError("db down")

    monkeypatch.setattr(search, "index_exists", boom)
    (row,) = preflight.check_agent_tools()
    assert row.status == FAIL
    assert "crashed" in row.detail
