"use client";

import { useState } from "react";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { errorMessage } from "@/lib/api-client";
import {
  clearWebhookSecret,
  rotateWebhookSecret,
  type FlowSummary,
  type WebhookSecret,
} from "@/lib/api/flows";
import { formatDateTime } from "@/lib/format/relative-time";

/**
 * The webhook secret (ADR-019 decision 10). A new secret is shown once,
 * in this component's state only: it is never stored in the browser and
 * the server never returns it again. Making a new one invalidates the old.
 */
export function WebhookPanel({
  flow,
  onChanged,
}: {
  flow: FlowSummary;
  onChanged: (notice: string) => Promise<void>;
}) {
  const [shown, setShown] = useState<WebhookSecret | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const isWebhook = flow.approved_version?.trigger.kind === "webhook";

  async function rotate() {
    setBusy(true);
    setError(null);
    try {
      const secret = await rotateWebhookSecret(flow.id);
      setShown(secret);
      await onChanged("Yeni webhook sırrı oluşturuldu; eskisi artık geçersiz.");
    } catch (err) {
      setError(errorMessage(err, "Webhook sırrı oluşturulamadı. Sunucuda FRIDAY_CREDENTIAL_KEY tanımlı mı?"));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="flex flex-col gap-2 text-sm" data-testid="flow-webhook">
      <p className="text-muted-foreground">
        {flow.webhook_configured && flow.webhook_secret_set_at
          ? `Sır tanımlı (${formatDateTime(flow.webhook_secret_set_at)}).`
          : "Sır tanımlı değil."}{" "}
        {isWebhook
          ? "Onaylı sürüm webhook ile tetikleniyor."
          : "Onaylı sürüm webhook ile tetiklenmiyor; sır tek başına bir çalışma başlatmaz."}
      </p>
      {error ? (
        <Alert variant="destructive">
          <AlertDescription>{error}</AlertDescription>
        </Alert>
      ) : null}
      {shown ? (
        <div className="flex flex-col gap-1 rounded-md border border-warning/40 bg-warning-muted p-3" data-testid="flow-webhook-secret">
          <p className="font-medium">Bu sır yalnızca şimdi gösteriliyor. Kopyalayıp güvenli bir yere kaydet.</p>
          <code className="break-all font-mono text-xs select-all">{shown.secret}</code>
          <p className="text-xs text-muted-foreground">
            Adres: <code className="font-mono">{shown.url}</code> (yalnızca bu Mac&apos;teki Friday sunucusunda).
            Her çağrı <code className="font-mono">X-Friday-Timestamp</code> (Unix saniye) ve{" "}
            <code className="font-mono">X-Friday-Signature</code> başlıklarını taşımalı: imza,{" "}
            <code className="font-mono">&quot;zaman.gövde&quot;</code> üzerinde bu sırla HMAC-SHA256 (hex).
          </p>
          <div>
            <Button type="button" size="sm" variant="outline" onClick={() => setShown(null)}>
              Kaydettim, gizle
            </Button>
          </div>
        </div>
      ) : null}
      <div className="flex flex-wrap gap-2">
        <Button type="button" size="sm" variant="outline" disabled={busy} onClick={() => void rotate()}>
          {flow.webhook_configured ? "Yeni sır oluştur" : "Sır oluştur"}
        </Button>
        {flow.webhook_configured ? (
          <ConfirmDialog
            trigger={
              <Button type="button" size="sm" variant="ghost" disabled={busy}>
                Sırrı kaldır
              </Button>
            }
            title="Webhook sırrı kaldırılsın mı?"
            description="Bu akışa gelen webhook çağrıları artık reddedilir. İstediğinde yeni bir sır oluşturabilirsin."
            confirmLabel="Kaldır"
            errorFallback="Sır kaldırılamadı."
            onConfirm={async () => {
              await clearWebhookSecret(flow.id);
              setShown(null);
              await onChanged("Webhook sırrı kaldırıldı.");
            }}
          />
        ) : null}
      </div>
    </div>
  );
}
