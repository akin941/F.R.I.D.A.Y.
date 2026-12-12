"use client";

import { useState } from "react";
import Link from "next/link";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, BellOff } from "lucide-react";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { ErrorState } from "@/components/ui/error-state";
import { PageHeader } from "@/components/ui/page-header";
import { Skeleton } from "@/components/ui/skeleton";
import { VIEW_SCROLL_ROOT } from "@/components/shell/view-scroll";
import { JourneyEditDialog } from "@/components/journey/JourneyEditDialog";
import { JOURNEY_QUERY_KEY } from "@/components/journey/JourneyView";
import {
  cancelIntent,
  fetchIntent,
  restoreIntent,
  type JourneyItem,
  type StandingIntent,
} from "@/lib/api/journey";
import { ApiError, errorMessage } from "@/lib/api-client";
import { formatDateTime } from "@/lib/format/relative-time";
import { tr } from "@/lib/i18n/tr";
import { cn } from "@/lib/utils";

const copy = tr.journey;

function asItem(intent: StandingIntent): JourneyItem {
  return {
    kind: "intent",
    id: intent.id,
    title: intent.label,
    happened_at: intent.created_at,
    event: "created",
    origin: intent.origin,
    target_id: intent.id,
    link: `/journey/${intent.id}`,
    state: intent.deleted_at ? "trashed" : intent.status,
    personal: false,
    actions: [],
  };
}

/**
 * `/journey/<id>` (Phase 18 D6/D7): one standing intent -- what it watches,
 * its condition (the Turkish phrase), its status and times -- with edit
 * (active only), cancel (= trash, behind an AlertDialog naming it) and
 * restore. The chat draft card and the `intents.fired` notice link here.
 * `subject_label` is data (it may be a device's self-chosen name): plain
 * text only.
 */
export function IntentDetailView({ intentId }: { intentId: string }) {
  const queryClient = useQueryClient();
  const [restoring, setRestoring] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const key = ["intents", intentId] as const;
  const query = useQuery({ queryKey: key, queryFn: () => fetchIntent(intentId), retry: false });

  function refresh() {
    void queryClient.invalidateQueries({ queryKey: key });
    void queryClient.invalidateQueries({ queryKey: JOURNEY_QUERY_KEY });
  }

  async function restore() {
    setRestoring(true);
    setError(null);
    try {
      await restoreIntent(intentId);
      refresh();
    } catch (err) {
      setError(errorMessage(err, copy.restoreFailed));
    } finally {
      setRestoring(false);
    }
  }

  const back = (
    <Link
      href="/journey"
      className="flex items-center gap-1 text-sm text-muted-foreground underline-offset-4 hover:underline"
    >
      <ArrowLeft aria-hidden className="size-4" />
      {copy.intent.back}
    </Link>
  );

  if (query.isPending) {
    return (
      <div className={cn(VIEW_SCROLL_ROOT, "gap-4 p-6")}>
        {back}
        <Skeleton className="h-24 w-full" />
      </div>
    );
  }
  if (query.isError) {
    const missing = query.error instanceof ApiError && query.error.status === 404;
    return (
      <div className={cn(VIEW_SCROLL_ROOT, "gap-4 p-6")}>
        {back}
        {missing ? (
          <p className="text-sm text-muted-foreground">{copy.intent.notFound}</p>
        ) : (
          <ErrorState
            error={query.error}
            title={copy.intent.loadFailed}
            onRetry={() => void query.refetch()}
            retrying={query.isFetching}
          />
        )}
      </div>
    );
  }

  const intent = query.data;
  const trashed = intent.deleted_at !== null;
  const state = trashed ? "trashed" : intent.status;
  const rows: [string, string][] = [
    [copy.intent.kind, intent.kind_label],
    [copy.intent.subject, intent.subject_label || copy.intentForm.anySubject],
    [copy.intent.condition, intent.condition_label || copy.intentForm.anyCondition],
    [copy.intent.status, copy.states[state] ?? state],
    [copy.intent.origin, copy.origins[intent.origin] ?? intent.origin],
    [copy.intent.createdAt, formatDateTime(intent.created_at)],
    [copy.intent.expiresAt, formatDateTime(intent.expires_at)],
  ];
  if (intent.fired_at) rows.push([copy.intent.firedAt, formatDateTime(intent.fired_at)]);
  if (intent.deleted_at) rows.push([copy.intent.deletedAt, formatDateTime(intent.deleted_at)]);

  return (
    <div className={cn(VIEW_SCROLL_ROOT, "gap-6 p-6")}>
      {back}
      <PageHeader
        title={intent.label}
        description={copy.kindLabel.intent}
        actions={
          <>
            {!trashed && intent.status === "active" ? (
              <JourneyEditDialog item={asItem(intent)} onSaved={refresh} />
            ) : null}
            {!trashed ? (
              <ConfirmDialog
                trigger={
                  <Button variant="outline" size="sm">
                    {copy.forget}
                  </Button>
                }
                title={copy.forgetTitle(copy.kindLabel.intent)}
                description={copy.forgetDescription.intent(intent.label)}
                confirmLabel={copy.forgetConfirm}
                busyLabel={copy.forgetting}
                errorFallback={copy.forgetFailed}
                onConfirm={async () => {
                  await cancelIntent(intentId);
                  refresh();
                }}
              />
            ) : (
              <Button
                variant="outline"
                size="sm"
                onClick={() => void restore()}
                disabled={restoring}
              >
                {restoring ? copy.restoring : copy.restore}
              </Button>
            )}
          </>
        }
      />
      {intent.notices_enabled === false && intent.status === "active" && !trashed ? (
        <Alert role="status">
          <AlertDescription className="flex items-center gap-2">
            <BellOff aria-hidden className="size-4 shrink-0" />
            {copy.noDelivery}
          </AlertDescription>
        </Alert>
      ) : null}
      {error ? (
        <Alert variant="destructive" role="alert">
          <AlertDescription>{error}</AlertDescription>
        </Alert>
      ) : null}
      <dl className="grid grid-cols-[max-content_1fr] gap-x-4 gap-y-2 text-sm">
        {rows.map(([term, value]) => (
          <div key={term} className="contents">
            <dt className="text-muted-foreground">{term}</dt>
            <dd className="min-w-0 break-words" data-testid={`intent-${term}`}>
              {value}
            </dd>
          </div>
        ))}
      </dl>
    </div>
  );
}
