"use client";

import Link from "next/link";
import { codeLabel, type FlowSummary } from "@/lib/api/flows";

/**
 * Subflows on the flow page (Phase 21 D6, ADR-025): "Çağıranlar" -- the
 * flows whose approved version calls this one -- and the server's closed
 * warning about this flow's own `subflow` steps (`subflow_drift`,
 * `subflow_unavailable`, `subflow_not_callable`). Renders nothing when
 * there is neither.
 */
export function SubflowPanel({ flow }: { flow: FlowSummary }) {
  const callers = flow.called_by ?? [];
  const warning = flow.subflow_warning ?? "";
  if (callers.length === 0 && !warning) return null;
  return (
    <div className="flex flex-col gap-2" data-testid="flow-subflows">
      {callers.length > 0 ? (
        <section aria-labelledby="flow-called-by-heading" className="flex flex-col gap-1">
          <h3 id="flow-called-by-heading" className="font-medium">
            Çağıranlar
          </h3>
          <p className="text-muted-foreground">
            Bu akışı alt akış olarak çağıran onaylı akışlar. Bu akışı değiştirip yeniden onaylarsan
            onları da yeniden onaylaman gerekir.
          </p>
          <ul className="flex flex-col gap-1" aria-label="Çağıranlar">
            {callers.map((caller) => (
              <li key={caller.id}>
                <Link href={`/flows/${caller.id}`} className="underline underline-offset-2">
                  {caller.name}
                </Link>
              </li>
            ))}
          </ul>
        </section>
      ) : null}
      {warning ? (
        <p role="status" className="text-warning" data-testid="flow-subflow-warning">
          {codeLabel(warning)}
        </p>
      ) : null}
    </div>
  );
}
