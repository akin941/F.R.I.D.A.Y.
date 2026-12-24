import Link from "next/link";
import { NoSummary, SummaryRow, toolTitle } from "@/components/approvals/renderers/shared";
import type { ApprovalRenderer } from "@/components/approvals/renderers/types";
import { Badge } from "@/components/ui/badge";
import { tr } from "@/lib/i18n/tr";
import type {
  ApiApprovalRequest,
  ApiTaskCreateDisplaySummary,
  ApiTaskCreateExecution,
} from "@/types/api";

const copy = tr.approvals.taskCreate;

export function taskCreateSummary(request: ApiApprovalRequest): ApiTaskCreateDisplaySummary | null {
  const summary = request.display_summary;
  return summary?.kind === "task_create" ? summary : null;
}

/**
 * Phase 17 D9: a task a local coding agent proposed over Friday's MCP
 * endpoint. The title and the notes in full (React escapes them) and who
 * proposed it ("Claude Code önerdi"); the owner decides here, on the web,
 * like any other card -- the MCP client can never decide.
 */
function TaskCreateSummary({ request }: { request: ApiApprovalRequest }) {
  const summary = taskCreateSummary(request);
  if (!summary) return <NoSummary />;
  return (
    <div className="flex flex-col gap-2" data-testid="task-create-summary">
      <p className="flex flex-wrap items-center gap-2 text-sm">
        <Badge variant="outline" data-testid="task-create-proposed-by">
          {copy.proposedBy}
        </Badge>
      </p>
      <p className="text-xs text-muted-foreground">{copy.proposedHint}</p>
      <dl className="flex flex-col gap-1 text-sm">
        <SummaryRow label={copy.title}>
          <span data-testid="task-create-title">{summary.title}</span>
        </SummaryRow>
      </dl>
      <p className="text-sm font-medium">{copy.notes}</p>
      {summary.notes ? (
        <p data-testid="task-create-notes" className="text-sm whitespace-pre-wrap break-words">
          {summary.notes}
        </p>
      ) : (
        <p className="text-sm text-muted-foreground">{copy.noNotes}</p>
      )}
    </div>
  );
}

function taskExecution(request: ApiApprovalRequest): ApiTaskCreateExecution | null {
  const execution = request.execution as Partial<ApiTaskCreateExecution> | null;
  if (!execution || typeof execution.task_id !== "string") return null;
  return execution as ApiTaskCreateExecution;
}

function TaskCreateExecutionLine({ request }: { request: ApiApprovalRequest }) {
  const execution = taskExecution(request);
  if (!execution) return null;
  return (
    <p className="flex flex-wrap items-center gap-2 text-sm" data-testid="task-create-execution">
      {execution.status === "trashed" ? copy.trashed : copy.created}
      {execution.status === "created" ? (
        <Link className="underline" href="/tasks">
          {copy.openTask}
        </Link>
      ) : null}
    </p>
  );
}

export const taskCreateRenderer: ApprovalRenderer = {
  toolName: "task_create",
  title: (request) => toolTitle(request.tool_name),
  Summary: TaskCreateSummary,
  Execution: TaskCreateExecutionLine,
  consequence: (_request, decision) => tr.approvals.consequence.task_create[decision],
  // Created inside the approval: nothing to poll.
  pollInterval: () => null,
};
