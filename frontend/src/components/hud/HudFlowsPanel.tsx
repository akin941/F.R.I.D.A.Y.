"use client";

import Link from "next/link";
import { RUN_STATUS_LABELS, codeLabel, type RunStatus } from "@/lib/api/flows";
import { formatDateTime, formatRelativeTime } from "@/lib/format/relative-time";
import type { HudFlows } from "@/lib/hud/events";
import { HUD_HEADING, HUD_PANEL } from "@/lib/hud/panel";

/** Whether the panel has anything to say (no flows and no runs: hidden). */
export function showFlowsPanel(flows: HudFlows | null | undefined): flows is HudFlows {
  return !!flows && (flows.enabled > 0 || flows.running + flows.waiting > 0 || flows.last_run !== null);
}

/**
 * The HUD `flows` line (Phase 14): how many flows are on, the next
 * scheduled start, live and waiting runs, the last day's failures and the
 * latest run. Read-only: nothing here starts, cancels or approves a run.
 */
export function HudFlowsPanel({ flows }: { flows: HudFlows }) {
  const last = flows.last_run;
  return (
    <section className={HUD_PANEL} aria-labelledby="hud-flows" data-testid="hud-flows">
      <h2 id="hud-flows" className={HUD_HEADING}>
        Akışlar
      </h2>
      <p className="text-sm text-hud-caption">
        {flows.enabled} açık
        {flows.next_run_at ? (
          <>
            {" · sıradaki "}
            <time dateTime={flows.next_run_at} title={formatDateTime(flows.next_run_at)}>
              {formatRelativeTime(flows.next_run_at)}
            </time>
          </>
        ) : null}
      </p>
      {flows.waiting > 0 ? (
        <p className="text-sm text-hud-awaiting-approval" data-testid="hud-flows-waiting">
          {flows.waiting} çalışma onay bekliyor
        </p>
      ) : null}
      {flows.running > 0 ? <p className="text-sm text-hud-caption">{flows.running} çalışıyor</p> : null}
      {flows.failed_recent > 0 ? (
        <p className="text-sm text-hud-caption" data-testid="hud-flows-failed">
          Son 24 saatte {flows.failed_recent} başarısız
        </p>
      ) : null}
      {last ? (
        <p className="text-xs text-hud-caption-muted">
          Son çalışma: {RUN_STATUS_LABELS[last.status as RunStatus] ?? last.status}
          {last.error_code ? ` (${codeLabel(last.error_code)})` : ""} ·{" "}
          <time dateTime={last.finished_at} title={formatDateTime(last.finished_at)}>
            {formatRelativeTime(last.finished_at)}
          </time>
        </p>
      ) : null}
      <Link href="/flows" className="text-xs text-hud-caption-muted underline underline-offset-2">
        Tümü
      </Link>
    </section>
  );
}
