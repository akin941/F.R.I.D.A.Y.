"use client";

import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { ErrorState } from "@/components/ui/error-state";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { errorMessage } from "@/lib/api-client";
import { formatDateTime } from "@/lib/format/relative-time";
import { tr } from "@/lib/i18n/tr";
import { queryKeys } from "@/lib/query/keys";
import {
  fetchBuilds,
  restoreBuild,
  trashBuild,
  updateBuild,
  type BuildListKind,
} from "@/lib/workshop/api";
import type { WorkshopBuild } from "@/lib/workshop/types";

const copy = tr.workshop;
const TABS: BuildListKind[] = ["shelf", "recent", "trash"];

/**
 * The shelf (Phase 7 brief D10, D12): saved builds, recent builds and the
 * trash. Opening a build only reads (zero model calls); rename, unshelve,
 * trash and restore are confirm-class in-app writes (the click is the
 * confirm; trash asks first because it hides the build).
 */
export function Shelf({
  workspaceId,
  openBuildId,
  trashDays,
  onOpen,
  onChanged,
}: {
  workspaceId: string;
  openBuildId: string | null;
  trashDays: number;
  onOpen: (build: WorkshopBuild) => void;
  onChanged: (build: WorkshopBuild) => void;
}) {
  const [tab, setTab] = useState<BuildListKind>("shelf");
  const builds = useQuery({
    queryKey: queryKeys.workshopBuilds(workspaceId, tab),
    queryFn: () => fetchBuilds(tab, workspaceId),
  });

  const empty = tab === "shelf" ? copy.shelf.emptyShelf : tab === "recent" ? copy.shelf.emptyRecent : copy.shelf.emptyTrash;

  return (
    <section aria-labelledby="workshop-shelf-heading" className="flex flex-col gap-3">
      <h2 id="workshop-shelf-heading" className="text-base font-semibold">
        {copy.shelf.heading}
      </h2>
      <div role="group" aria-label={copy.shelf.tabs.label} className="flex flex-wrap gap-2">
        {TABS.map((kind) => (
          <Button
            key={kind}
            variant={tab === kind ? "default" : "outline"}
            size="sm"
            aria-pressed={tab === kind}
            onClick={() => setTab(kind)}
          >
            {copy.shelf.tabs[kind]}
          </Button>
        ))}
      </div>
      {builds.isError && !builds.data ? (
        <ErrorState
          error={builds.error}
          title={copy.shelf.loadFailed}
          onRetry={() => void builds.refetch()}
          retrying={builds.isFetching}
        />
      ) : builds.isPending ? (
        <Skeleton className="h-20 w-full" />
      ) : builds.data.builds.length === 0 ? (
        <p className="text-sm text-muted-foreground">{empty}</p>
      ) : (
        <ul className="flex flex-col gap-2" data-testid={`workshop-shelf-${tab}`}>
          {builds.data.builds.map((build) => (
            <ShelfRow
              key={build.id}
              build={build}
              open={build.id === openBuildId}
              trashDays={trashDays}
              onOpen={() => onOpen(build)}
              onChanged={onChanged}
            />
          ))}
        </ul>
      )}
    </section>
  );
}

function ShelfRow({
  build,
  open,
  trashDays,
  onOpen,
  onChanged,
}: {
  build: WorkshopBuild;
  open: boolean;
  trashDays: number;
  onOpen: () => void;
  onChanged: (build: WorkshopBuild) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [renaming, setRenaming] = useState(false);
  const inTrash = build.deleted_at !== null;
  const title = build.title || copy.untitled;

  async function run(action: () => Promise<WorkshopBuild>, fallback: string) {
    setBusy(true);
    setError(null);
    try {
      onChanged(await action());
    } catch (err) {
      setError(errorMessage(err, fallback));
    } finally {
      setBusy(false);
    }
  }

  return (
    <li className="flex flex-col gap-2 rounded-md border p-2.5 text-sm" data-testid={`workshop-build-${build.id}`}>
      <div className="flex flex-col gap-0.5">
        <span className="truncate font-medium">{title}</span>
        <span className="flex flex-wrap gap-x-2 text-xs text-muted-foreground">
          {build.unfinished ? <span>{copy.build.unfinished}</span> : <span>{copy.build.versions(build.version_count)}</span>}
          {build.on_shelf ? <span>{copy.build.onShelf}</span> : null}
          {build.call_in_flight ? <span>{copy.build.busy}</span> : null}
          {inTrash && build.purge_at ? (
            <span>{copy.build.purgesAt(formatDateTime(build.purge_at))}</span>
          ) : (
            <span>{copy.build.updated(formatDateTime(build.updated_at))}</span>
          )}
        </span>
      </div>
      {renaming ? (
        <RenameForm
          initial={build.title}
          onCancel={() => setRenaming(false)}
          onSave={async (value) => {
            onChanged(await updateBuild(build.id, { title: value }));
            setRenaming(false);
          }}
        />
      ) : null}
      <div className="flex flex-wrap gap-2">
        {inTrash ? (
          <Button
            variant="outline"
            size="sm"
            disabled={busy}
            onClick={() => void run(() => restoreBuild(build.id), copy.build.restoreFailed)}
          >
            {copy.build.restore}
          </Button>
        ) : (
          <>
            <Button variant={open ? "secondary" : "default"} size="sm" disabled={open} onClick={onOpen}>
              {open ? copy.build.opened : copy.build.open}
            </Button>
            {!renaming ? (
              <Button variant="outline" size="sm" disabled={busy} onClick={() => setRenaming(true)}>
                {copy.build.rename}
              </Button>
            ) : null}
            {build.on_shelf ? (
              <Button
                variant="outline"
                size="sm"
                disabled={busy}
                onClick={() => void run(() => updateBuild(build.id, { on_shelf: false }), copy.build.shelfFailed)}
              >
                {copy.build.unshelve}
              </Button>
            ) : null}
            <ConfirmDialog
              trigger={
                <Button variant="outline" size="sm" disabled={busy || build.call_in_flight}>
                  {copy.build.trash}
                </Button>
              }
              title={copy.build.trashTitle}
              description={
                <>
                  <span className="block font-medium break-words">{title}</span>
                  {copy.build.trashDescription(trashDays)}
                </>
              }
              confirmLabel={copy.build.trash}
              busyLabel={copy.build.trashing}
              errorFallback={copy.build.trashFailed}
              onConfirm={async () => onChanged(await trashBuild(build.id))}
            />
          </>
        )}
      </div>
      {error ? (
        <Alert variant="destructive" role="alert">
          <AlertDescription>{error}</AlertDescription>
        </Alert>
      ) : null}
    </li>
  );
}

/** Inline rename: 1..80 characters (the backend applies the text rules). */
export function RenameForm({
  initial,
  onSave,
  onCancel,
}: {
  initial: string;
  onSave: (value: string) => Promise<void>;
  onCancel: () => void;
}) {
  const [value, setValue] = useState(initial);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const trimmed = value.trim();
  return (
    <form
      className="flex flex-col gap-2"
      onSubmit={async (event) => {
        event.preventDefault();
        if (!trimmed || trimmed.length > 80) return;
        setBusy(true);
        setError(null);
        try {
          await onSave(trimmed);
        } catch (err) {
          setError(errorMessage(err, copy.build.renameFailed));
        } finally {
          setBusy(false);
        }
      }}
    >
      <div className="flex flex-wrap items-center gap-2">
        <Input
          aria-label={copy.build.renameLabel}
          value={value}
          maxLength={80}
          onChange={(event) => setValue(event.target.value)}
          className="h-8 max-w-xs"
          autoFocus
        />
        <Button type="submit" size="sm" disabled={busy || !trimmed || trimmed.length > 80}>
          {busy ? copy.build.saving : copy.build.save}
        </Button>
        <Button type="button" variant="ghost" size="sm" disabled={busy} onClick={onCancel}>
          {tr.common.cancel}
        </Button>
      </div>
      {error ? (
        <p role="alert" className="text-xs text-destructive">
          {error}
        </p>
      ) : null}
    </form>
  );
}

/** Keeps every cached build list in step with one changed build. */
export function useBuildListsRefresh(workspaceId: string) {
  const queryClient = useQueryClient();
  return () => {
    for (const kind of TABS) {
      void queryClient.invalidateQueries({ queryKey: queryKeys.workshopBuilds(workspaceId, kind) });
    }
  };
}
