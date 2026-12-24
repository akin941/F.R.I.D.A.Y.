"use client";

import { useEffect, useState } from "react";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Label } from "@/components/ui/label";
import {
  codeLabel,
  fetchFlows,
  flowErrorMessage,
  updateFlow,
  type FlowSummary,
} from "@/lib/api/flows";

/**
 * "Hata akışı" (Phase 20 D4, ADR-024 decision 4): the flow of this
 * workspace that runs when an unattended run of this flow fails. Any live
 * flow may be chosen; one whose approved version lacks the `error` trigger
 * is shown with the server's warning (its failures are dropped until it is
 * approved as an error flow), never refused here.
 */
export function ErrorFlowPanel({
  flow,
  onChanged,
}: {
  flow: FlowSummary;
  onChanged: (notice: string) => Promise<void>;
}) {
  const [options, setOptions] = useState<FlowSummary[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let alive = true;
    fetchFlows(flow.workspace)
      .then((data) => {
        if (alive) setOptions(data.flows.filter((other) => other.id !== flow.id));
      })
      .catch(() => {
        if (alive) setOptions([]);
      });
    return () => {
      alive = false;
    };
  }, [flow.workspace, flow.id]);

  async function choose(value: string) {
    setBusy(true);
    setError(null);
    try {
      await updateFlow(flow.id, { error_flow: value || null });
      await onChanged(value ? "Hata akışı ayarlandı." : "Hata akışı kaldırıldı.");
    } catch (err) {
      setError(flowErrorMessage(err, "Hata akışı kaydedilemedi."));
    } finally {
      setBusy(false);
    }
  }

  const current = flow.error_flow ?? "";
  const known = options?.some((other) => other.id === current) ?? false;

  return (
    <div className="flex flex-col gap-2" data-testid="flow-error-flow">
      <Label htmlFor="flow-error-flow-select">Hata akışı</Label>
      <select
        id="flow-error-flow-select"
        className="h-9 max-w-sm rounded-md border bg-background px-2 text-sm"
        value={current}
        disabled={busy || options === null}
        onChange={(event) => void choose(event.target.value)}
      >
        <option value="">Yok</option>
        {current && !known ? <option value={current}>Bilinmeyen akış</option> : null}
        {(options ?? []).map((other) => (
          <option key={other.id} value={other.id}>
            {other.name}
            {other.approved_version?.trigger.kind === "error" ? "" : " (hata tetikleyicisi yok)"}
          </option>
        ))}
      </select>
      <p className="text-muted-foreground">
        Bu akışın gözetimsiz bir çalışması (zamanlama, webhook, olay) başarısız olursa seçtiğin
        akış çalışır; girdisi yalnızca akış adı, kimlikler ve hata kodudur. Seçilen akışın onaylı
        sürümünün tetikleyicisi {'{"kind": "error"}'} olmalı. Elle çalıştırma, iptal ve bir hata
        akışının kendi hatası hiçbir hata akışını tetiklemez.
      </p>
      {current && flow.error_flow_warning ? (
        <p role="status" className="text-warning" data-testid="flow-error-flow-warning">
          {codeLabel(flow.error_flow_warning)}
        </p>
      ) : null}
      {error ? (
        <Alert variant="destructive">
          <AlertDescription>{error}</AlertDescription>
        </Alert>
      ) : null}
    </div>
  );
}
