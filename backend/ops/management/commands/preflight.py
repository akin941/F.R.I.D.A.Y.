"""`manage.py preflight` -- live end-to-end checks against the running stack
(Phase 5 closeout). Prints one line per check and a final summary line
`N pass / N fail / N warn`; exits non-zero when any check fails. A service
that is not configured here is a warning, never a failure.

`--no-model-calls` skips the one minimal gateway call per provider (they
are real, possibly paid calls, each recorded as `ModelUsage` with purpose
`ops.preflight`); those providers then report `warn`.

Phase 19 (ADR-023 implementation policy): cloud model calls are an OWNER
opt-in. Pinned calls to rows whose `effective_locality` is local (the fake
rows, Ollama, the speech server) run by default as before. A pinned call to
a cloud row runs only when `FRIDAY_OWNER_PROBE=1` is set AND the command
runs on an interactive TTY AND the owner types `yes` to a prompt naming the
rows and the possible cost; otherwise each such row prints `WARN
provider:<name>  owner step: cloud call skipped` and nothing is called.
`make preflight-owner` runs it that way. The gate lives here, in
`Command.handle`, only: `run_preflight()` / `check_providers()` keep today's
defaults for every other caller. Agents and CI run `make preflight` /
`--no-model-calls` only.

`--cost-probe` (Phase 19 D3) adds one more owner-gated row, `cost_probe`:
one tiny pinned call to the `openrouter` row reporting only whether its
response carried a cost field. It joins the same prompt and the same
three-part opt-in; otherwise it is `WARN cost_probe  owner step: ...`.

`--pool-calls` (Phase 19 D6) adds one owner-gated row per set key-pool slot,
`pool_call:<row>:<slot>`: one minimal call pinned to that slot of that row
(`only_key_slot`). It spends money on every slot, so it needs the same
three-part opt-in -- whatever the row's locality -- and is listed in the
same prompt; otherwise each slot is `WARN pool_call:...  owner step: ...`.

`--image-calls` (Phase 19 D7) adds one owner-gated row per active, keyed
cloud image row, `image_call:<row>`: one small pinned image (billed per
image). It needs the same three-part opt-in and is listed in the same
prompt; otherwise each row is `WARN image_call:...  owner step: ...`. Cloud
image rows are never called by the default provider rows.

`--github-probe` (Phase 21 D10) adds one owner-gated row, `github_probe`:
one `github_issues` read (`perPage=1`) on the first registered repository
of the owner's workspace, printing only the outcome code and the item
count. It is not a model call (so `--no-model-calls` does not skip it, and
then the prompt names the probe alone), but it reaches GitHub under the
owner's PAT, so it needs the same three-part opt-in and is listed in the
same prompt; otherwise it is `WARN github_probe  owner step: ...` and
nothing is called.

Phase 6 branch 5: the summary (counts, overall status, failing check names
-- never a detail string, which can name a host or an env var) is left in
the shared cache under `HUD_PREFLIGHT_CACHE_KEY` for the HUD's health
panel. A cache outage never fails the run."""

import logging
import os
import sys

from django.conf import settings
from django.core.cache import cache
from django.core.management.base import BaseCommand
from django.utils import timezone

from ops import preflight

logger = logging.getLogger(__name__)

_LABELS = {preflight.PASS: "PASS", preflight.FAIL: "FAIL", preflight.WARN: "WARN"}
# Phase 19 D3: the `--cost-probe` entry of the owner's allowed set (never a
# provider name: those have no colon).
COST_PROBE_MARKER = "cost-probe:openrouter"
# Phase 19 D6: the `--pool-calls` entry of the owner's allowed set.
POOL_CALLS_MARKER = "pool-calls"
# Phase 19 D7: the `--image-calls` entry of the owner's allowed set.
IMAGE_CALLS_MARKER = "image-calls"
# Phase 21 D10: the `--github-probe` entry of the owner's allowed set.
GITHUB_PROBE_MARKER = "github-probe"


class Command(BaseCommand):
    help = "Live end-to-end checks of the running stack; non-zero exit on any failure."

    def add_arguments(self, parser):
        parser.add_argument(
            "--no-model-calls",
            action="store_true",
            help="Skip the one minimal gateway call per provider (no ModelUsage rows).",
        )
        parser.add_argument(
            "--cost-probe",
            action="store_true",
            help=(
                "Owner step (Phase 19 D3): one tiny pinned call to the openrouter row, "
                "reporting only whether a cost field came back. Needs FRIDAY_OWNER_PROBE=1, "
                "a TTY and a typed yes (make preflight-owner PREFLIGHT_ARGS=--cost-probe)."
            ),
        )
        parser.add_argument(
            "--pool-calls",
            action="store_true",
            help=(
                "Owner step (Phase 19 D6): one minimal pinned call per set key-pool slot "
                "(it spends money on each). Needs FRIDAY_OWNER_PROBE=1, a TTY and a typed "
                "yes (make preflight-owner PREFLIGHT_ARGS=--pool-calls)."
            ),
        )

        parser.add_argument(
            "--image-calls",
            action="store_true",
            help=(
                "Owner step (Phase 19 D7): one small pinned image per active cloud image row "
                "(billed per image). Needs FRIDAY_OWNER_PROBE=1, a TTY and a typed yes "
                "(make preflight-owner PREFLIGHT_ARGS=--image-calls)."
            ),
        )
        self._add_github_probe(parser)

    def _add_github_probe(self, parser):
        parser.add_argument(
            "--github-probe",
            action="store_true",
            help=(
                "Owner step (Phase 21 D10): one github_issues read (perPage=1) on the first "
                "registered repository, printing the outcome and item count only. Needs "
                "FRIDAY_OWNER_PROBE=1, a TTY and a typed yes "
                "(make preflight-owner PREFLIGHT_ARGS=--github-probe)."
            ),
        )

    def handle(self, *args, **options):
        model_calls = not options["no_model_calls"]
        cost_probe = bool(options.get("cost_probe"))
        pool_calls = bool(options.get("pool_calls"))
        image_calls = bool(options.get("image_calls"))
        github_probe = bool(options.get("github_probe"))
        if model_calls:
            allowed = self._owner_allowed_cloud_calls(
                cost_probe=cost_probe,
                pool_calls=pool_calls,
                image_calls=image_calls,
                github_probe=github_probe,
            )
        elif github_probe:
            # Not a model call: the prompt names the GitHub probe alone.
            allowed = self._owner_allowed_cloud_calls(github_probe=True, include_rows=False)
        else:
            allowed = frozenset()
        github_allowed = GITHUB_PROBE_MARKER in allowed
        allowed = allowed - {GITHUB_PROBE_MARKER}
        results = preflight.run_preflight(model_calls=model_calls, allow_cloud_calls=allowed)
        if cost_probe:
            if model_calls:
                results.append(preflight.check_cost_probe(allowed=COST_PROBE_MARKER in allowed))
            else:
                results.append(
                    preflight.CheckResult(
                        "cost_probe", preflight.WARN, "skipped (--no-model-calls)"
                    )
                )
        if pool_calls:
            if model_calls:
                results.extend(preflight.check_pool_calls(allowed=POOL_CALLS_MARKER in allowed))
            else:
                results.append(
                    preflight.CheckResult(
                        "pool_calls", preflight.WARN, "skipped (--no-model-calls)"
                    )
                )
        if image_calls:
            if model_calls:
                results.extend(preflight.check_image_calls(allowed=IMAGE_CALLS_MARKER in allowed))
            else:
                results.append(
                    preflight.CheckResult(
                        "image_calls", preflight.WARN, "skipped (--no-model-calls)"
                    )
                )
        if github_probe:
            results.append(preflight.check_github_probe(allowed=github_allowed))
        # Phase 7 D13: module-pack checks registered through `ops.extensions`.
        results.extend(preflight.run_registered_checks())
        styles = {
            preflight.PASS: self.style.SUCCESS,
            preflight.FAIL: self.style.ERROR,
            preflight.WARN: self.style.WARNING,
        }
        for result in results:
            label = styles[result.status](_LABELS[result.status])
            detail = f"  {result.detail}" if result.detail else ""
            self.stdout.write(f"{label}  {result.name}{detail}")
        summary = preflight.summarize(results)
        failed = any(r.status == preflight.FAIL for r in results)
        record_last_result(results)
        self.stdout.write(self.style.ERROR(summary) if failed else self.style.SUCCESS(summary))
        if failed:
            raise SystemExit(1)

    def _owner_allowed_cloud_calls(
        self,
        *,
        cost_probe=False,
        pool_calls=False,
        image_calls=False,
        github_probe=False,
        include_rows=True,
    ):
        """The cloud rows the owner opted into for THIS run (a frozenset of
        provider names, plus `COST_PROBE_MARKER` when `--cost-probe` and
        `POOL_CALLS_MARKER` when `--pool-calls` was confirmed; empty =
        none). All three must hold: the
        `FRIDAY_OWNER_PROBE=1` env var, an interactive TTY on stdin, and a
        literal `yes` to a prompt naming every row and the possible cost.
        Anything else -- no variable, no TTY (CI, an agent, `make
        preflight`), another answer, end of input -- calls no cloud row."""
        rows = preflight.cloud_call_rows() if include_rows else []
        pool_slots = preflight.pool_call_slots() if pool_calls else []
        image_rows = preflight.image_call_rows() if image_calls else []
        if not rows and not cost_probe and not pool_slots and not image_rows and not github_probe:
            return frozenset()
        if os.environ.get("FRIDAY_OWNER_PROBE", "") != "1":
            return frozenset()
        stdin = sys.stdin
        if stdin is None or not stdin.isatty():
            return frozenset()
        names = [row.name for row in rows]
        if rows or cost_probe or pool_slots or image_rows:
            self.stdout.write(
                "Owner step: one minimal pinned call to each cloud provider row below. "
                "Each call leaves this Mac and may be billed at the provider's price "
                "(a few tokens / one short audio clip per row):"
            )
        else:
            self.stdout.write("Owner step: the call below leaves this Mac:")
        for row in rows:
            self.stdout.write(f"  {row.name}  ({row.capability}, model {row.model_id})")
        if cost_probe:
            self.stdout.write(
                f"  cost probe: one more tiny call to {preflight.COST_PROBE_PROVIDER} "
                "(reports only whether a cost field came back)"
            )
            names.append(COST_PROBE_MARKER)
        if pool_slots:
            self.stdout.write(
                "  pool calls: one more minimal call per key-pool slot below (each may be billed):"
            )
            for provider, slot, env_name in pool_slots:
                # The env var NAME only -- never its value.
                self.stdout.write(f"    {provider.name} slot {slot} ({env_name})")
            names.append(POOL_CALLS_MARKER)
        if image_rows:
            self.stdout.write(
                "  image calls: one small image per cloud image row below (each billed per image):"
            )
            for row in image_rows:
                self.stdout.write(f"    {row.name}  (model {row.model_id})")
            names.append(IMAGE_CALLS_MARKER)
        if github_probe:
            # Not billed: one read under the owner's PAT (rate budget only).
            self.stdout.write(
                "  github probe: one github_issues read (perPage=1) on the first registered "
                "repository, through the github-mcp sidecar"
            )
            names.append(GITHUB_PROBE_MARKER)
        self.stdout.write("Type yes to make these calls: ", ending="")
        self.stdout.flush()
        try:
            answer = stdin.readline()
        except (EOFError, OSError):
            answer = ""
        self.stdout.write("")  # end the prompt line (the answer is not echoed here)
        if (answer or "").strip().lower() != "yes":
            self.stdout.write("Cloud calls skipped.")
            return frozenset()
        return frozenset(names)


def record_last_result(results):
    counts = {
        status: sum(1 for r in results if r.status == status)
        for status in (preflight.PASS, preflight.FAIL, preflight.WARN)
    }
    if counts[preflight.FAIL]:
        overall = preflight.FAIL
    elif counts[preflight.WARN]:
        overall = preflight.WARN
    else:
        overall = preflight.PASS
    summary = {
        "status": overall,
        **counts,
        "at": timezone.now().isoformat(),
        "failed_checks": [r.name for r in results if r.status == preflight.FAIL],
    }
    try:
        cache.set(
            settings.HUD_PREFLIGHT_CACHE_KEY, summary, timeout=settings.HUD_PREFLIGHT_CACHE_SECONDS
        )
    except Exception:  # the cache is a convenience for the HUD, never a gate
        logger.warning("preflight: could not record the last result for the HUD", exc_info=True)
    return summary
