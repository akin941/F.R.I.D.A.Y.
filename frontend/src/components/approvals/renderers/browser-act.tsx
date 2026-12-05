import { NoSummary, SummaryRow, toolTitle } from "@/components/approvals/renderers/shared";
import type { ApprovalRenderer } from "@/components/approvals/renderers/types";
import { StatusPill } from "@/components/ui/status-pill";
import { browserCaptureUrl } from "@/lib/api/browser";
import { tr } from "@/lib/i18n/tr";
import { POLL_FAST_MS } from "@/lib/query/polling";
import type {
  ApiApprovalRequest,
  ApiBrowserActDisplaySummary,
  ApiBrowserActExecution,
} from "@/types/api";

const copy = tr.approvals.browserAct;

export function browserActSummary(request: ApiApprovalRequest): ApiBrowserActDisplaySummary | null {
  const summary = request.display_summary;
  return summary?.kind === "browser_act" ? summary : null;
}

/**
 * Phase 17 D5: the gated browser run. Every step in Friday's own words, in
 * order, with the selector and the value in full (React escapes them; never
 * truncated), the start URL and the allowlisted hosts, and the exact JSON.
 */
function BrowserActSummary({ request }: { request: ApiApprovalRequest }) {
  const summary = browserActSummary(request);
  if (!summary) return <NoSummary />;
  return (
    <div className="flex flex-col gap-2" data-testid="browser-act-summary">
      {summary.tool_description ? (
        <p className="text-sm text-muted-foreground">{summary.tool_description}</p>
      ) : null}
      <dl className="flex flex-col gap-1 text-sm">
        <SummaryRow label={copy.start}>
          <span className="whitespace-pre-wrap break-all">{summary.start_url}</span>
        </SummaryRow>
        <SummaryRow label={copy.hosts}>
          <span className="break-all">{summary.hosts.join(", ")}</span>
        </SummaryRow>
      </dl>
      <p className="text-sm font-medium">{copy.steps}</p>
      <ol className="flex list-decimal flex-col gap-2 pl-5 text-sm" data-testid="browser-act-steps">
        {summary.steps.map((step) => (
          <li key={step.index} className="break-words">
            <span className="font-medium">{copy.actions[step.action] ?? step.action}</span>
            {": "}
            <span className="whitespace-pre-wrap break-all">{step.summary}</span>
            {step.selector ? (
              <code className="ml-1 block font-mono text-xs text-muted-foreground break-all">
                {step.selector}
              </code>
            ) : null}
            {step.action === "fill" || step.action === "select" ? (
              <span className="block">
                {copy.value}:{" "}
                <span
                  data-testid="browser-act-value"
                  className="whitespace-pre-wrap break-all font-mono text-xs"
                >
                  {step.value}
                </span>
              </span>
            ) : null}
          </li>
        ))}
      </ol>
      <details className="text-xs">
        <summary className="cursor-pointer select-none text-muted-foreground">{copy.arguments}</summary>
        <pre
          data-testid="browser-act-arguments"
          className="mt-1 max-h-64 overflow-auto rounded-md border bg-muted p-2 font-mono whitespace-pre-wrap break-all"
        >
          {summary.arguments_json}
        </pre>
        <p className="mt-1 break-all text-muted-foreground">sha256: {summary.arguments_sha256}</p>
      </details>
    </div>
  );
}

function actExecution(request: ApiApprovalRequest): ApiBrowserActExecution | null {
  const execution = request.execution as Partial<ApiBrowserActExecution> | null;
  if (!execution || typeof execution.status !== "string" || !("outcome" in execution)) return null;
  return execution as ApiBrowserActExecution;
}

function BrowserActExecutionLine({ request }: { request: ApiApprovalRequest }) {
  const execution = actExecution(request);
  if (!execution) return null;
  const capture = execution.capture_id ? browserCaptureUrl(execution.capture_id) : null;
  return (
    <div className="flex flex-col gap-1 text-sm" data-testid="browser-act-execution">
      <p className="flex flex-wrap items-center gap-2">
        {copy.status}
        <StatusPill
          domain="connectorWrite"
          status={execution.status}
          label={tr.status.connectorWrite[execution.status] ?? execution.status}
        />
      </p>
      {execution.outcome ? (
        <p className={execution.outcome === "done" ? "" : "text-destructive"}>
          {copy.outcome[execution.outcome] ?? execution.outcome}
        </p>
      ) : null}
      {execution.steps_total > 0 && execution.status !== "pending" ? (
        <p className="text-muted-foreground">
          {copy.progress(execution.steps_done, execution.steps_total)}
        </p>
      ) : null}
      {execution.status !== "succeeded" && execution.steps_done > 0 ? (
        <p role="alert" className="font-medium text-danger" data-testid="browser-act-partial">
          {copy.partial(execution.steps_done, execution.steps_total)}
        </p>
      ) : null}
      {execution.status === "unknown_outcome" ? (
        <p role="alert" className="font-medium text-danger">
          {tr.connectors.unknownOutcomeNote}
        </p>
      ) : null}
      {capture ? (
        <figure className="flex flex-col gap-1">
          <a href={capture} target="_blank" rel="noopener noreferrer" className="block max-w-full">
            {/* eslint-disable-next-line @next/next/no-img-element -- a private, uncached BFF image */}
            <img
              src={capture}
              alt={copy.capture}
              loading="lazy"
              referrerPolicy="no-referrer"
              className="max-h-96 max-w-full rounded-md border"
              data-testid="browser-act-capture"
            />
          </a>
          <figcaption className="text-xs text-muted-foreground">{copy.untrusted}</figcaption>
        </figure>
      ) : null}
    </div>
  );
}

function pollInterval(request: ApiApprovalRequest): number | null {
  const status = actExecution(request)?.status;
  return status === "pending" || status === "running" ? POLL_FAST_MS : null;
}

export const browserActRenderer: ApprovalRenderer = {
  toolName: "browser_act",
  title: (request) => toolTitle(request.tool_name),
  Summary: BrowserActSummary,
  Execution: BrowserActExecutionLine,
  consequence: (_request, decision) => tr.approvals.consequence.browser_act[decision],
  pollInterval,
};
