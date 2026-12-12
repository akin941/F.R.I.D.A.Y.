"use client";

import { useState } from "react";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { codeLabel, flowErrorMessage, resetPoll, type FlowSummary } from "@/lib/api/flows";
import { formatDateTime, formatRelativeTime } from "@/lib/format/relative-time";

/**
 * A poll trigger's state (Phase 20 D5, ADR-024 decision 5): when it last
 * polled, its closed outcome code and consecutive failures -- never an
 * item; before the first baseline, the last failed poll's code. "Sıfırla" forgets the seen items; the next poll (due at once)
 * records a new baseline and starts no run.
 */
export function PollPanel({
  flow,
  onChanged,
}: {
  flow: FlowSummary;
  onChanged: (notice: string) => Promise<void>;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  if (flow.approved_version?.trigger.kind !== "poll") return null;
  const state = flow.poll_state ?? null;

  async function reset() {
    setBusy(true);
    setError(null);
    try {
      await resetPoll(flow.id);
      await onChanged("Yoklama sıfırlandı: bir sonraki yoklama yeni bir başlangıç alır.");
    } catch (err) {
      setError(flowErrorMessage(err, "Yoklama sıfırlanamadı."));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="flex flex-col gap-2" data-testid="flow-poll">
      {state ? (
        <p data-testid="flow-poll-state">
          {"Son yoklama "}
          {state.last_polled_at ? (
            <time dateTime={state.last_polled_at} title={formatDateTime(state.last_polled_at)}>
              {formatRelativeTime(state.last_polled_at)}
            </time>
          ) : (
            "yok"
          )}
          {state.last_outcome ? ` · ${codeLabel(state.last_outcome)}` : null}
          {state.failures ? ` · art arda ${state.failures} hata` : null}
        </p>
      ) : (
        <p className="text-muted-foreground" data-testid="flow-poll-state">
          Henüz başlangıç alınmadı: ilk yoklama mevcut öğeleri kaydeder, çalışma başlatmaz.
          {flow.poll_failure ? ` Son yoklama başarısız: ${codeLabel(flow.poll_failure)}.` : null}
        </p>
      )}
      <p className="text-muted-foreground">
        Yeni öğeler güvenilmeyen veridir: bir çalışmayı başlatabilir, ne yapılacağını seçemez.
      </p>
      <div>
        <Button type="button" variant="outline" disabled={busy || !state} onClick={() => void reset()}>
          Sıfırla
        </Button>
      </div>
      {error ? (
        <Alert variant="destructive">
          <AlertDescription>{error}</AlertDescription>
        </Alert>
      ) : null}
    </div>
  );
}
