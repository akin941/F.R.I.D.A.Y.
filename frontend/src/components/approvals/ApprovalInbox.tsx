"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { useInfiniteQuery, useQueryClient, type QueryKey } from "@tanstack/react-query";
import { Button } from "@/components/ui/button";
import { PageHeader } from "@/components/ui/page-header";
import { Separator } from "@/components/ui/separator";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { ApprovalCard, INBOX_ITEM_ATTRIBUTE } from "@/components/approvals/ApprovalCard";
import { InboxSection, type InboxPages } from "@/components/approvals/InboxSection";
import {
  APPROVAL_STATUSES,
  APPROVAL_STATUS_LABELS,
  canDecideInRole,
} from "@/components/approvals/labels";
import { listPollInterval } from "@/components/approvals/polling";
import { RENDERED_TOOL_NAMES } from "@/components/approvals/renderers";
import { toolTitle } from "@/components/approvals/renderers/shared";
import { useWorkspace } from "@/contexts/workspace-context";
import { apiGetJson } from "@/lib/api-client";
import { tr } from "@/lib/i18n/tr";
import { queryKeys } from "@/lib/query/keys";
import { POLL_SLOW_MS, fastestPollInterval, pollWhile } from "@/lib/query/polling";
import type {
  ApiApprovalRequest,
  ApiApprovalRequestPage,
  ApprovalOrigin,
  ApprovalRequestedChannel,
} from "@/types/api";
import { VIEW_SCROLL_ROOT } from "@/components/shell/view-scroll";
import { cn } from "@/lib/utils";

const copy = tr.approvals.inbox;
const ALL = "all";
const ORIGINS: ApprovalOrigin[] = ["human", "agent", "harness", "flow", "mcp"];
const CHANNELS: ApprovalRequestedChannel[] = ["web", "cli", "telegram", "mcp", "system", "unknown"];

/** The inbox filters, each `"all"` or one exact value (server-side filters). */
export interface InboxFilters {
  status: string;
  tool: string;
  workspace: string;
  origin: string;
  requested_channel: string;
}

const NO_FILTERS: InboxFilters = {
  status: ALL,
  tool: ALL,
  workspace: ALL,
  origin: ALL,
  requested_channel: ALL,
};

/** Only the set filters, for the query key and the query string. */
function activeFilters(filters: InboxFilters): Record<string, string> {
  return Object.fromEntries(Object.entries(filters).filter(([, value]) => value !== ALL));
}

const PAGE_SIZE = 50;

function inboxUrl(filters: Record<string, string>, before: string | null): string {
  const query = new URLSearchParams({ scope: "all", ...filters, limit: String(PAGE_SIZE) });
  if (before) query.set("before", before);
  return `/api/approvals/requests?${query.toString()}`;
}

function rowsOf(data: InboxPages | undefined): ApiApprovalRequest[] {
  return data?.pages.flatMap((page) => page.results) ?? [];
}

/** The pending pages once `id` is decided. */
function withoutRow(data: InboxPages, id: string): InboxPages {
  if (!rowsOf(data).some((row) => row.id === id)) return data;
  return {
    ...data,
    pages: data.pages.map((page) => ({
      ...page,
      count: page.count - 1,
      results: page.results.filter((row) => row.id !== id),
    })),
  };
}

/** The history pages once `decided` joins them (the section sorts its rows). */
function withRow(data: InboxPages, decided: ApiApprovalRequest): InboxPages {
  if (rowsOf(data).some((row) => row.id === decided.id)) return data;
  return {
    ...data,
    pages: data.pages.map((page, index) => ({
      ...page,
      count: page.count + 1,
      results: index === 0 ? [decided, ...page.results] : page.results,
    })),
  };
}

/** One section's pages. A refetch reloads every loaded page in order, each
 * from the cursor of the one before it, so the rows stay gapless. The filters
 * are the query key, so a new filter starts from its own first page and a
 * cursor never crosses filters. */
function useInboxPages(
  filters: Record<string, string>,
  enabled: boolean,
  pollInterval: (rows: ApiApprovalRequest[]) => number | null,
) {
  return useInfiniteQuery<ApiApprovalRequestPage, Error, InboxPages, QueryKey, string | null>({
    queryKey: queryKeys.approvalInbox(filters),
    queryFn: ({ pageParam }) => apiGetJson<ApiApprovalRequestPage>(inboxUrl(filters, pageParam)),
    initialPageParam: null,
    getNextPageParam: (last) => last.next_cursor,
    enabled,
    refetchInterval: pollWhile<InboxPages>((data) => pollInterval(rowsOf(data))),
  });
}

function isTypingTarget(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  return (
    target.isContentEditable ||
    ["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName) ||
    target.getAttribute("role") === "combobox"
  );
}

/**
 * j / k move focus between the inbox's cards (their title links); Enter
 * on a focused link opens its detail as any link does. Navigation only --
 * there is deliberately no single-key approve or reject: a decision always
 * goes through its own dialog. Ignored while typing, with a modifier, or
 * while a dialog is open.
 */
function useInboxKeyboardNavigation(container: React.RefObject<HTMLElement | null>) {
  useEffect(() => {
    function onKeyDown(event: KeyboardEvent) {
      if (event.key !== "j" && event.key !== "k") return;
      if (event.metaKey || event.ctrlKey || event.altKey || event.shiftKey) return;
      if (isTypingTarget(event.target)) return;
      if (document.querySelector('[role="alertdialog"], [role="dialog"]')) return;
      const root = container.current;
      if (!root) return;
      const items = Array.from(root.querySelectorAll<HTMLElement>(`[${INBOX_ITEM_ATTRIBUTE}]`));
      if (items.length === 0) return;
      event.preventDefault();
      const current = items.indexOf(document.activeElement as HTMLElement);
      const next =
        current === -1
          ? event.key === "j"
            ? 0
            : items.length - 1
          : Math.min(items.length - 1, Math.max(0, current + (event.key === "j" ? 1 : -1)));
      const target = items[next];
      target?.focus();
      if (target && typeof target.scrollIntoView === "function") {
        target.scrollIntoView({ block: "nearest" });
      }
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [container]);
}

function FilterSelect({
  label,
  value,
  onChange,
  allLabel,
  options,
}: {
  label: string;
  value: string;
  onChange: (value: string) => void;
  allLabel: string;
  options: { value: string; label: string }[];
}) {
  return (
    <Select value={value} onValueChange={onChange}>
      <SelectTrigger aria-label={label} className="min-w-40">
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        <SelectItem value={ALL}>{allLabel}</SelectItem>
        {options.map((option) => (
          <SelectItem key={option.value} value={option.value}>
            {option.label}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}

/**
 * `/approvals` (Phase 4 branch 5): one inbox across every firm the owner
 * belongs to (`scope=all`; the backend's `for_actor()` limits rows to
 * memberships), each row labeled with its workspace. Filters by status,
 * tool, workspace, origin and requested channel (server-side). Pending
 * requests first, then the decided history, each paged on its own query: old
 * decisions never push a pending request out of sight, and the pending total
 * is the server's count, not the number of loaded cards. Each card links to
 * its routed detail (`/approvals/[requestId]`).
 */
export function ApprovalInbox() {
  const queryClient = useQueryClient();
  const { workspaces } = useWorkspace();
  const [filters, setFilters] = useState<InboxFilters>(NO_FILTERS);
  const listRef = useRef<HTMLDivElement>(null);
  useInboxKeyboardNavigation(listRef);

  const showPending = filters.status === ALL || filters.status === "pending";
  const showHistory = filters.status !== "pending";
  const active = activeFilters(filters);
  const pendingFilters = { ...active, status: "pending" };

  // Polls while something can still change on its own -- an in-flight
  // execution (fast/slow per tool) or a pending request (slow, for a
  // decision made elsewhere or the TTL) -- never while the tab is hidden.
  const pendingQuery = useInboxPages(pendingFilters, showPending, listPollInterval);
  const waiting = showPending && rowsOf(pendingQuery.data).length > 0;
  const historyFilters = {
    ...active,
    status: filters.status === ALL ? "decided" : filters.status,
  };
  const historyQuery = useInboxPages(
    historyFilters,
    showHistory,
    (rows) => fastestPollInterval([listPollInterval(rows), waiting ? POLL_SLOW_MS : null]),
  );

  // The two queries load apart, so a request decided between them can be in
  // both for a moment. A decision is final: the decided copy wins.
  const { pending, decided } = useMemo(() => {
    const decided = showHistory
      ? rowsOf(historyQuery.data).sort((a, b) => Date.parse(b.created_at) - Date.parse(a.created_at))
      : [];
    const decidedIds = new Set(decided.map((row) => row.id));
    const pending = showPending
      ? rowsOf(pendingQuery.data).filter((row) => !decidedIds.has(row.id))
      : [];
    return { pending, decided };
  }, [pendingQuery.data, historyQuery.data, showPending, showHistory]);

  // A request that left the pending list was decided or expired elsewhere:
  // the history may have polled just before that, and with nothing left
  // waiting it would not poll again. This restarts a history request still in
  // flight, whose answer may predate the decision.
  const filterKey = JSON.stringify(active);
  const lastPending = useRef<{ filterKey: string; ids: string[] }>({ filterKey, ids: [] });
  const refetchHistory = historyQuery.refetch;
  useEffect(() => {
    if (!pendingQuery.data) return;
    const ids = rowsOf(pendingQuery.data).map((row) => row.id);
    const previous = lastPending.current;
    lastPending.current = { filterKey, ids };
    if (!showHistory || previous.filterKey !== filterKey) return;
    const known = new Set([...ids, ...decided.map((row) => row.id)]);
    if (previous.ids.some((id) => !known.has(id))) void refetchHistory();
  }, [pendingQuery.data, decided, filterKey, showHistory, refetchHistory]);

  const workspaceById = useMemo(
    () => new Map((workspaces ?? []).map((workspace) => [workspace.id, workspace])),
    [workspaces],
  );

  function handleChanged(updated: ApiApprovalRequest) {
    queryClient.setQueryData<InboxPages>(
      queryKeys.approvalInbox(pendingFilters),
      (prev) => prev && withoutRow(prev, updated.id),
    );
    if (showHistory) {
      queryClient.setQueryData<InboxPages>(
        queryKeys.approvalInbox(historyFilters),
        (prev) => prev && withRow(prev, updated),
      );
    }
    // Other filter views, the detail page and the nav badge.
    void queryClient.invalidateQueries({ queryKey: queryKeys.allApprovals() });
    void queryClient.invalidateQueries({ queryKey: queryKeys.activitySummary() });
  }

  function setFilter(key: keyof InboxFilters, value: string) {
    setFilters((prev) => ({ ...prev, [key]: value }));
  }

  const pendingTotal = Math.max(pendingQuery.data?.pages.at(-1)?.count ?? 0, pending.length);
  const historyTotal = historyQuery.data?.pages.at(-1)?.count ?? 0;
  const filtered = Object.values(filters).some((value) => value !== ALL);

  function card(request: ApiApprovalRequest) {
    const workspace = workspaceById.get(request.workspace);
    return (
      <ApprovalCard
        key={request.id}
        request={request}
        workspaceName={workspace?.name ?? copy.unknownWorkspace}
        canDecide={canDecideInRole(workspace?.role)}
        onChanged={handleChanged}
      />
    );
  }

  return (
    <div className={cn(VIEW_SCROLL_ROOT, "gap-6 p-6")}>
      <PageHeader title={copy.title} description={copy.description} />

      <div role="group" aria-label={copy.filters} className="flex flex-wrap items-center gap-2">
        <FilterSelect
          label={copy.statusFilter}
          value={filters.status}
          onChange={(value) => setFilter("status", value)}
          allLabel={copy.allStatuses}
          options={APPROVAL_STATUSES.map((status) => ({
            value: status,
            label: APPROVAL_STATUS_LABELS[status],
          }))}
        />
        <FilterSelect
          label={copy.toolFilter}
          value={filters.tool}
          onChange={(value) => setFilter("tool", value)}
          allLabel={copy.allTools}
          options={RENDERED_TOOL_NAMES.map((tool) => ({ value: tool, label: toolTitle(tool) }))}
        />
        {(workspaces ?? []).length > 1 ? (
          <FilterSelect
            label={copy.workspaceFilter}
            value={filters.workspace}
            onChange={(value) => setFilter("workspace", value)}
            allLabel={copy.allWorkspaces}
            options={(workspaces ?? []).map((workspace) => ({
              value: workspace.id,
              label: workspace.name,
            }))}
          />
        ) : null}
        <FilterSelect
          label={copy.originFilter}
          value={filters.origin}
          onChange={(value) => setFilter("origin", value)}
          allLabel={copy.allOrigins}
          options={ORIGINS.map((origin) => ({ value: origin, label: tr.approvals.origin[origin]! }))}
        />
        <FilterSelect
          label={copy.channelFilter}
          value={filters.requested_channel}
          onChange={(value) => setFilter("requested_channel", value)}
          allLabel={copy.allChannels}
          options={CHANNELS.map((channel) => ({
            value: channel,
            label: tr.approvals.channel[channel]!,
          }))}
        />
        {filtered ? (
          <Button variant="ghost" size="sm" onClick={() => setFilters(NO_FILTERS)}>
            {copy.clearFilters}
          </Button>
        ) : null}
      </div>
      <p className="text-xs text-muted-foreground">{copy.shortcuts}</p>

      <div ref={listRef} className="flex flex-col gap-6">
        {showPending ? (
          <InboxSection
            key={`pending:${filterKey}`}
            id="approvals-pending"
            title={pendingTotal > 0 ? `${copy.pending} (${pendingTotal})` : copy.pending}
            empty={copy.noPending}
            query={pendingQuery}
            rows={pending}
            remaining={pendingTotal - pending.length}
            renderCard={card}
          />
        ) : null}

        {showPending && showHistory ? <Separator /> : null}

        {showHistory ? (
          <InboxSection
            key={`history:${filterKey}`}
            id="approvals-history"
            title={copy.history}
            empty={copy.noHistory}
            query={historyQuery}
            rows={decided}
            remaining={historyTotal - decided.length}
            renderCard={card}
          />
        ) : null}
      </div>
    </div>
  );
}
