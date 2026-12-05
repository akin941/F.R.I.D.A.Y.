import { NoSummary, SummaryRow, toolTitle } from "@/components/approvals/renderers/shared";
import type { ApprovalRenderer } from "@/components/approvals/renderers/types";
import { StatusPill } from "@/components/ui/status-pill";
import { tr } from "@/lib/i18n/tr";
import { POLL_FAST_MS } from "@/lib/query/polling";
import type {
  ApiApprovalRequest,
  ApiCodeRunDisplaySummary,
  ApiCodeRunExecution,
} from "@/types/api";

const copy = tr.approvals.codeRun;

export function codeRunSummary(request: ApiApprovalRequest): ApiCodeRunDisplaySummary | null {
  const summary = request.display_summary;
  return summary?.kind === "code_run" ? summary : null;
}

/**
 * Phase 17 D8: the gated code run. The whole program (never truncated --
 * what the owner reads is what runs; React escapes it), the input (display
 * capped by the backend, with the full input's hash), the limits and the
 * hashes of exactly what will run.
 */
function CodeRunSummary({ request }: { request: ApiApprovalRequest }) {
  const summary = codeRunSummary(request);
  if (!summary) return <NoSummary />;
  return (
    <div className="flex flex-col gap-2" data-testid="code-run-summary">
      {summary.tool_description ? (
        <p className="text-sm text-muted-foreground">{summary.tool_description}</p>
      ) : null}
      <dl className="flex flex-col gap-1 text-sm">
        <SummaryRow label={copy.language}>{summary.language}</SummaryRow>
      </dl>
      <p className="text-xs text-muted-foreground" data-testid="code-run-limits">
        {copy.limits(
          summary.limits.cpu_seconds,
          summary.limits.wall_seconds,
          summary.limits.memory_mb,
          summary.limits.output_kb,
        )}
      </p>
      <p className="text-sm font-medium">{copy.code(summary.code_lines)}</p>
      <pre
        data-testid="code-run-code"
        className="max-h-96 overflow-y-auto rounded-md border bg-muted p-2 font-mono text-xs whitespace-pre-wrap break-all"
      >
        {summary.code}
      </pre>
      <p className="text-sm font-medium">{copy.input}</p>
      {summary.input_chars > 0 ? (
        <>
          <pre
            data-testid="code-run-input"
            className="max-h-64 overflow-auto rounded-md border bg-muted p-2 font-mono text-xs whitespace-pre-wrap break-all"
          >
            {summary.input_json}
          </pre>
          {summary.input_truncated ? (
            <p className="text-xs text-muted-foreground" data-testid="code-run-input-truncated">
              {copy.inputTruncated(summary.input_json.length, summary.input_chars)}
            </p>
          ) : null}
        </>
      ) : (
        <p className="text-sm text-muted-foreground">{copy.noInput}</p>
      )}
      <details className="text-xs">
        <summary className="cursor-pointer select-none text-muted-foreground">{copy.hashes}</summary>
        <dl className="mt-1 flex flex-col gap-0.5 break-all text-muted-foreground">
          <div>code: {summary.code_sha256}</div>
          <div>input: {summary.input_sha256}</div>
          <div>arguments: {summary.arguments_sha256}</div>
        </dl>
      </details>
    </div>
  );
}

function runExecution(request: ApiApprovalRequest): ApiCodeRunExecution | null {
  const execution = request.execution as Partial<ApiCodeRunExecution> | null;
  if (!execution || typeof execution.status !== "string" || !("stdout" in execution)) return null;
  return execution as ApiCodeRunExecution;
}

function OutputBlock({ label, text, testId }: { label: string; text: string; testId: string }) {
  return (
    <div className="flex flex-col gap-1">
      <p className="text-xs font-medium text-muted-foreground">{label}</p>
      <pre
        data-testid={testId}
        className="max-h-80 overflow-auto rounded-md border bg-muted p-2 font-mono text-xs whitespace-pre-wrap break-all"
      >
        {text || copy.empty}
      </pre>
    </div>
  );
}

function CodeRunExecutionLine({ request }: { request: ApiApprovalRequest }) {
  const execution = runExecution(request);
  if (!execution) return null;
  const ran = execution.status !== "pending" && execution.status !== "running";
  return (
    <div className="flex flex-col gap-2 text-sm" data-testid="code-run-execution">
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
      {execution.exit_code !== null || execution.duration_ms !== null ? (
        <p className="text-muted-foreground">
          {execution.exit_code !== null ? copy.exitCode(execution.exit_code) : null}
          {execution.exit_code !== null && execution.duration_ms !== null ? " · " : null}
          {execution.duration_ms !== null ? copy.duration(execution.duration_ms) : null}
        </p>
      ) : null}
      {execution.status === "unknown_outcome" ? (
        <p role="alert" className="font-medium text-danger">
          {tr.connectors.unknownOutcomeNote}
        </p>
      ) : null}
      {ran && (execution.stdout || execution.stderr || execution.exit_code !== null) ? (
        <>
          <OutputBlock label={copy.stdout} text={execution.stdout} testId="code-run-stdout" />
          {execution.stderr ? (
            <OutputBlock label={copy.stderr} text={execution.stderr} testId="code-run-stderr" />
          ) : null}
          {execution.stdout_truncated || execution.stderr_truncated ? (
            <p className="text-xs text-muted-foreground" data-testid="code-run-truncated">
              {copy.truncated}
            </p>
          ) : null}
          <p className="text-xs text-muted-foreground">{copy.ownerOnly}</p>
        </>
      ) : null}
    </div>
  );
}

function pollInterval(request: ApiApprovalRequest): number | null {
  const status = runExecution(request)?.status;
  return status === "pending" || status === "running" ? POLL_FAST_MS : null;
}

export const codeRunRenderer: ApprovalRenderer = {
  toolName: "code_run",
  title: (request) => toolTitle(request.tool_name),
  Summary: CodeRunSummary,
  Execution: CodeRunExecutionLine,
  consequence: (_request, decision) => tr.approvals.consequence.code_run[decision],
  pollInterval,
};
