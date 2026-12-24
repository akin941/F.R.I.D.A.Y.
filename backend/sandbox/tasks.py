"""Phase 17 D8: the worker side of `code_run` -- the run itself, the
recovery sweep and the preflight self-check. Only the worker shares the
`sandbox` network with the `code-runner` sidecar."""

import logging

from celery import shared_task

from core.unattended import deny_if_unattended
from sandbox import code_run
from sandbox.docker import code_runner as rules

logger = logging.getLogger(__name__)


@shared_task(soft_time_limit=rules.WALL_SECONDS + 30, time_limit=rules.WALL_SECONDS + 45)
def run_code_run(run_id):
    """Claim a `pending` approved `code_run` and run it once. A no-op for
    anything not `pending` (a second delivery never runs again). Never
    inside an unattended run (raised, not swallowed)."""
    deny_if_unattended("code_run")
    try:
        code_run.run(run_id)
    except Exception:
        logger.exception("Unexpected failure in code run %s", run_id)


@shared_task
def recover_code_runs():
    """Beat (every minute): lost dispatches re-published (never started),
    lost workers `unknown_outcome` (never run again)."""
    redispatched, lost = code_run.recover_runs()
    return {"redispatched": redispatched, "unknown_outcome": lost}


@shared_task(name="sandbox.code_sandbox_preflight")
def code_sandbox_preflight():
    """Phase 17 D10: the `code_sandbox` preflight row runs here. Closed
    values only (`sandbox.runner.selfcheck_report`)."""
    from sandbox.runner import selfcheck_report

    return selfcheck_report()
