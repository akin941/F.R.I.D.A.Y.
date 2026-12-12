import Link from "next/link";
import { NoSummary, SummaryRow, toolTitle } from "@/components/approvals/renderers/shared";
import type { ApprovalRenderer } from "@/components/approvals/renderers/types";
import { StatusPill } from "@/components/ui/status-pill";
import { formatBytes, formatUsd, imageUrl, referenceUrl } from "@/lib/api/media";
import { tr } from "@/lib/i18n/tr";
import { POLL_FAST_MS } from "@/lib/query/polling";
import type {
  ApiApprovalRequest,
  ApiImageGenerateDisplaySummary,
  ApiImageGenerateExecution,
} from "@/types/api";

const copy = tr.approvals.imageGenerate;

export function imageGenerateSummary(
  request: ApiApprovalRequest,
): ApiImageGenerateDisplaySummary | null {
  const summary = request.display_summary;
  return summary?.kind === "image_generate" && request.tool_name === "image_generate"
    ? summary
    : null;
}

/**
 * Phase 19 D7: the gated image generation. The exact prompt (owner text,
 * whitespace kept, React escapes it), the size, where it may run, the
 * ceiling-based estimate of the dearest candidate and the month's budget.
 */
function ImageGenerateSummary({ request }: { request: ApiApprovalRequest }) {
  const summary = imageGenerateSummary(request);
  if (!summary) return <NoSummary />;
  return (
    <div className="flex flex-col gap-2" data-testid="image-generate-summary">
      {summary.tool_description ? (
        <p className="text-sm text-muted-foreground">{summary.tool_description}</p>
      ) : null}
      <p className="text-sm font-medium">{copy.prompt(summary.prompt_chars)}</p>
      <pre
        data-testid="image-generate-prompt"
        className="max-h-64 overflow-auto rounded-md border bg-muted p-2 font-sans text-sm whitespace-pre-wrap break-words"
      >
        {summary.prompt}
      </pre>
      <dl className="flex flex-col gap-1 text-sm">
        <SummaryRow label={copy.size}>{summary.size}</SummaryRow>
        <SummaryRow label={copy.providerClass}>
          {summary.provider_class_label || summary.provider_class}
        </SummaryRow>
        <SummaryRow label={copy.candidates}>
          {summary.candidates.length > 0 ? summary.candidates.join(", ") : copy.noCandidates}
        </SummaryRow>
        <SummaryRow label={copy.estimatedCost}>
          <span data-testid="image-generate-estimate">{formatUsd(summary.estimated_cost_usd)}</span>
        </SummaryRow>
        <SummaryRow label={copy.budgetLeft}>
          <span data-testid="image-generate-budget">
            {summary.budget.left_month_usd === null
              ? copy.noBudget
              : formatUsd(summary.budget.left_month_usd)}
          </span>
        </SummaryRow>
      </dl>
      <ReferencePicture summary={summary} />
    </div>
  );
}

/**
 * Phase 7b D10: the reference picture the owner approves together with
 * the prompt -- an `<img>` of the owner-only BFF route (never a data URL),
 * labelled with fixed text only. A gone reference says so and shows nothing.
 */
function ReferencePicture({ summary }: { summary: ApiImageGenerateDisplaySummary }) {
  const reference = summary.reference_image;
  if (!reference) return null;
  const src = reference.available ? referenceUrl(reference.id) : null;
  if (!src) {
    return (
      <p role="alert" className="text-sm text-destructive" data-testid="image-generate-reference-gone">
        {copy.referenceGone}
      </p>
    );
  }
  return (
    <figure className="flex flex-col gap-1" data-testid="image-generate-reference">
      <p className="text-sm font-medium">{copy.reference}</p>
      {/* eslint-disable-next-line @next/next/no-img-element -- a private, uncached BFF image */}
      <img
        src={src}
        alt={copy.referenceAlt}
        loading="lazy"
        referrerPolicy="no-referrer"
        className="max-h-64 max-w-full self-start rounded-md border"
        data-testid="image-generate-reference-image"
      />
      <figcaption className="flex flex-col gap-0.5 text-xs text-muted-foreground">
        {reference.width && reference.height && reference.size !== null ? (
          <span>{copy.referenceInfo(reference.width, reference.height, formatBytes(reference.size))}</span>
        ) : null}
        <span>{copy.referenceNote}</span>
      </figcaption>
    </figure>
  );
}

function imageExecution(request: ApiApprovalRequest): ApiImageGenerateExecution | null {
  if (request.tool_name !== "image_generate") return null;
  const execution = request.execution as Partial<ApiImageGenerateExecution> | null;
  if (!execution || typeof execution.status !== "string") return null;
  return execution as ApiImageGenerateExecution;
}

function ImageGenerateExecutionLine({ request }: { request: ApiApprovalRequest }) {
  const execution = imageExecution(request);
  if (!execution) return null;
  const src = execution.status === "succeeded" ? imageUrl(execution.image_id) : null;
  return (
    <div className="flex flex-col gap-2 text-sm" data-testid="image-generate-execution">
      <p className="flex flex-wrap items-center gap-2">
        {copy.status}
        <StatusPill
          domain="connectorWrite"
          status={execution.status}
          label={copy.statuses[execution.status] ?? execution.status}
        />
      </p>
      {execution.outcome ? (
        <p className={execution.outcome === "done" ? "" : "text-destructive"}>
          {copy.outcome[execution.outcome] ?? execution.outcome}
        </p>
      ) : null}
      {execution.status === "unknown_outcome" ? (
        <p role="alert" className="font-medium text-danger">
          {tr.connectors.unknownOutcomeNote}
        </p>
      ) : null}
      {src ? (
        <figure className="flex flex-col gap-1">
          <a href={src} target="_blank" rel="noopener noreferrer" className="block max-w-full">
            {/* eslint-disable-next-line @next/next/no-img-element -- a private, uncached BFF image */}
            <img
              src={src}
              alt={copy.alt}
              loading="lazy"
              referrerPolicy="no-referrer"
              className="max-h-96 max-w-full rounded-md border"
              data-testid="image-generate-image"
            />
          </a>
          <figcaption className="flex flex-col gap-0.5 text-xs text-muted-foreground">
            {execution.width && execution.height ? (
              <span>
                {copy.result(
                  execution.width,
                  execution.height,
                  execution.provider ?? "",
                  formatUsd(execution.cost),
                )}
              </span>
            ) : null}
            <span>{copy.ownerOnly}</span>
            <Link href="/media" className="underline underline-offset-4">
              {copy.openMedia}
            </Link>
          </figcaption>
        </figure>
      ) : null}
    </div>
  );
}

function pollInterval(request: ApiApprovalRequest): number | null {
  const status = imageExecution(request)?.status;
  return status === "pending" || status === "running" ? POLL_FAST_MS : null;
}

export const imageGenerateRenderer: ApprovalRenderer = {
  toolName: "image_generate",
  title: (request) => toolTitle(request.tool_name),
  Summary: ImageGenerateSummary,
  Execution: ImageGenerateExecutionLine,
  consequence: (_request, decision) => tr.approvals.consequence.image_generate[decision],
  pollInterval,
};
