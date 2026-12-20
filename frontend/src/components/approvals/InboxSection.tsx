"use client";

import { useEffect, useRef } from "react";
import type { InfiniteData, UseInfiniteQueryResult } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import { ErrorState } from "@/components/ui/error-state";
import { Skeleton } from "@/components/ui/skeleton";
import { INBOX_ITEM_ATTRIBUTE } from "@/components/approvals/ApprovalCard";
import { tr } from "@/lib/i18n/tr";
import type { ApiApprovalRequest, ApiApprovalRequestPage } from "@/types/api";

const copy = tr.approvals.inbox;

export type InboxPages = InfiniteData<ApiApprovalRequestPage, string | null>;

/**
 * One titled list of the inbox with its own loading, error, empty and "Daha
 * fazla göster" states: a failure in one section never hides the other or
 * reads as "none".
 */
export function InboxSection({
  id,
  title,
  empty,
  query,
  rows,
  remaining,
  renderCard,
}: {
  id: string;
  title: string;
  empty: string;
  query: UseInfiniteQueryResult<InboxPages>;
  rows: ApiApprovalRequest[];
  /** Matching requests that are not loaded yet. */
  remaining: number;
  renderCard: (request: ApiApprovalRequest) => React.ReactNode;
}) {
  const sectionRef = useRef<HTMLElement>(null);
  const moreRef = useRef<HTMLButtonElement>(null);
  // What was on screen when "Daha fazla göster" was pressed.
  const pressed = useRef<{ pages: number; ids: Set<string> } | null>(null);
  const { isFetchingNextPage, isFetchNextPageError, hasNextPage } = query;
  const pageCount = query.data?.pages.length ?? 0;

  function loadMore() {
    if (isFetchingNextPage) return;
    pressed.current = { pages: pageCount, ids: new Set(rows.map((row) => row.id)) };
    void query.fetchNextPage();
  }

  // Focus moves on to the first new card (the button may be gone by then),
  // unless the owner has already moved it somewhere else. After a failure it
  // stays on the button.
  useEffect(() => {
    const before = pressed.current;
    if (before === null || isFetchingNextPage) return;
    if (isFetchNextPageError) pressed.current = null;
    if (isFetchNextPageError || pageCount <= before.pages) return;
    pressed.current = null;
    const active = document.activeElement;
    if (active !== null && active !== document.body && active !== moreRef.current) return;
    const section = sectionRef.current;
    const firstNew = rows.findIndex((row) => !before.ids.has(row.id));
    const items = section?.querySelectorAll<HTMLElement>(`[${INBOX_ITEM_ATTRIBUTE}]`);
    (items?.[firstNew] ?? section?.querySelector<HTMLElement>("h2"))?.focus();
  }, [rows, pageCount, isFetchingNextPage, isFetchNextPageError]);

  return (
    <section ref={sectionRef} aria-labelledby={id} className="flex flex-col gap-3">
      <h2 id={id} tabIndex={-1} className="text-lg font-medium tracking-tight outline-none">
        {title}
      </h2>
      {query.isError && !query.data ? (
        <ErrorState
          error={query.error}
          title={copy.loadFailed}
          onRetry={() => void query.refetch()}
          retrying={query.isFetching}
        />
      ) : query.isPending ? (
        <div className="flex flex-col gap-3">
          <Skeleton className="h-24 w-full" />
          <Skeleton className="h-24 w-full" />
        </div>
      ) : (
        <>
          {rows.length > 0 ? (
            <div className="flex flex-col gap-3">{rows.map(renderCard)}</div>
          ) : hasNextPage ? null : (
            <p className="text-sm text-muted-foreground">{empty}</p>
          )}
          {isFetchNextPageError ? (
            <ErrorState error={query.error} title={copy.loadMoreFailed} />
          ) : null}
          {hasNextPage ? (
            <div className="flex flex-wrap items-center gap-3">
              {/* aria-disabled, not disabled: a disabled button loses focus. */}
              <Button
                ref={moreRef}
                variant="outline"
                onClick={loadMore}
                aria-disabled={isFetchingNextPage}
                aria-describedby={remaining > 0 ? `${id}-remaining` : undefined}
              >
                {isFetchingNextPage ? copy.loadingMore : copy.loadMore}
              </Button>
              {remaining > 0 ? (
                <span id={`${id}-remaining`} className="text-sm text-muted-foreground">
                  {copy.remaining(remaining)}
                </span>
              ) : null}
            </div>
          ) : pageCount > 1 ? (
            <p role="status" className="text-sm text-muted-foreground">
              {copy.allShown}
            </p>
          ) : null}
        </>
      )}
    </section>
  );
}
