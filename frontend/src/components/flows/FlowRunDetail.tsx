"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { PageHeader } from "@/components/ui/page-header";
import { StatusPill } from "@/components/ui/status-pill";
import { VIEW_SCROLL_ROOT } from "@/components/shell/view-scroll";
import { errorMessage } from "@/lib/api-client";
import {
  RUN_STATUS_LABELS,
  STEP_STATUS_LABELS,
  TRIGGER_LABELS,
  cancelRun,
  codeLabel,
  fetchRun,
  type FlowRunDetail as Run,
} from "@/lib/api/flows";
import { formatDateTime } from "@/lib/format/relative-time";
import { cn } from "@/lib/utils";

const LIVE = new Set(["queued", "running", "waiting"]);
const POLL_MS = 2500;

/** A failed `subflow` step's carried code: the deepest child's failure
 * (`steps.<id>.output.subflow_error_code`), "" otherwise. */
function subflowErrorCode(output: unknown): string {
  if (typeof output !== "object" || output === null) return "";
  const code = (output as { subflow_error_code?: unknown }).subflow_error_code;
  return typeof code === "string" ? code : "";
}

/**
 * `/flows/runs/<id>`: one run -- status, the messages its notify steps
 * produced, and each step's record (output shown as stored: scrubbed and
 * size-capped by the engine). A live run refreshes itself and can be
 * cancelled; a waiting run's card is withdrawn with it.
 */
export function FlowRunDetailPage({ runId }: { runId: string }) {
  const [run, setRun] = useState<Run | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      setRun(await fetchRun(runId));
      setError(null);
    } catch (err) {
      setError(errorMessage(err, "Çalışma yüklenemedi."));
    }
  }, [runId]);

  /* eslint-disable react-hooks/set-state-in-effect -- fetch-on-mount */
  useEffect(() => {
    void load();
  }, [load]);
  /* eslint-enable react-hooks/set-state-in-effect */

  const live = run !== null && LIVE.has(run.status);
  useEffect(() => {
    if (!live) return;
    const timer = window.setInterval(() => void load(), POLL_MS);
    return () => window.clearInterval(timer);
  }, [live, load]);

  if (run === null) {
    return (
      <div className="p-6 text-sm text-muted-foreground">
        {error ? <span role="alert">{error}</span> : "Yükleniyor…"}
      </div>
    );
  }

  const children = run.subflow_runs ?? [];
  const waitingChild = children.find((child) => LIVE.has(child.status)) ?? null;

  async function cancel() {
    setBusy(true);
    setError(null);
    try {
      await cancelRun(runId);
      await load();
    } catch (err) {
      setError(errorMessage(err, "Çalışma iptal edilemedi."));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className={cn(VIEW_SCROLL_ROOT, "gap-4 p-6")} data-testid="flow-run-detail">
      <Link href={`/flows/${run.flow}`} className="text-sm text-muted-foreground underline underline-offset-2">
        Akışa dön
      </Link>
      <PageHeader
        title={`Çalışma · v${run.version}`}
        description={[
          TRIGGER_LABELS[run.trigger_kind] ?? run.trigger_kind,
          run.trigger_depth ? `zincir derinliği ${run.trigger_depth}` : null,
          formatDateTime(run.created_at),
        ]
          .filter(Boolean)
          .join(" · ")}
        actions={
          <>
            <StatusPill domain="flowRun" status={run.status} label={RUN_STATUS_LABELS[run.status]} />
            {live ? (
              <Button type="button" variant="outline" disabled={busy} onClick={() => void cancel()}>
                İptal et
              </Button>
            ) : null}
          </>
        }
      />
      {error ? (
        <Alert variant="destructive">
          <AlertDescription>{error}</AlertDescription>
        </Alert>
      ) : null}
      {run.error_code ? (
        <Alert variant="destructive" data-testid="flow-run-error">
          <AlertDescription>{codeLabel(run.error_code)}</AlertDescription>
        </Alert>
      ) : null}
      {run.parent_run ? (
        <p className="text-sm" data-testid="flow-run-parent">
          {"Üst çalıştırma: "}
          <Link href={`/flows/runs/${run.parent_run.id}`} className="underline underline-offset-2">
            {run.parent_run.flow_name}
          </Link>
          {run.parent_run.step_id ? (
            <span className="text-muted-foreground">
              {" · adım "}
              <code className="font-mono text-xs">{run.parent_run.step_id}</code>
            </span>
          ) : null}
        </p>
      ) : null}
      {run.status === "waiting" && waitingChild ? (
        <Alert>
          <AlertDescription>
            Bu çalışma{" "}
            <Link href={`/flows/runs/${waitingChild.id}`} className="underline underline-offset-2">
              {waitingChild.flow_name}
            </Link>{" "}
            alt akışının bitmesini bekliyor.
          </AlertDescription>
        </Alert>
      ) : null}
      {run.status === "waiting" && !waitingChild ? (
        <Alert>
          <AlertDescription>
            Bu çalışma bir onay kartını bekliyor.{" "}
            <Link href="/approvals" className="underline underline-offset-2">
              Onaylar
            </Link>{" "}
            ekranından karar verebilirsin.
          </AlertDescription>
        </Alert>
      ) : null}

      {run.messages.length > 0 ? (
        <section aria-labelledby="flow-run-messages" className="flex flex-col gap-2">
          <h2 id="flow-run-messages" className="text-sm font-medium text-muted-foreground">
            Bildirimler
          </h2>
          <ul className="flex flex-col gap-1 text-sm">
            {run.messages.map((message, index) => (
              <li key={index} className="rounded-md border px-3 py-2 whitespace-pre-wrap">
                {message}
              </li>
            ))}
          </ul>
        </section>
      ) : null}

      <section aria-labelledby="flow-run-steps" className="flex flex-col gap-2">
        <h2 id="flow-run-steps" className="text-sm font-medium text-muted-foreground">
          Adımlar ({run.step_count})
        </h2>
        {run.steps.length === 0 ? (
          <p className="text-sm text-muted-foreground">Henüz adım çalışmadı.</p>
        ) : (
          <ol className="flex flex-col gap-1.5">
            {run.steps.map((step) => (
              <li key={`${step.path}-${step.position}`} className="rounded-md border px-3 py-2 text-sm">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="flex flex-wrap items-center gap-2">
                    <code className="font-mono text-xs">{step.path}</code>
                    <span className="text-xs text-muted-foreground">{step.kind}</span>
                    {step.attempt && step.attempt > 1 ? (
                      <span className="text-xs text-muted-foreground" data-testid="flow-step-attempt">
                        {`${step.attempt}. deneme`}
                      </span>
                    ) : null}
                  </span>
                  <span className="flex items-center gap-2 text-xs text-muted-foreground">
                    {step.duration_ms !== null ? `${step.duration_ms} ms` : null}
                    <span
                      className={cn(
                        step.status === "failed" && "text-danger",
                        step.status === "succeeded" && "text-success",
                      )}
                    >
                      {STEP_STATUS_LABELS[step.status] ?? step.status}
                    </span>
                  </span>
                </div>
                {step.error_code ? <p className="mt-1 text-xs text-danger">{codeLabel(step.error_code)}</p> : null}
                {subflowErrorCode(step.output) ? (
                  <p className="mt-1 text-xs text-danger" data-testid="flow-step-subflow-error">
                    {`Alt akıştaki hata: ${codeLabel(subflowErrorCode(step.output))}`}
                  </p>
                ) : null}
                {step.output !== null && step.output !== undefined ? (
                  <details className="mt-1">
                    <summary className="cursor-pointer text-xs text-muted-foreground">
                      Çıktı{step.output_truncated ? " (kısaltıldı)" : ""}
                    </summary>
                    <pre className="mt-1 max-h-64 overflow-auto rounded bg-muted p-2 font-mono text-xs">
                      {JSON.stringify(step.output, null, 2)}
                    </pre>
                  </details>
                ) : null}
              </li>
            ))}
          </ol>
        )}
      </section>

      {children.length > 0 ? (
        <section aria-labelledby="flow-run-children" className="flex flex-col gap-2">
          <h2 id="flow-run-children" className="text-sm font-medium text-muted-foreground">
            Alt akış çalışmaları
          </h2>
          <ul className="flex flex-col gap-1.5" aria-label="Alt akış çalışmaları">
            {children.map((child) => (
              <li key={child.id}>
                <Link
                  href={`/flows/runs/${child.id}`}
                  className="flex flex-wrap items-center justify-between gap-2 rounded-md border px-3 py-2 text-sm hover:bg-muted"
                >
                  <span className="flex flex-wrap items-center gap-2">
                    <span>{child.flow_name}</span>
                    {child.step_id ? <code className="font-mono text-xs text-muted-foreground">{child.step_id}</code> : null}
                  </span>
                  <StatusPill domain="flowRun" status={child.status} label={RUN_STATUS_LABELS[child.status] ?? child.status} />
                </Link>
              </li>
            ))}
          </ul>
        </section>
      ) : null}

      {Object.keys(run.input ?? {}).length > 0 ? (
        <details>
          <summary className="cursor-pointer text-sm text-muted-foreground">Girdi</summary>
          <pre className="mt-1 max-h-64 overflow-auto rounded bg-muted p-2 font-mono text-xs">
            {JSON.stringify(run.input, null, 2)}
          </pre>
        </details>
      ) : null}
    </div>
  );
}
