"use client";

import { useId, useRef, useState } from "react";
import Link from "next/link";
import { BellOff, CircleCheck } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardFooter, CardHeader, CardTitle } from "@/components/ui/card";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import type { IntentDraft } from "@/components/chat/drafts";
import { ApiError, apiPostJson, errorMessage } from "@/lib/api-client";
import { tr } from "@/lib/i18n/tr";
import type { ApiIntentDraftConfirmed } from "@/types/api";

export type { IntentDraft };

const MAX_TTL_HOURS = 720;
const LABEL_MAX = 120;

/**
 * Confirm/discard card for a `standing_intent` chat turn (Phase 18 D6,
 * ADR-022 decision 5), live from the stream or rebuilt from the persisted
 * message. Confirm posts only `label` and `ttl_hours`; the kind, subject and
 * condition stay the server's stored draft, re-validated there. A draft is
 * confirmed at most once (`intent.draft_already_confirmed`). Confirm-class:
 * no approval card, and the intent itself only ever produces a notice.
 *
 * `subjectLabel` is data -- it may be a device's self-chosen name -- and is
 * rendered as plain text only. When the heartbeat is off the card says the
 * notice would not arrive (the intent still shows on /journey).
 */
export function IntentDraftCard({
  draft,
  confirmedIntentId,
  onConfirmed,
  onAlreadyConfirmed,
  onDiscard,
}: {
  draft: IntentDraft;
  confirmedIntentId: string | null;
  onConfirmed: (intent: ApiIntentDraftConfirmed) => void;
  onAlreadyConfirmed: () => void;
  onDiscard: () => void;
}) {
  const [label, setLabel] = useState(draft.label);
  const [ttl, setTtl] = useState(String(draft.ttlHours));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [noticesEnabled, setNoticesEnabled] = useState<boolean | null>(draft.noticesEnabled);
  const busyRef = useRef(false);
  const labelId = useId();
  const ttlId = useId();
  const copy = tr.chat.intentDraft;

  if (confirmedIntentId) {
    return (
      <div
        data-testid="intent-draft-confirmed"
        className="flex flex-col gap-1 rounded-lg border border-success/30 bg-success-muted px-3 py-2 text-sm"
      >
        <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
          <CircleCheck aria-hidden className="size-4 shrink-0 text-success" />
          <span className="font-medium">{copy.created}</span>
          <span className="min-w-0 truncate text-muted-foreground">{label}</span>
          <Link
            href={`/journey/${encodeURIComponent(confirmedIntentId)}`}
            className="ml-auto text-primary underline underline-offset-4"
          >
            {copy.openJourney}
          </Link>
        </div>
        {noticesEnabled === false ? (
          <p className="flex items-center gap-1 text-muted-foreground">
            <BellOff aria-hidden className="size-4 shrink-0" />
            {copy.noDelivery}
          </p>
        ) : null}
      </div>
    );
  }

  const ttlNumber = Number(ttl);
  const ttlValid = Number.isInteger(ttlNumber) && ttlNumber >= 1 && ttlNumber <= MAX_TTL_HOURS;
  const labelValid = label.trim().length > 0 && label.length <= LABEL_MAX;

  async function handleConfirm() {
    if (busyRef.current || !ttlValid || !labelValid) return;
    busyRef.current = true;
    setBusy(true);
    setError(null);
    try {
      const intent = await apiPostJson<ApiIntentDraftConfirmed>(
        `/api/assistant/intent-drafts/${encodeURIComponent(draft.sourceMessageId)}/confirm`,
        { label: label.trim(), ttl_hours: ttlNumber },
      );
      setNoticesEnabled(intent.notices_enabled);
      onConfirmed(intent);
    } catch (err) {
      if (err instanceof ApiError && err.code === "intent.draft_already_confirmed") {
        onAlreadyConfirmed();
      } else {
        setError(errorMessage(err, copy.failed));
      }
    } finally {
      busyRef.current = false;
      setBusy(false);
    }
  }

  return (
    <Card size="sm" data-testid="intent-draft-card">
      <CardHeader>
        <CardTitle>{copy.title}</CardTitle>
      </CardHeader>
      <CardContent className="flex flex-col gap-2">
        {error ? (
          <Alert variant="destructive" role="alert">
            <AlertDescription>{error}</AlertDescription>
          </Alert>
        ) : null}
        <p className="text-sm text-muted-foreground">{copy.hint}</p>
        <p className="text-sm">
          <span className="text-muted-foreground">{copy.watching}: </span>
          <span data-testid="intent-draft-subject">{draft.subjectLabel || copy.anySubject}</span>
        </p>
        {draft.condition ? (
          <p className="text-sm">
            <span className="text-muted-foreground">{copy.condition}: </span>
            {/* The backend's Turkish phrase, never the raw `status=failed`. */}
            <span data-testid="intent-draft-condition">
              {draft.conditionLabel || draft.condition}
            </span>
          </p>
        ) : null}
        <div className="flex flex-col gap-1">
          <Label htmlFor={labelId}>{copy.labelField}</Label>
          <Input
            id={labelId}
            value={label}
            maxLength={LABEL_MAX}
            onChange={(event) => setLabel(event.target.value)}
            aria-invalid={!labelValid}
            disabled={busy}
          />
        </div>
        <div className="flex flex-col gap-1">
          <Label htmlFor={ttlId}>{copy.ttlField}</Label>
          <Input
            id={ttlId}
            type="number"
            inputMode="numeric"
            min={1}
            max={MAX_TTL_HOURS}
            value={ttl}
            onChange={(event) => setTtl(event.target.value)}
            aria-invalid={!ttlValid}
            disabled={busy}
          />
        </div>
        {noticesEnabled === false ? (
          <p className="flex items-center gap-1 text-sm text-muted-foreground" role="note">
            <BellOff aria-hidden className="size-4 shrink-0" />
            {copy.noDelivery}
          </p>
        ) : null}
      </CardContent>
      <CardFooter className="flex justify-end gap-2">
        <Button variant="outline" size="sm" onClick={onDiscard} disabled={busy}>
          {copy.discard}
        </Button>
        <Button
          size="sm"
          onClick={() => void handleConfirm()}
          disabled={busy || !ttlValid || !labelValid}
        >
          {busy ? copy.confirming : copy.confirm}
        </Button>
      </CardFooter>
    </Card>
  );
}
