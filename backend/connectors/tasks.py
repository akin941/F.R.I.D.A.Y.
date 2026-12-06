"""Connector Celery tasks (Phase 5 branch 4): the one-shot write, its
recovery scan and the pin beat. Autodiscovered by `config.celery`; all run
on the default queue (the compose worker) -- the MCP client only needs the
internal `connectors` network, no Docker socket and no runner host."""

import logging
from datetime import timedelta

from celery import shared_task
from django.conf import settings
from django.utils import timezone

from connectors import async_reads, browser_act, home_direct, ingestion
from connectors.manifest import get_manifest
from connectors.models import ConnectorBinding, ConnectorWriteExecution
from connectors.services import check_binding_pins
from connectors.writes import (
    PENDING_RECOVERY_GRACE_SECONDS,
    claim_write_execution,
    dispatch_write_execution,
    execute_claimed_write,
    fail_unexpected,
    mark_lost_executions,
)
from core.unattended import deny_if_unattended

logger = logging.getLogger(__name__)


def _time_limits():
    lease = settings.CONNECTOR_WRITE_LEASE_SECONDS
    return {"soft_time_limit": max(lease - 20, 10), "time_limit": max(lease - 10, 15)}


@shared_task(**_time_limits())
def run_connector_write(execution_id):
    """Claim a `pending` write and send it once. A no-op for anything not
    `pending` -- in particular a second delivery of the same message, or a
    re-dispatch after the row was already claimed, never sends again."""
    deny_if_unattended("connector_write")
    claim_token = claim_write_execution(execution_id)
    if claim_token is None:
        return
    try:
        execute_claimed_write(execution_id, claim_token)
    except Exception:
        # Whether the send happened is unknown: unknown_outcome, never a
        # retry. The exception text is logged, never stored.
        logger.exception("Unexpected failure in connector write %s", execution_id)
        fail_unexpected(execution_id, claim_token)


@shared_task
def recover_stale_connector_writes():
    """Periodic scan: re-publish `pending` writes whose dispatch was lost
    (never claimed, so never sent) and move `running` writes whose lease
    expired to `unknown_outcome` (their worker was lost; never re-sent)."""
    now = timezone.now()
    grace = now - timedelta(seconds=PENDING_RECOVERY_GRACE_SECONDS)
    pending_ids = list(
        ConnectorWriteExecution.objects.filter(
            status=ConnectorWriteExecution.Status.PENDING, updated_at__lt=grace
        ).values_list("id", flat=True)
    )
    for execution_id in pending_ids:
        dispatch_write_execution(str(execution_id))
    lost = mark_lost_executions(now)
    # Phase 13b D10 (ADR-018): a direct media call whose worker was lost
    # around the send -> `unknown_outcome`, never re-sent.
    direct_lost = home_direct.mark_lost_direct_calls(now)
    # Phase 17 D5: `browser_act` runs -- a lost dispatch re-published (never
    # started), a lost worker `unknown_outcome` (never run again).
    act_redispatched, act_lost = browser_act.recover_runs(now)
    return {
        "redispatched": len(pending_ids),
        "unknown_outcome": lost,
        "direct_unknown_outcome": direct_lost,
        "browser_act_redispatched": act_redispatched,
        "browser_act_unknown_outcome": act_lost,
    }


def _browser_act_time_limits():
    # Above the run's deadline plus the sidecar margin; the task never runs
    # past it (a lost worker is moved to `unknown_outcome` by the sweep).
    timeout = int(getattr(settings, "BROWSER_TIMEOUT_SECONDS", 30))
    return {"soft_time_limit": timeout + 45, "time_limit": timeout + 60}


@shared_task(**_browser_act_time_limits())
def run_browser_act(run_id):
    """Phase 17 D5: claim a `pending` approved `browser_act` run and run
    its steps once. A no-op for anything not `pending` (a second delivery
    never runs again). Never inside an unattended run (raised, not
    swallowed)."""
    deny_if_unattended("browser_act")
    try:
        browser_act.run(run_id)
    except Exception:
        logger.exception("Unexpected failure in browser run %s", run_id)


def _async_read_time_limits():
    # Above the longest per-tool timeout a manifest may name (n8n's default
    # 120 s) plus the MCP session setup; the task never runs past it.
    timeout = max(
        int(getattr(settings, "N8N_ASYNC_READ_TIMEOUT_SECONDS", 120)),
        int(settings.CONNECTOR_READ_TIMEOUT_SECONDS),
    )
    return {"soft_time_limit": timeout + 30, "time_limit": timeout + 45}


@shared_task(**_async_read_time_limits())
def run_async_read(read_id):
    """Phase 12 D11: claim a `pending` async read and make its one call.
    A no-op for anything not `pending` (a second delivery never re-sends)."""
    deny_if_unattended("connector_read")
    row = async_reads.claim_async_read(read_id)
    if row is None:
        return
    try:
        async_reads.execute_claimed_read(row)
    except Exception:
        logger.exception("Unexpected failure in async read %s", read_id)
        async_reads.fail_unexpected(row)


@shared_task
def recover_async_reads():
    """Every minute: re-publish lost `pending` dispatches, fail `running`
    reads whose worker was lost (never re-sent), clear old result text."""
    return async_reads.recover_async_reads()


@shared_task
def check_binding_pins_task(binding_id):
    check_binding_pins(binding_id)


@shared_task
def ingest_calendar_metadata():
    """Phase 8A branch 4 (brief D5): the calendar metadata producer -- see
    `connectors.ingestion.ingest_calendar_metadata`. Compose-worker beat."""
    return ingestion.ingest_calendar_metadata()


@shared_task
def check_connector_pins():
    """The pin beat (D3, every 15 minutes): one pin/health check per enabled
    binding of an active manifest."""
    checked = 0
    for binding in ConnectorBinding.objects.filter(enabled=True).order_by("id"):
        manifest = get_manifest(binding.connector)
        if manifest is None or manifest.blocked:
            continue
        try:
            check_binding_pins(binding.id)
        except Exception:
            logger.exception("Pin check for binding %s failed unexpectedly", binding.id)
        checked += 1
    return checked


@shared_task
def purge_expired_trashed_credentials_task():
    """Daily (ADR-009): delete credentials trashed TRASH_RETENTION_DAYS ago."""
    from connectors.credentials import purge_expired_trashed_credentials

    return purge_expired_trashed_credentials()


@shared_task
def purge_expired_trashed_feeds_task():
    """Daily (ADR-009): delete feeds trashed TRASH_RETENTION_DAYS ago."""
    from connectors.feeds import purge_expired_trashed_feeds

    return purge_expired_trashed_feeds()


@shared_task
def purge_web_seen_urls_task():
    """Hourly (Phase 17 D3): delete `WebSeenUrl` provenance rows older than
    24 h (`web_provenance.RETENTION`). Digests only; nothing else is kept."""
    from connectors.web_provenance import purge_expired

    return purge_expired()


@shared_task
def purge_expired_trashed_browser_hosts_task():
    """Daily (ADR-009): delete browser hosts trashed TRASH_RETENTION_DAYS ago."""
    from connectors.browser_hosts import purge_expired_trashed_hosts

    return purge_expired_trashed_hosts()


@shared_task
def purge_browser_captures_task():
    """Hourly (Phase 17 D4): delete screenshots older than 7 days
    (`browser_hosts.CAPTURE_RETENTION`)."""
    from connectors.browser_hosts import purge_expired_captures

    return purge_expired_captures()


@shared_task(name="connectors.browser_preflight")
def browser_preflight_task():
    """Phase 17 D10: the `browser_sidecar` / `browser_egress` preflight
    rows run here -- only the worker shares the `browser` network with the
    sidecars. Closed codes only (`bridges.browser.preflight_report`)."""
    from connectors.bridges.browser import preflight_report

    return preflight_report(timeout=5.0)
