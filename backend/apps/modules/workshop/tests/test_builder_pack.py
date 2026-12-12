"""Phase 7 branch 2a, the pack-level pieces: the D13 items folded into the
`workshop_pack` preflight row (prompts FAIL, budget WARN, the gateway's
candidates WARN only when none fits the build cap; skipped placeholder rows
as detail only), the sweep on the worker beat, and the build list without
per-build queries (branch 1 review follow-up)."""

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from ai_core.models import AIBudget, ModelUsage, PromptTemplate
from apps.modules.workshop import preflight as pack
from apps.modules.workshop.models import WorkshopBuild
from apps.modules.workshop.tests.builder_helpers import (
    cloud,
    gateway_env_fixture,  # noqa: F401 -- the `gateway_env` fixture
)
from apps.modules.workshop.tests.conftest import BASE, in_flight_call, new_build
from ops import preflight as ops_preflight
from ops.preflight import FAIL, PASS, WARN

pytestmark = pytest.mark.django_db


def _pack_row():
    return {row.name: row for row in ops_preflight.run_registered_checks()}["workshop_pack"]


def test_the_sweep_is_on_the_beat():
    assert "workshop.tasks.sweep_calls" in pack.BEAT_TASKS
    rows = {row.name: row for row in ops_preflight.run_registered_checks()}
    assert rows["workshop_beat"].status == PASS


def test_a_missing_prompt_fails_and_a_missing_budget_warns(gateway_env):
    assert _pack_row().status == PASS
    AIBudget.objects.filter(name="workshop").update(is_active=False)
    row = _pack_row()
    assert row.status == WARN and "workshop_seed" in row.detail
    PromptTemplate.objects.filter(name="friday_workshop_change").update(active_version=None)
    row = _pack_row()
    assert row.status == FAIL and "friday_workshop_change" in row.detail


def test_candidates_warn_only_when_none_fits(gateway_env):
    cloud("openrouter", priority=1, ceiling=("15", "75"))
    row = _pack_row()
    assert row.status == WARN and "workshop_call_over_cap" in row.detail
    assert "openrouter" in row.detail
    cloud("cheap", priority=10)
    row = _pack_row()
    assert row.status == PASS
    assert "workshop.build would skip: openrouter" in row.detail
    assert pack.candidate_estimates("workshop.build")[0] is True
    assert not ModelUsage.objects.exists()


def test_no_candidate_is_left_to_the_kernel_rows(gateway_env):
    assert pack.candidate_estimates("workshop.change") == (None, [])


def test_the_build_list_does_not_query_per_build(owner, workspace, web_client):
    for _ in range(3):
        new_build(owner, workspace, versions=2)
    in_flight_call(WorkshopBuild.objects.first(), owner)
    client = web_client(owner)
    client.get(f"{BASE}/builds")  # warm-up (sessions, caches)
    with CaptureQueriesContext(connection) as few:
        first = client.get(f"{BASE}/builds")
    for _ in range(5):
        new_build(owner, workspace, versions=2)
    with CaptureQueriesContext(connection) as more:
        second = client.get(f"{BASE}/builds")
    assert len(second.data["builds"]) == 8 and len(first.data["builds"]) == 3
    assert len(more.captured_queries) == len(few.captured_queries)
    assert {row["version_count"] for row in second.data["builds"]} == {2}
    assert sum(row["call_in_flight"] for row in second.data["builds"]) == 1
