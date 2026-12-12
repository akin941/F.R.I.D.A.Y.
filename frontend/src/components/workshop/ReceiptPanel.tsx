"use client";

import { tr } from "@/lib/i18n/tr";
import { messageForError } from "@/lib/i18n/error-codes";
import { formatCount, formatUsd } from "@/lib/workshop/api";
import type { WorkshopReceipt } from "@/lib/workshop/types";

const copy = tr.workshop.receipt;

/**
 * The cost receipt (Phase 7 brief D5, D12): every model call of the build
 * (failed attempts and refusals included), per provider, with the build
 * total against the build cap and today's workspace spend against the
 * effective daily cap. All numbers come from the backend (ModelUsage).
 */
export function ReceiptPanel({ receipt }: { receipt: WorkshopReceipt }) {
  const caps = receipt.caps;
  return (
    <section aria-labelledby="workshop-receipt-heading" className="flex flex-col gap-3" data-testid="workshop-receipt">
      <h2 id="workshop-receipt-heading" className="text-base font-semibold">
        {copy.heading}
      </h2>
      <dl className="grid grid-cols-2 gap-x-4 gap-y-1 text-sm">
        <dt className="text-muted-foreground">{copy.buildTotal}</dt>
        <dd className="text-right font-medium tabular-nums" data-testid="workshop-receipt-total">
          {formatUsd(receipt.total_usd)}
        </dd>
        <dt className="text-muted-foreground">{copy.buildCap}</dt>
        <dd className="text-right tabular-nums">{formatUsd(caps.build_usd)}</dd>
        <dt className="text-muted-foreground">{copy.today}</dt>
        <dd className="text-right tabular-nums">{formatUsd(receipt.today_workspace_usd)}</dd>
        <dt className="text-muted-foreground">{copy.dailyCap}</dt>
        <dd className="text-right tabular-nums">{formatUsd(caps.effective_daily_usd ?? caps.daily_usd)}</dd>
      </dl>
      <p className="text-xs text-muted-foreground">{copy.callsToday(receipt.calls_today, caps.calls_per_day)}</p>
      {receipt.calls.length === 0 ? (
        <p className="text-sm text-muted-foreground">{copy.empty}</p>
      ) : (
        <ol className="flex flex-col gap-2">
          {receipt.calls.map((call, index) => (
            <li key={call.call ?? `row-${index}`} className="flex flex-col gap-1 rounded-md border p-2.5 text-sm">
              <div className="flex items-baseline justify-between gap-2">
                <span className="font-medium">
                  {tr.workshop.call.kinds[call.kind] ?? call.kind}
                  {call.status ? (
                    <span className="font-normal text-muted-foreground">
                      {" · "}
                      {tr.workshop.call.statuses[call.status] ?? call.status}
                    </span>
                  ) : null}
                </span>
                <span className="tabular-nums">{formatUsd(call.estimated_cost)}</span>
              </div>
              {call.error_code ? (
                <p className="text-xs text-destructive">{messageForError(call.error_code, 400)}</p>
              ) : null}
              <p className="text-xs text-muted-foreground">
                {[
                  // Phase 7b D9: a build started from a picture.
                  call.from_image ? copy.fromImage : "",
                  call.from_image && call.image_cloud_allowed ? copy.imageCloud : "",
                  call.prompt_version,
                  copy.attempts(call.attempts),
                  copy.tokens(formatCount(call.input_tokens), formatCount(call.output_tokens)),
                  copy.latency(formatCount(call.latency_ms)),
                ]
                  .filter(Boolean)
                  .join(" · ")}
              </p>
              {call.lines.length > 1 || (call.lines[0] && call.lines[0].error_types.length > 0) ? (
                <ul className="flex flex-col gap-0.5 border-l pl-2 text-xs text-muted-foreground">
                  {call.lines.map((line) => (
                    <li key={line.provider || "unknown"} className="flex justify-between gap-2">
                      <span>
                        {line.provider || copy.unknownProvider} · {copy.attempts(line.attempts)}
                        {line.error_types.length ? ` · ${line.error_types.join(", ")}` : ""}
                      </span>
                      <span className="tabular-nums">{formatUsd(line.estimated_cost)}</span>
                    </li>
                  ))}
                </ul>
              ) : call.lines[0]?.provider ? (
                <p className="text-xs text-muted-foreground">{call.lines[0].provider}</p>
              ) : null}
            </li>
          ))}
        </ol>
      )}
      {receipt.finishes && receipt.finishes.length > 0 ? (
        // Phase 7b D11: studio finishes are charged to the image budget (media's job).
        <div className="flex flex-col gap-1" data-testid="workshop-receipt-finishes">
          <h3 className="text-sm font-medium">{copy.finishesHeading}</h3>
          <ul className="flex flex-col gap-0.5 text-xs text-muted-foreground">
            {receipt.finishes.map((line) => (
              <li key={line.finish} className="flex justify-between gap-2">
                <span>
                  {copy.finishLine(
                    line.version,
                    tr.workshop.finish.styles[line.style] ?? line.style,
                    tr.workshop.finish.states[line.state] ?? line.state,
                  )}
                </span>
                <span className="tabular-nums">{formatUsd(line.cost)}</span>
              </li>
            ))}
          </ul>
        </div>
      ) : null}
      <p className="text-xs text-muted-foreground">{copy.estimate}</p>
    </section>
  );
}
