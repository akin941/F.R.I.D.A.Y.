"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { useInfiniteQuery, useQueryClient } from "@tanstack/react-query";
import { BellOff, Route } from "lucide-react";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { EmptyState } from "@/components/ui/empty-state";
import { ErrorState } from "@/components/ui/error-state";
import { Input } from "@/components/ui/input";
import { PageHeader } from "@/components/ui/page-header";
import { Skeleton } from "@/components/ui/skeleton";
import { VIEW_SCROLL_ROOT } from "@/components/shell/view-scroll";
import { IntentFormDialog } from "@/components/journey/IntentFormDialog";
import { JourneyEditDialog } from "@/components/journey/JourneyEditDialog";
import { fetchJourney, journeyAction, type JourneyItem } from "@/lib/api/journey";
import { errorMessage } from "@/lib/api-client";
import { formatDateTime, formatRelativeTime } from "@/lib/format/relative-time";
import { tr } from "@/lib/i18n/tr";
import { JOURNEY_KINDS, type JourneyKind } from "@/lib/journey";
import { cn } from "@/lib/utils";

const copy = tr.journey;

export const JOURNEY_QUERY_KEY = ["journey"] as const;
/** The title search waits this long after the last keystroke. */
export const SEARCH_DEBOUNCE_MS = 300;

/**
 * `/journey` (Phase 18 D7, ADR-022): everything Friday learned on one
 * timeline -- approved skill versions (with their origin: owner, upload,
 * curator, playbook, experience, /öğren), approved memories, approved
 * learned facts and standing intents -- with kind chips and a search over
 * titles. Titles only, never content; a private memory never appears; an
 * item from a `personal_data` conversation carries the "kişisel" badge.
 *
 * Actions go one item at a time to the owning app's reversible service:
 * forget (archive / trash) behind an AlertDialog naming the item, restore,
 * and edit (a skill opens the `/skills` editor). No bulk forget and no
 * delete: permanent purge stays the gated trash view.
 */
export function JourneyView() {
  const queryClient = useQueryClient();
  const [kind, setKind] = useState<JourneyKind | null>(null);
  const [search, setSearch] = useState("");
  const [noDelivery, setNoDelivery] = useState(false);
  const [q, setQ] = useState("");

  useEffect(() => {
    const timer = setTimeout(() => setQ(search.trim()), SEARCH_DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [search]);

  const journey = useInfiniteQuery({
    queryKey: [...JOURNEY_QUERY_KEY, kind ?? "all", q],
    queryFn: ({ pageParam }) => fetchJourney({ kind, q, before: pageParam }),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.next,
  });

  const items = journey.data?.pages.flatMap((page) => page.items) ?? [];

  function refresh() {
    void queryClient.invalidateQueries({ queryKey: JOURNEY_QUERY_KEY });
  }

  return (
    <div className={cn(VIEW_SCROLL_ROOT, "gap-6 p-6")}>
      <PageHeader
        title={copy.title}
        description={copy.description}
        actions={
          <IntentFormDialog
            onCreated={(intent) => {
              setNoDelivery(intent.notices_enabled === false);
              refresh();
            }}
          />
        }
      />

      {noDelivery ? (
        <Alert role="status">
          <AlertDescription className="flex items-center gap-2">
            <BellOff aria-hidden className="size-4 shrink-0" />
            {copy.noDelivery}
          </AlertDescription>
        </Alert>
      ) : null}

      <div className="flex flex-col gap-3">
        <div role="group" aria-label={copy.title} className="flex flex-wrap gap-2">
          {[null, ...JOURNEY_KINDS].map((value) => (
            <Button
              key={value ?? "all"}
              size="sm"
              variant={kind === value ? "default" : "outline"}
              aria-pressed={kind === value}
              onClick={() => setKind(value)}
            >
              {value ? copy.kinds[value] : copy.kinds.all}
            </Button>
          ))}
        </div>
        <Input
          type="search"
          aria-label={copy.search}
          placeholder={copy.search}
          value={search}
          maxLength={100}
          onChange={(event) => setSearch(event.target.value)}
          className="max-w-sm"
        />
      </div>

      {journey.isError && !journey.data ? (
        <ErrorState
          error={journey.error}
          title={copy.loadFailed}
          onRetry={() => void journey.refetch()}
          retrying={journey.isFetching}
        />
      ) : journey.isPending ? (
        <div className="flex flex-col gap-3">
          <Skeleton className="h-16 w-full" />
          <Skeleton className="h-16 w-full" />
        </div>
      ) : items.length === 0 ? (
        <EmptyState icon={Route} title={kind || q ? copy.emptyFiltered : copy.empty} />
      ) : (
        <>
          <ol className="flex flex-col gap-2" aria-label={copy.title}>
            {items.map((item) => (
              <JourneyRow key={`${item.kind}:${item.id}`} item={item} onChanged={refresh} />
            ))}
          </ol>
          {journey.hasNextPage ? (
            <Button
              variant="outline"
              className="self-start"
              onClick={() => void journey.fetchNextPage()}
              disabled={journey.isFetchingNextPage}
            >
              {journey.isFetchingNextPage ? copy.loadingMore : copy.loadMore}
            </Button>
          ) : null}
        </>
      )}
    </div>
  );
}

function originText(item: JourneyItem) {
  const origin = copy.origins[item.origin] ?? item.origin;
  if (item.kind === "skill" && item.proposer && item.proposer !== item.origin) {
    return `${origin} · ${copy.origins[item.proposer] ?? item.proposer}`;
  }
  return origin;
}

export function JourneyRow({ item, onChanged }: { item: JourneyItem; onChanged: () => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const kindLabel = copy.kindLabel[item.kind];

  async function restore() {
    setBusy(true);
    setError(null);
    try {
      await journeyAction(item.kind, item.id, "restore");
      onChanged();
    } catch (err) {
      setError(errorMessage(err, copy.restoreFailed));
    } finally {
      setBusy(false);
    }
  }

  return (
    <li
      data-testid={`journey-${item.kind}-${item.id}`}
      className="flex flex-col gap-2 rounded-lg border p-3"
    >
      <div className="flex flex-wrap items-start gap-3">
        <div className="flex min-w-0 flex-1 flex-col gap-1">
          <div className="flex flex-wrap items-center gap-2">
            <Badge variant="secondary">{kindLabel}</Badge>
            <Link
              href={item.link}
              className="font-medium break-words underline-offset-4 hover:underline"
            >
              {item.title}
            </Link>
            {item.kind === "skill" && item.version ? (
              <span className="text-xs text-muted-foreground">{copy.version(item.version)}</span>
            ) : null}
            {item.personal ? (
              <Badge variant="outline" title={copy.personalHint}>
                {copy.personal}
              </Badge>
            ) : null}
          </div>
          <span className="flex flex-wrap gap-x-3 text-xs text-muted-foreground">
            <span title={formatDateTime(item.happened_at)}>
              {copy.events[item.event]} {formatRelativeTime(item.happened_at)}
            </span>
            <span>{originText(item)}</span>
            <span>{copy.states[item.state] ?? item.state}</span>
          </span>
        </div>
        <div className="flex flex-wrap gap-2">
          {item.actions.includes("edit") ? (
            item.kind === "skill" ? (
              <Button asChild variant="outline" size="sm">
                <Link href={`/skills/${encodeURIComponent(item.target_id)}`}>
                  {copy.editInSkills}
                </Link>
              </Button>
            ) : (
              <JourneyEditDialog item={item} onSaved={onChanged} />
            )
          ) : null}
          {item.actions.includes("forget") ? (
            <ConfirmDialog
              trigger={
                <Button variant="outline" size="sm" aria-label={`${copy.forget}: ${item.title}`}>
                  {copy.forget}
                </Button>
              }
              title={copy.forgetTitle(kindLabel)}
              description={copy.forgetDescription[item.kind](item.title)}
              confirmLabel={copy.forgetConfirm}
              busyLabel={copy.forgetting}
              errorFallback={copy.forgetFailed}
              onConfirm={async () => {
                await journeyAction(item.kind, item.id, "forget");
                onChanged();
              }}
            />
          ) : null}
          {item.actions.includes("restore") ? (
            <Button
              variant="outline"
              size="sm"
              onClick={() => void restore()}
              disabled={busy}
              aria-label={`${copy.restore}: ${item.title}`}
            >
              {busy ? copy.restoring : copy.restore}
            </Button>
          ) : null}
        </div>
      </div>
      {error ? (
        <Alert variant="destructive" role="alert">
          <AlertDescription>{error}</AlertDescription>
        </Alert>
      ) : null}
    </li>
  );
}
