"use client";

import { useState } from "react";
import Link from "next/link";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Trash2 } from "lucide-react";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { EmptyState } from "@/components/ui/empty-state";
import { ErrorState } from "@/components/ui/error-state";
import { PageHeader } from "@/components/ui/page-header";
import { Skeleton } from "@/components/ui/skeleton";
import { approvalHref } from "@/components/approvals/links";
import { useWorkspace } from "@/contexts/workspace-context";
import { apiGetJson, apiPostJson, errorMessage } from "@/lib/api-client";
import { formatDateTime, formatRelativeTime } from "@/lib/format/relative-time";
import { tr } from "@/lib/i18n/tr";
import { queryKeys } from "@/lib/query/keys";
import { TRASH_RETENTION_DAYS_DEFAULT, purgeDate } from "@/lib/trash";
import type { ApiApprovalRequest, ApiKnowledgeDocument, ApiTask } from "@/types/api";
import { fetchTrashedFlows, restoreFlow, type FlowSummary } from "@/lib/api/flows";
import { fetchCredentials, restoreCredential, type Credential } from "@/lib/api/credentials";
import { fetchFeeds, restoreFeed, type Feed } from "@/lib/api/feeds";
import { fetchBrowserHosts, restoreBrowserHost, type BrowserHost } from "@/lib/api/browser";
import { fetchTrashedAttachments, restoreAttachment } from "@/lib/api/attachments";
import { fetchIntents, restoreIntent, type StandingIntent } from "@/lib/api/journey";
import { VIEW_SCROLL_ROOT } from "@/components/shell/view-scroll";
import { cn } from "@/lib/utils";

const copy = tr.trash;

/** `purge_trash`'s per-request cap (backend tools/purge.py MAX_ITEMS). */
export const PURGE_MAX_ITEMS = 200;

type Kind = "task" | "document" | "flow" | "credential" | "feed" | "browser_host" | "intent" | "attachment";

interface TrashItem {
  kind: Kind;
  id: string;
  title: string;
  deletedAt: string;
}

function selectionKey(item: { kind: Kind; id: string }) {
  return `${item.kind}:${item.id}`;
}

export function TrashView() {
  const { activeWorkspace } = useWorkspace();
  if (!activeWorkspace) {
    return (
      <div className="flex flex-1 items-center justify-center p-6 text-sm text-muted-foreground">
        {tr.common.noWorkspace}
      </div>
    );
  }
  // Keyed by workspace: a switch drops the selection and the purge notice.
  return <Trash key={activeWorkspace.id} workspaceId={activeWorkspace.id} />;
}

/**
 * "Çöp kutusu" (ADR-009, Phase 4 branch 5): the active workspace's trashed
 * tasks and documents. Restoring is reversible and immediate. "Kalıcı
 * olarak sil" never deletes anything itself: it creates a gate-class
 * `purge_trash` approval request, which only the owner's separate decision
 * on the approvals page runs. Rows otherwise purge on their own once the
 * retention window (TRASH_RETENTION_DAYS) ends.
 */
function Trash({ workspaceId }: { workspaceId: string }) {
  const queryClient = useQueryClient();
  const retentionDays = useWorkspace().trashRetentionDays ?? TRASH_RETENTION_DAYS_DEFAULT;
  const [selected, setSelected] = useState<Set<string>>(() => new Set());
  const [purgeRequest, setPurgeRequest] = useState<ApiApprovalRequest | null>(null);

  const tasks = useQuery({
    queryKey: queryKeys.trashTasks(workspaceId),
    queryFn: () =>
      apiGetJson<ApiTask[]>(`/api/tasks/trash?workspace=${encodeURIComponent(workspaceId)}`),
  });
  const documents = useQuery({
    queryKey: queryKeys.trashDocuments(workspaceId),
    queryFn: () =>
      apiGetJson<ApiKnowledgeDocument[]>(
        `/api/knowledge/documents/trash?workspace=${encodeURIComponent(workspaceId)}`,
      ),
  });

  // Phase 14 (ADR-019): trashed flows -- restore only; `purge_trash` does
  // not cover them, they purge on their own after the retention window.
  const flows = useQuery({
    queryKey: queryKeys.trashFlows(workspaceId),
    queryFn: () => fetchTrashedFlows(workspaceId).then((data) => data.flows),
  });

  // Phase 15 D2: trashed credentials (personal workspace only) -- restore
  // only, like flows; they purge with their ciphertext after retention.
  const personal = useWorkspace().activeWorkspace?.type === "personal";
  const credentials = useQuery({
    queryKey: queryKeys.trashCredentials(workspaceId),
    queryFn: () => fetchCredentials(workspaceId, true).then((data) => data.results),
    enabled: personal,
    retry: false,
  });

  // Phase 15 D4: trashed feeds -- restore only, optional like credentials.
  const feedsQuery = useQuery({
    queryKey: queryKeys.trashFeeds(workspaceId),
    queryFn: () => fetchFeeds(workspaceId, true).then((data) => data.results),
    enabled: personal,
    retry: false,
  });

  // Phase 17 D4: trashed browser allowlist hosts -- restore only.
  const browserHostsQuery = useQuery({
    queryKey: queryKeys.trashBrowserHosts(workspaceId),
    queryFn: () => fetchBrowserHosts(workspaceId, true).then((data) => data.results),
    enabled: personal,
    retry: false,
  });

  // Phase 18 D7: trashed standing intents (the owner's personal workspace
  // only) -- restore, or select for the gate-class `purge_trash`
  // (`intent_ids`). Optional like credentials: a refusal hides the section.
  const intentsQuery = useQuery({
    queryKey: queryKeys.trashIntents(workspaceId),
    queryFn: () => fetchIntents(true).then((data) => data.intents),
    enabled: personal,
    retry: false,
  });

  // Phase 22 D15: trashed chat attachments -- restore, or select for the
  // gate-class `purge_trash` (`attachment_ids`). Optional like credentials.
  const attachmentsQuery = useQuery({
    queryKey: queryKeys.trashAttachments(workspaceId),
    queryFn: () => fetchTrashedAttachments(workspaceId),
    enabled: personal,
    retry: false,
  });

  const taskItems: TrashItem[] = (tasks.data ?? []).map((task) => ({
    kind: "task",
    id: task.id,
    title: task.title,
    deletedAt: task.deleted_at ?? task.updated_at,
  }));
  const documentItems: TrashItem[] = (documents.data ?? []).map((document) => ({
    kind: "document",
    id: document.id,
    title: document.title,
    deletedAt: document.deleted_at ?? document.updated_at,
  }));
  const flowItems: TrashItem[] = (flows.data ?? []).map((flow) => ({
    kind: "flow",
    id: flow.id,
    title: flow.name,
    deletedAt: flow.deleted_at ?? flow.updated_at,
  }));
  const credentialItems: TrashItem[] = (credentials.data ?? []).map((row) => ({
    kind: "credential",
    id: row.id,
    title: `${row.connector}.${row.name}`,
    deletedAt: row.deleted_at ?? row.created_at,
  }));
  const feedItems: TrashItem[] = (feedsQuery.data ?? []).map((row) => ({
    kind: "feed",
    id: row.id,
    title: row.name,
    deletedAt: row.deleted_at ?? row.created_at,
  }));
  const browserHostItems: TrashItem[] = (browserHostsQuery.data ?? []).map((row) => ({
    kind: "browser_host",
    id: row.id,
    title: row.host,
    deletedAt: row.deleted_at ?? row.created_at,
  }));
  const intentItems: TrashItem[] = (intentsQuery.data ?? []).map((row) => ({
    kind: "intent",
    id: row.id,
    title: row.label,
    deletedAt: row.deleted_at ?? row.created_at,
  }));
  const attachmentItems: TrashItem[] = (attachmentsQuery.data?.attachments ?? []).map((row) => ({
    kind: "attachment",
    id: row.id,
    title: row.label || tr.chat.attachments.unnamed,
    deletedAt: row.deleted_at ?? row.created_at,
  }));
  // Tasks, documents, standing intents and chat attachments can be selected
  // for a permanent purge (`purge_trash`'s task_ids / document_ids /
  // intent_ids / attachment_ids).
  const allItems = [...taskItems, ...documentItems, ...intentItems, ...attachmentItems];
  // Only rows still in the trash count (a restored/purged row drops out).
  const selectedItems = allItems.filter((item) => selected.has(selectionKey(item)));

  function toggle(item: TrashItem) {
    setSelected((prev) => {
      const next = new Set(prev);
      const key = selectionKey(item);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  }

  function removeFromTrash(item: TrashItem) {
    if (item.kind === "task") {
      queryClient.setQueryData<ApiTask[]>(queryKeys.trashTasks(workspaceId), (prev = []) =>
        prev.filter((task) => task.id !== item.id),
      );
    } else if (item.kind === "intent") {
      queryClient.setQueryData<StandingIntent[]>(queryKeys.trashIntents(workspaceId), (prev = []) =>
        prev.filter((row) => row.id !== item.id),
      );
    } else if (item.kind === "attachment") {
      queryClient.setQueryData<Awaited<ReturnType<typeof fetchTrashedAttachments>>>(
        queryKeys.trashAttachments(workspaceId),
        (prev) =>
          prev && { ...prev, attachments: prev.attachments.filter((row) => row.id !== item.id) },
      );
    } else if (item.kind === "feed") {
      queryClient.setQueryData<Feed[]>(queryKeys.trashFeeds(workspaceId), (prev = []) =>
        prev.filter((row) => row.id !== item.id),
      );
    } else if (item.kind === "browser_host") {
      queryClient.setQueryData<BrowserHost[]>(queryKeys.trashBrowserHosts(workspaceId), (prev = []) =>
        prev.filter((row) => row.id !== item.id),
      );
    } else if (item.kind === "credential") {
      queryClient.setQueryData<Credential[]>(queryKeys.trashCredentials(workspaceId), (prev = []) =>
        prev.filter((row) => row.id !== item.id),
      );
    } else if (item.kind === "flow") {
      queryClient.setQueryData<FlowSummary[]>(queryKeys.trashFlows(workspaceId), (prev = []) =>
        prev.filter((flow) => flow.id !== item.id),
      );
    } else {
      queryClient.setQueryData<ApiKnowledgeDocument[]>(
        queryKeys.trashDocuments(workspaceId),
        (prev = []) => prev.filter((document) => document.id !== item.id),
      );
    }
    setSelected((prev) => {
      const next = new Set(prev);
      next.delete(selectionKey(item));
      return next;
    });
  }

  async function requestPurge() {
    const request = await apiPostJson<ApiApprovalRequest>("/api/approvals/requests", {
      workspace: workspaceId,
      tool_name: "purge_trash",
      payload: {
        task_ids: selectedItems.filter((item) => item.kind === "task").map((item) => item.id),
        document_ids: selectedItems
          .filter((item) => item.kind === "document")
          .map((item) => item.id),
        ...(selectedItems.some((item) => item.kind === "intent")
          ? {
              intent_ids: selectedItems
                .filter((item) => item.kind === "intent")
                .map((item) => item.id),
            }
          : {}),
        ...(selectedItems.some((item) => item.kind === "attachment")
          ? {
              attachment_ids: selectedItems
                .filter((item) => item.kind === "attachment")
                .map((item) => item.id),
            }
          : {}),
      },
    });
    setPurgeRequest(request);
    setSelected(new Set());
    void queryClient.invalidateQueries({ queryKey: queryKeys.allApprovals() });
    void queryClient.invalidateQueries({ queryKey: queryKeys.activitySummary() });
  }

  // Credentials are optional here: only the installation owner may list
  // them, so a refusal (another member's personal workspace) or a failure
  // never hides the other rows -- the section simply does not show.
  const loading = tasks.isPending || documents.isPending || flows.isPending;
  const failed =
    (tasks.isError && !tasks.data) ||
    (documents.isError && !documents.data) ||
    (flows.isError && !flows.data);
  const tooMany = selectedItems.length > PURGE_MAX_ITEMS;

  return (
    <div className={cn(VIEW_SCROLL_ROOT, "gap-6 p-6")}>
      <PageHeader title={copy.title} description={copy.description(retentionDays)} />

      {purgeRequest ? (
        <Alert role="status">
          <AlertDescription className="flex flex-wrap items-center gap-2">
            <span>{copy.purgeRequested}</span>
            <Link href={approvalHref(purgeRequest.id)} className="underline underline-offset-4">
              {copy.openRequest}
            </Link>
          </AlertDescription>
        </Alert>
      ) : null}

      {failed ? (
        <ErrorState
          error={tasks.error ?? documents.error ?? flows.error}
          title={copy.loadFailed}
          onRetry={() => {
            void tasks.refetch();
            void documents.refetch();
            void flows.refetch();
            if (personal) void credentials.refetch();
          }}
          retrying={tasks.isFetching || documents.isFetching || flows.isFetching}
        />
      ) : loading ? (
        <div className="flex flex-col gap-3">
          <Skeleton className="h-16 w-full" />
          <Skeleton className="h-16 w-full" />
        </div>
      ) : allItems.length === 0 &&
        flowItems.length === 0 &&
        credentialItems.length === 0 &&
        feedItems.length === 0 &&
        browserHostItems.length === 0 ? (
        <EmptyState icon={Trash2} title={copy.empty} description={copy.emptyHint} />
      ) : (
        <>
          {allItems.length > 0 ? (
            <div className="flex flex-wrap items-center gap-2">
              <Button
                variant="outline"
                size="sm"
                onClick={() =>
                  setSelected(
                    selectedItems.length === allItems.length
                      ? new Set()
                      : new Set(allItems.map(selectionKey)),
                  )
                }
              >
                {selectedItems.length === allItems.length ? copy.clearSelection : copy.selectAll}
              </Button>
              <span className="text-sm text-muted-foreground">
                {copy.selected(selectedItems.length)}
              </span>
              <ConfirmDialog
                trigger={
                  <Button
                    variant="destructive"
                    size="sm"
                    disabled={selectedItems.length === 0 || tooMany}
                  >
                    {copy.purge}
                  </Button>
                }
                title={copy.purgeTitle}
                description={copy.purgeDescription(selectedItems.length)}
                confirmLabel={copy.purgeConfirm}
                busyLabel={copy.purging}
                errorFallback={copy.purgeFailed}
                onConfirm={requestPurge}
              >
                <ul className="max-h-40 list-inside list-disc overflow-auto text-sm">
                  {selectedItems.map((item) => (
                    <li key={selectionKey(item)} className="break-words">
                      {item.title}
                    </li>
                  ))}
                </ul>
              </ConfirmDialog>
              {tooMany ? (
                <span className="text-sm text-destructive">{copy.purgeLimit(PURGE_MAX_ITEMS)}</span>
              ) : null}
            </div>
          ) : null}

          <TrashSection
            title={copy.tasks}
            empty={copy.noTasks}
            items={taskItems}
            retentionDays={retentionDays}
            selected={selected}
            onToggle={toggle}
            onRestored={removeFromTrash}
            workspaceId={workspaceId}
          />
          <TrashSection
            title={copy.documents}
            empty={copy.noDocuments}
            items={documentItems}
            retentionDays={retentionDays}
            selected={selected}
            onToggle={toggle}
            onRestored={removeFromTrash}
            workspaceId={workspaceId}
          />
          {intentItems.length > 0 ? (
            <TrashSection
              title={copy.intents}
              empty={copy.noIntents}
              note={copy.intentsNote}
              items={intentItems}
              retentionDays={retentionDays}
              selected={selected}
              onToggle={toggle}
              onRestored={removeFromTrash}
              workspaceId={workspaceId}
            />
          ) : null}
          {attachmentItems.length > 0 ? (
            <TrashSection
              title={copy.attachments}
              empty={copy.noAttachments}
              note={
                attachmentsQuery.data?.more
                  ? `${copy.attachmentsNote} ${copy.attachmentsMore(attachmentItems.length)}`
                  : copy.attachmentsNote
              }
              items={attachmentItems}
              retentionDays={retentionDays}
              selected={selected}
              onToggle={toggle}
              onRestored={removeFromTrash}
              workspaceId={workspaceId}
            />
          ) : null}
          {browserHostItems.length > 0 ? (
            <TrashSection
              title={copy.browserHosts}
              empty={copy.noBrowserHosts}
              note={copy.browserHostsNote}
              items={browserHostItems}
              retentionDays={retentionDays}
              selected={selected}
              onToggle={toggle}
              onRestored={removeFromTrash}
              workspaceId={workspaceId}
              selectable={false}
            />
          ) : null}
          {feedItems.length > 0 ? (
            <TrashSection
              title={copy.feeds}
              empty={copy.noFeeds}
              note={copy.feedsNote}
              items={feedItems}
              retentionDays={retentionDays}
              selected={selected}
              onToggle={toggle}
              onRestored={removeFromTrash}
              workspaceId={workspaceId}
              selectable={false}
            />
          ) : null}
          {credentialItems.length > 0 ? (
            <TrashSection
              title={copy.credentials}
              empty={copy.noCredentials}
              note={copy.credentialsNote}
              items={credentialItems}
              retentionDays={retentionDays}
              selected={selected}
              onToggle={toggle}
              onRestored={removeFromTrash}
              workspaceId={workspaceId}
              selectable={false}
            />
          ) : null}
          {flowItems.length > 0 ? (
            <TrashSection
              title={copy.flows}
              empty={copy.noFlows}
              note={copy.flowsNote}
              items={flowItems}
              retentionDays={retentionDays}
              selected={selected}
              onToggle={toggle}
              onRestored={removeFromTrash}
              workspaceId={workspaceId}
              selectable={false}
            />
          ) : null}
        </>
      )}
    </div>
  );
}

function TrashSection({
  title,
  empty,
  note,
  items,
  retentionDays,
  selected,
  onToggle,
  onRestored,
  selectable = true,
  workspaceId,
}: {
  workspaceId: string;
  title: string;
  empty: string;
  note?: string;
  selectable?: boolean;
  items: TrashItem[];
  retentionDays: number;
  selected: Set<string>;
  onToggle: (item: TrashItem) => void;
  onRestored: (item: TrashItem) => void;
}) {
  const headingId = `trash-${title}`;
  return (
    <section aria-labelledby={headingId} className="flex flex-col gap-2">
      <h2 id={headingId} className="text-lg font-medium tracking-tight">
        {title} {items.length > 0 ? `(${items.length})` : ""}
      </h2>
      {note ? <p className="text-sm text-muted-foreground">{note}</p> : null}
      {items.length === 0 ? (
        <p className="text-sm text-muted-foreground">{empty}</p>
      ) : (
        <ul className="flex flex-col gap-2">
          {items.map((item) => (
            <TrashRow
              key={selectionKey(item)}
              item={item}
              retentionDays={retentionDays}
              checked={selected.has(selectionKey(item))}
              onToggle={() => onToggle(item)}
              onRestored={() => onRestored(item)}
              selectable={selectable}
              workspaceId={workspaceId}
            />
          ))}
        </ul>
      )}
    </section>
  );
}

function TrashRow({
  item,
  retentionDays,
  checked,
  onToggle,
  onRestored,
  selectable,
  workspaceId,
}: {
  item: TrashItem;
  workspaceId: string;
  selectable: boolean;
  retentionDays: number;
  checked: boolean;
  onToggle: () => void;
  onRestored: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // Restoring is reversible (it can be trashed again), so it needs no
  // confirmation.
  async function restore() {
    setBusy(true);
    setError(null);
    try {
      if (item.kind === "flow") {
        await restoreFlow(item.id);
      } else if (item.kind === "credential") {
        await restoreCredential(item.id);
      } else if (item.kind === "feed") {
        await restoreFeed(item.id);
      } else if (item.kind === "browser_host") {
        await restoreBrowserHost(item.id);
      } else if (item.kind === "intent") {
        await restoreIntent(item.id);
      } else if (item.kind === "attachment") {
        await restoreAttachment(workspaceId, item.id);
      } else {
        await apiPostJson(
          item.kind === "task"
            ? `/api/tasks/${item.id}/restore`
            : `/api/knowledge/documents/${item.id}/restore`,
        );
      }
      onRestored();
    } catch (err) {
      setError(errorMessage(err, copy.restoreFailed));
      setBusy(false);
    }
  }

  const purgesAt = purgeDate(item.deletedAt, retentionDays);
  return (
    <li
      data-testid={`trash-${item.kind}-${item.id}`}
      className="flex flex-col gap-2 rounded-lg border p-3"
    >
      <div className="flex flex-wrap items-start gap-3">
        {selectable ? (
          <input
            type="checkbox"
            className="mt-1 size-4 accent-primary"
            aria-label={copy.select(item.title)}
            checked={checked}
            onChange={onToggle}
          />
        ) : (
          <span aria-hidden className="mt-1 size-4" />
        )}
        <div className="flex min-w-0 flex-1 flex-col gap-0.5">
          <span className="font-medium break-words">{item.title}</span>
          <span className="flex flex-wrap gap-x-3 text-xs text-muted-foreground">
            <span title={formatDateTime(item.deletedAt)}>
              {copy.deleted(formatRelativeTime(item.deletedAt))}
            </span>
            <span>{copy.purgesAt(formatDateTime(purgesAt))}</span>
          </span>
        </div>
        <Button variant="outline" size="sm" onClick={() => void restore()} disabled={busy}>
          {busy ? copy.restoring : copy.restore}
        </Button>
      </div>
      {error ? (
        <Alert variant="destructive" role="alert">
          <AlertDescription>{error}</AlertDescription>
        </Alert>
      ) : null}
    </li>
  );
}
