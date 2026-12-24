"use client";

import { useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { Sunrise } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { EmptyState } from "@/components/ui/empty-state";
import { ErrorState } from "@/components/ui/error-state";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { PageHeader } from "@/components/ui/page-header";
import { Skeleton } from "@/components/ui/skeleton";
import { Textarea } from "@/components/ui/textarea";
import { LearningSubnav } from "@/components/memory/LearningSubnav";
import { useLearningDigest } from "@/components/memory/learning-queries";
import { canSave, changedNotice, changedRow, keepTyped, seen } from "@/components/memory/seen";
import { VIEW_SCROLL_ROOT } from "@/components/shell/view-scroll";
import { ApiError, apiPostJson, errorMessage } from "@/lib/api-client";
import { formatDateTime } from "@/lib/format/relative-time";
import { tr } from "@/lib/i18n/tr";
import { queryKeys } from "@/lib/query/keys";
import { TONE_PILL_CLASSES } from "@/lib/theme/status";
import { cn } from "@/lib/utils";
import type {
  ApiLearningDigest,
  ApiLearningFactItem,
  ApiLearningItem,
  ApiMemory,
} from "@/types/api";

const copy = tr.learning.card;

export function proposalPath(item: ApiLearningItem, action: string): string {
  return `/api/memory/learning/proposals/${item.kind}/${encodeURIComponent(item.id)}/${action}`;
}

function sourceLine(item: ApiLearningItem): string {
  const kind = item.source_kind ? tr.learning.sourceKind[item.source_kind] : "—";
  return copy.source(kind, formatDateTime(item.created_at));
}

/** The provenance quote is always rendered (D9): the owner's own words. */
function Quote({ quote }: { quote: string }) {
  if (!quote) {
    return (
      <p className={cn("rounded-md border px-3 py-2 text-xs", TONE_PILL_CLASSES.warning)} data-testid="quote-missing">
        {copy.quoteMissing}
      </p>
    );
  }
  return (
    <figure className="flex flex-col gap-1" data-testid="provenance-quote">
      <figcaption className="text-xs font-medium text-muted-foreground">{copy.quote}</figcaption>
      <blockquote className="border-l-2 border-border pl-3 text-sm break-words whitespace-pre-wrap italic">
        {quote}
      </blockquote>
    </figure>
  );
}

/** A fact proposal (Phase 8B D4): its validity window and, from the
 * `supersedes` link, the current fact it would replace -- or that this fact
 * has changed since, which leaves only edit and reject. */
function FactDetails({ item }: { item: ApiLearningFactItem }) {
  const from = formatDateTime(item.valid_from);
  return (
    <div className="flex flex-col gap-1" data-testid="fact-details">
      <p className="text-xs text-muted-foreground" data-testid="fact-validity">
        {item.valid_to ? copy.fact.validRange(from, formatDateTime(item.valid_to)) : copy.fact.validFrom(from)}
      </p>
      {item.supersedes ? (
        item.supersedes.changed ? (
          <p
            className={cn("rounded-md border px-3 py-2 text-xs", TONE_PILL_CLASSES.warning)}
            data-testid="fact-supersedes-changed"
          >
            {copy.fact.supersedesChanged}
          </p>
        ) : (
          <p className="text-xs text-muted-foreground" data-testid="fact-supersedes">
            {copy.fact.supersedes(item.supersedes.statement, formatDateTime(item.supersedes.valid_from))}
          </p>
        )
      ) : null}
      <p className="text-xs text-muted-foreground">{copy.fact.perItem}</p>
    </div>
  );
}

function useRemoveItems() {
  const queryClient = useQueryClient();
  return (ids: string[]) => {
    queryClient.setQueryData<ApiLearningDigest>(queryKeys.learningDigest(), (prev) => {
      if (!prev) return prev;
      const drop = new Set(ids);
      const workspaces = prev.workspaces
        .map((group) => ({ ...group, items: group.items.filter((i) => !drop.has(i.id)) }))
        .filter((group) => group.items.length > 0);
      return { ...prev, count: workspaces.reduce((n, g) => n + g.items.length, 0), workspaces };
    });
    void queryClient.invalidateQueries({ queryKey: queryKeys.learningDigest() });
  };
}

export function LearningItemCard({ item }: { item: ApiLearningItem }) {
  const removeItems = useRemoveItems();
  const queryClient = useQueryClient();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [editing, setEditing] = useState(false);
  const [text, setText] = useState({ title: item.title, content: item.content });
  // The digest reloads in the background, so a form or a dialog that is open
  // sends the version it was opened on, not the one that came in behind it.
  const [opened, setOpened] = useState(item);
  // The row after a decision that was refused because it had changed.
  const [current, setCurrent] = useState<ApiMemory | null>(null);
  // The notice's key: a screen reader reads the next refusal out too.
  const [refusals, setRefusals] = useState(0);
  const [statement, setStatement] = useState(item.kind === "fact" ? item.statement : "");

  /** Puts the row as it is now on the card, and only there. */
  function showRow(row: ApiMemory) {
    const { title, content, memory_type, sensitivity, updated_at } = row;
    const patch = { title, content, memory_type, sensitivity, updated_at };
    queryClient.setQueryData<ApiLearningDigest>(queryKeys.learningDigest(), (prev) =>
      prev
        ? {
            ...prev,
            workspaces: prev.workspaces.map((g) => ({
              ...g,
              items: g.items.map((i) =>
                i.kind === "memory" && i.id === item.id ? { ...i, ...patch } : i,
              ),
            })),
          }
        : prev,
    );
  }

  /** True when `err` said the memory had changed and the card now shows it. */
  async function showedChange(err: unknown): Promise<boolean> {
    const now = item.kind === "memory" ? await changedRow(err, item.id) : null;
    if (!now) return false;
    const { title, content } = now;
    setText((typed) =>
      keepTyped(typed, { title: opened.title, content: opened.content }, { title, content }),
    );
    if (item.kind === "memory") setOpened({ ...item, title, content, updated_at: now.updated_at });
    setCurrent(now);
    setRefusals((count) => count + 1);
    showRow(now);
    return true;
  }

  async function decide(
    action: "approve" | "reject" | "edit",
    body?: Record<string, string>,
    shown: ApiLearningItem = item,
  ) {
    setBusy(true);
    setError(null);
    try {
      // A decision on a memory carries the version that was shown, and an
      // edit its fields; a fact edit carries the owner's statement; every
      // other action carries no body.
      const payload =
        shown.kind === "memory"
          ? { ...body, ...seen(shown) }
          : item.kind === "fact" && action === "edit"
            ? body
            : undefined;
      const row = await apiPostJson<ApiMemory>(proposalPath(item, action), payload);
      setCurrent(null);
      // A fact edit is applied at once as the owner's own approved version
      // (D2), so the proposal leaves the card like an approval. So does an
      // edited memory that was approved elsewhere: nothing waits here.
      if (item.kind === "memory" && action === "edit" && row.status === "pending_approval") {
        setEditing(false);
        showRow(row);
      } else {
        removeItems([item.id]);
      }
    } catch (err) {
      if (await showedChange(err)) return;
      setError(errorMessage(err, copy.actionFailed));
      throw err;
    } finally {
      setBusy(false);
    }
  }

  function startEditing() {
    setText({ title: item.title, content: item.content });
    setOpened(item);
    setCurrent(null);
    setEditing(true);
  }

  const isCoreBlock = item.kind === "core-block";
  const heading = isCoreBlock
    ? copy.coreBlock(tr.learning.coreBlocks.label[item.label])
    : item.kind === "fact"
      ? item.statement
      : item.title;
  // Somebody decided about it meanwhile: only the words are left to show.
  const decided = current !== null && current.status !== "pending_approval";
  const canApprove = (item.actions as string[]).includes("approve");
  const canEdit = item.kind !== "core-block" && (item.actions as string[]).includes("edit");

  return (
    <Card data-testid={`learning-item-${item.id}`} data-kind={item.kind}>
      <CardHeader className="gap-1">
        <CardTitle className="flex flex-wrap items-center gap-2 text-base">
          <h3 className="min-w-0 font-medium break-words">{heading}</h3>
          {item.kind === "memory" ? (
            <Badge variant="outline">{tr.memory.type[item.memory_type]}</Badge>
          ) : null}
          {item.kind === "fact" ? <Badge variant="outline">{copy.fact.badge}</Badge> : null}
          {item.kind !== "core-block" && item.sensitivity === "private" ? (
            <Badge variant="outline" className={TONE_PILL_CLASSES.warning}>
              {tr.memory.sensitivity.private}
            </Badge>
          ) : null}
          {decided ? <Badge variant="outline">{tr.status.memory[current.status]}</Badge> : null}
          {isCoreBlock && item.inferred ? <Badge variant="outline">{copy.inferred}</Badge> : null}
        </CardTitle>
        <p className="text-xs text-muted-foreground">{sourceLine(item)}</p>
      </CardHeader>
      <CardContent className="flex flex-col gap-3">
        {current ? (
          <div
            key={refusals}
            role="alert"
            className="flex flex-col gap-1 rounded-md border px-3 py-2 text-sm"
          >
            <p>{changedNotice(current, editing)}</p>
            {editing ? <p className="break-words whitespace-pre-wrap">{current.content}</p> : null}
          </div>
        ) : null}
        {editing && item.kind === "fact" ? (
          <form
            className="flex flex-col gap-2"
            onSubmit={(event) => {
              event.preventDefault();
              void decide("edit", { statement }).catch(() => undefined);
            }}
          >
            <Label htmlFor={`statement-${item.id}`}>{copy.fact.statementLabel}</Label>
            <Textarea
              id={`statement-${item.id}`}
              value={statement}
              onChange={(e) => setStatement(e.target.value)}
              rows={3}
            />
            <div className="flex flex-wrap gap-2">
              <Button type="submit" size="sm" disabled={busy || !statement.trim()}>
                {busy ? copy.busy : copy.save}
              </Button>
              <Button type="button" size="sm" variant="outline" onClick={() => setEditing(false)}>
                {tr.common.cancel}
              </Button>
            </div>
          </form>
        ) : item.kind === "fact" ? (
          <FactDetails item={item} />
        ) : editing && item.kind === "memory" ? (
          <form
            className="flex flex-col gap-2"
            onSubmit={(event) => {
              event.preventDefault();
              void decide("edit", text, opened).catch(() => undefined);
            }}
          >
            <Label htmlFor={`title-${item.id}`}>{copy.titleLabel}</Label>
            <Input
              id={`title-${item.id}`}
              value={text.title}
              onChange={(e) => setText({ ...text, title: e.target.value })}
            />
            <Label htmlFor={`content-${item.id}`}>{copy.contentLabel}</Label>
            <Textarea
              id={`content-${item.id}`}
              value={text.content}
              onChange={(e) => setText({ ...text, content: e.target.value })}
              rows={4}
            />
            <div className="flex flex-wrap gap-2">
              <Button
                type="submit"
                size="sm"
                disabled={busy || !text.content.trim() || (current !== null && !canSave(current))}
              >
                {busy ? copy.busy : copy.saveOnly}
              </Button>
              <Button type="button" size="sm" variant="outline" onClick={() => setEditing(false)}>
                {tr.common.cancel}
              </Button>
            </div>
          </form>
        ) : isCoreBlock ? (
          <div className="flex flex-col gap-1">
            <p className="text-xs font-medium text-muted-foreground">{copy.diff}</p>
            <pre className="overflow-x-auto rounded-md bg-muted p-2 text-xs whitespace-pre-wrap break-words">
              {item.diff || item.content}
            </pre>
            <p className="text-xs text-muted-foreground">{copy.coreBlockNote}</p>
          </div>
        ) : (
          <p className="text-sm break-words whitespace-pre-wrap">{item.content}</p>
        )}

        <Quote quote={item.quote} />

        {error ? (
          <p role="alert" className="text-sm text-danger">
            {error}
          </p>
        ) : null}

        {!editing && !decided ? (
          <div className="flex flex-wrap gap-2">
            {canApprove ? (
              <Button
                size="sm"
                disabled={busy}
                onClick={() => void decide("approve").catch(() => undefined)}
              >
                {busy ? copy.busy : copy.approve}
              </Button>
            ) : null}
            {canEdit ? (
              <Button size="sm" variant="outline" disabled={busy} onClick={startEditing}>
                {copy.edit}
              </Button>
            ) : null}
            <ConfirmDialog
              trigger={
                <Button size="sm" variant="outline" disabled={busy}>
                  {copy.reject}
                </Button>
              }
              title={copy.rejectTitle}
              description={copy.rejectDescription(
                opened.kind === "memory" ? opened.title : heading,
              )}
              confirmLabel={copy.reject}
              busyLabel={copy.busy}
              errorFallback={copy.actionFailed}
              onOpenChange={(open) => {
                if (open) setOpened(item);
              }}
              onConfirm={() => decide("reject", undefined, opened)}
            />
          </div>
        ) : null}
      </CardContent>
    </Card>
  );
}

/** Bulk approval exists only for work_log items (d6); nothing else is offered it. */
function BulkWorkLog({ items }: { items: ApiLearningItem[] }) {
  const removeItems = useRemoveItems();
  const queryClient = useQueryClient();
  const [changed, setChanged] = useState(false);
  const rows = items.flatMap((i) =>
    i.kind === "memory" && i.bulk_approvable && i.memory_type === "work_log"
      ? [{ id: i.id, ...seen(i) }]
      : [],
  );
  // What was on the screen when the question was asked: the digest may reload
  // behind the open dialog.
  const [asked, setAsked] = useState(rows);
  if (rows.length < 2 && !changed) return null;

  async function approveAll() {
    try {
      await apiPostJson("/api/memory/learning/bulk-approve", { items: asked });
    } catch (err) {
      if (!(err instanceof ApiError) || err.code !== "memory.changed") throw err;
      // The dialog closes, and the cards show the new texts.
      setChanged(true);
      await queryClient.invalidateQueries({ queryKey: queryKeys.learningDigest() });
      return;
    }
    setChanged(false);
    removeItems(asked.map((row) => row.id));
  }

  return (
    <div className="flex flex-col gap-1 rounded-md border p-3" data-testid="bulk-work-log">
      <p className="text-sm font-medium">{copy.bulkHeading}</p>
      <p className="text-xs text-muted-foreground">{copy.bulkHint}</p>
      {changed ? (
        <p role="alert" className="text-sm">
          {copy.bulkChanged}
        </p>
      ) : null}
      {rows.length >= 2 ? (
        <ConfirmDialog
          trigger={
            <Button size="sm" variant="outline" className="self-start">
              {copy.bulkApprove(rows.length)}
            </Button>
          }
          title={copy.bulkTitle(asked.length)}
          description={copy.bulkDescription}
          confirmLabel={copy.approve}
          busyLabel={copy.busy}
          destructive={false}
          errorFallback={copy.bulkFailed}
          onOpenChange={(open) => {
            if (!open) return;
            setAsked(rows);
            setChanged(false);
          }}
          onConfirm={approveAll}
        />
      ) : null}
    </div>
  );
}

/**
 * The morning card (Phase 8A D10): last night's learned proposals grouped
 * by workspace, each with its source and the owner's own quoted words, and
 * per-item approve / edit / reject. Core-block proposals are approved one
 * at a time; only work_log items can be approved together.
 */
export function LearningCardView() {
  const query = useLearningDigest();
  return (
    <div className={cn(VIEW_SCROLL_ROOT, "gap-6 p-4 md:p-6")}>
      <PageHeader title={copy.title} description={copy.description} />
      <LearningSubnav />
      {query.isPending ? (
        <div className="flex flex-col gap-3">
          <Skeleton className="h-32 w-full" />
          <Skeleton className="h-32 w-full" />
        </div>
      ) : query.isError ? (
        <ErrorState error={query.error} title={copy.loadFailed} onRetry={() => void query.refetch()} />
      ) : query.data.count === 0 ? (
        <EmptyState icon={Sunrise} title={copy.empty} />
      ) : (
        <>
          <p className="text-sm text-muted-foreground">
            {copy.count(query.data.count)} · {copy.since(formatDateTime(query.data.since))}
          </p>
          {query.data.workspaces.map((group) => (
            <section
              key={group.workspace.id}
              className="flex flex-col gap-3"
              aria-labelledby={`learning-ws-${group.workspace.id}`}
              data-testid={`learning-workspace-${group.workspace.id}`}
            >
              <h2 id={`learning-ws-${group.workspace.id}`} className="text-lg font-semibold tracking-tight">
                {group.workspace.name}
              </h2>
              <BulkWorkLog items={group.items} />
              <div className="grid gap-3 lg:grid-cols-2">
                {group.items.map((item) => (
                  <LearningItemCard key={`${item.kind}-${item.id}`} item={item} />
                ))}
              </div>
            </section>
          ))}
        </>
      )}
    </div>
  );
}
