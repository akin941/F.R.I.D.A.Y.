"use client";

import { useState } from "react";
import Link from "next/link";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ImageIcon, Trash2 } from "lucide-react";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { EmptyState } from "@/components/ui/empty-state";
import { ErrorState } from "@/components/ui/error-state";
import { PageHeader } from "@/components/ui/page-header";
import { Skeleton } from "@/components/ui/skeleton";
import { approvalHref } from "@/components/approvals/links";
import { NewImageForm } from "@/components/media/NewImageForm";
import { VIEW_SCROLL_ROOT } from "@/components/shell/view-scroll";
import { useWorkspace } from "@/contexts/workspace-context";
import { errorMessage } from "@/lib/api-client";
import {
  fetchImages,
  formatBytes,
  formatUsd,
  imageUrl,
  keepImage,
  requestImagePurge,
  restoreImage,
  trashImage,
  truncatePrompt,
} from "@/lib/api/media";
import { formatDateTime } from "@/lib/format/relative-time";
import { tr } from "@/lib/i18n/tr";
import { queryKeys } from "@/lib/query/keys";
import { cn } from "@/lib/utils";
import type { ApiApprovalRequest, ApiGeneratedImage, ApiGeneratedImageList } from "@/types/api";

const copy = tr.media;
const DEFAULT_RETENTION_DAYS = 90;
const DEFAULT_TRASH_RETENTION_DAYS = 30;

export function MediaView() {
  const { activeWorkspace } = useWorkspace();
  if (!activeWorkspace) {
    return (
      <div className="flex flex-1 items-center justify-center p-6 text-sm text-muted-foreground">
        {tr.common.noWorkspace}
      </div>
    );
  }
  if (activeWorkspace.type !== "personal") {
    return (
      <div className={cn(VIEW_SCROLL_ROOT, "gap-6 p-6")}>
        <PageHeader title={copy.title} />
        <p className="text-sm text-muted-foreground">{copy.personalOnly}</p>
      </div>
    );
  }
  return <Media key={activeWorkspace.id} workspaceId={activeWorkspace.id} />;
}

/**
 * "Görseller" (Phase 19 D7): the owner's generated images. Keep, trash
 * (reversible, ADR-009) and restore act at once; "Kalıcı olarak sil" only
 * creates a gate-class `purge_trash` card (`image_ids`) the owner decides
 * on /approvals. New images are requested the same way (`image_generate`).
 * Prompts are owner text: plain text only.
 */
function Media({ workspaceId }: { workspaceId: string }) {
  const queryClient = useQueryClient();
  const [trashed, setTrashed] = useState(false);
  const [purgeRequest, setPurgeRequest] = useState<ApiApprovalRequest | null>(null);
  const listKey = queryKeys.mediaImages(workspaceId, trashed);
  const images = useQuery({
    queryKey: listKey,
    queryFn: () => fetchImages(workspaceId, trashed),
  });

  const retentionDays = images.data?.retention_days ?? DEFAULT_RETENTION_DAYS;
  const trashDays = images.data?.trash_retention_days ?? DEFAULT_TRASH_RETENTION_DAYS;

  function replace(image: ApiGeneratedImage) {
    queryClient.setQueryData<ApiGeneratedImageList>(listKey, (prev) =>
      prev ? { ...prev, images: prev.images.map((row) => (row.id === image.id ? image : row)) } : prev,
    );
  }

  function moved(imageId: string) {
    queryClient.setQueryData<ApiGeneratedImageList>(listKey, (prev) =>
      prev ? { ...prev, images: prev.images.filter((row) => row.id !== imageId) } : prev,
    );
    void queryClient.invalidateQueries({ queryKey: queryKeys.mediaImages(workspaceId, !trashed) });
  }

  async function purge(image: ApiGeneratedImage) {
    const request = await requestImagePurge(workspaceId, [image.id]);
    setPurgeRequest(request);
    void queryClient.invalidateQueries({ queryKey: queryKeys.allApprovals() });
    void queryClient.invalidateQueries({ queryKey: queryKeys.activitySummary() });
  }

  const storage = images.data?.storage;

  return (
    <div className={cn(VIEW_SCROLL_ROOT, "gap-6 p-6")}>
      <PageHeader
        title={copy.title}
        description={copy.description(retentionDays)}
        actions={
          storage ? (
            <span className="text-sm text-muted-foreground" data-testid="media-storage">
              {copy.storage(formatBytes(storage.used_bytes), formatBytes(storage.max_bytes))}
            </span>
          ) : null
        }
      />

      <div role="group" aria-label={copy.tabs.label} className="flex gap-2">
        <Button
          variant={trashed ? "outline" : "default"}
          size="sm"
          aria-pressed={!trashed}
          onClick={() => setTrashed(false)}
        >
          {copy.tabs.images}
        </Button>
        <Button
          variant={trashed ? "default" : "outline"}
          size="sm"
          aria-pressed={trashed}
          onClick={() => setTrashed(true)}
        >
          {copy.tabs.trash}
        </Button>
      </div>

      {!trashed ? <NewImageForm workspaceId={workspaceId} /> : null}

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

      {images.isError && !images.data ? (
        <ErrorState
          error={images.error}
          title={copy.loadFailed}
          onRetry={() => void images.refetch()}
          retrying={images.isFetching}
        />
      ) : images.isPending ? (
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3">
          <Skeleton className="h-64 w-full" />
          <Skeleton className="h-64 w-full" />
        </div>
      ) : images.data.images.length === 0 ? (
        trashed ? (
          <EmptyState icon={Trash2} title={copy.trashEmpty} description={copy.trashEmptyHint(trashDays)} />
        ) : (
          <EmptyState icon={ImageIcon} title={copy.empty} description={copy.emptyHint} />
        )
      ) : (
        <ul className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3">
          {images.data.images.map((image) => (
            <ImageTile
              key={image.id}
              image={image}
              trashDays={trashDays}
              onChanged={replace}
              onMoved={() => moved(image.id)}
              onPurge={() => purge(image)}
            />
          ))}
        </ul>
      )}
    </div>
  );
}

function ImageTile({
  image,
  trashDays,
  onChanged,
  onMoved,
  onPurge,
}: {
  image: ApiGeneratedImage;
  trashDays: number;
  onChanged: (image: ApiGeneratedImage) => void;
  onMoved: () => void;
  onPurge: () => Promise<unknown>;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const src = imageUrl(image.id);
  const label = truncatePrompt(image.prompt);
  const inTrash = image.deleted_at !== null;

  async function run(action: () => Promise<void>, fallback: string) {
    setBusy(true);
    setError(null);
    try {
      await action();
    } catch (err) {
      setError(errorMessage(err, fallback));
    } finally {
      setBusy(false);
    }
  }

  return (
    <li
      data-testid={`media-image-${image.id}`}
      className="flex flex-col gap-2 overflow-hidden rounded-lg border p-3"
    >
      {src ? (
        // eslint-disable-next-line @next/next/no-img-element -- a private, uncached BFF image
        <img
          src={src}
          alt={copy.alt(label)}
          loading="lazy"
          referrerPolicy="no-referrer"
          className="aspect-square w-full rounded-md border bg-muted object-contain"
        />
      ) : null}
      <p className="line-clamp-3 text-sm break-words whitespace-pre-wrap" title={image.prompt}>
        {image.prompt}
      </p>
      <p className="flex flex-wrap gap-x-3 text-xs text-muted-foreground">
        <span>{copy.size(image.width, image.height)}</span>
        <span>{image.provider}</span>
        <span>{copy.cost(formatUsd(image.cost))}</span>
        <span>{copy.created(formatDateTime(image.created_at))}</span>
        {!inTrash && image.expires_at ? (
          <span>{copy.expiresAt(formatDateTime(image.expires_at))}</span>
        ) : null}
        {inTrash && image.purge_at ? (
          <span>{copy.purgesAt(formatDateTime(image.purge_at))}</span>
        ) : null}
      </p>
      <div className="flex flex-wrap items-center gap-2">
        {inTrash ? (
          <>
            <Button
              variant="outline"
              size="sm"
              disabled={busy}
              onClick={() =>
                void run(async () => {
                  await restoreImage(image.id);
                  onMoved();
                }, copy.restoreFailed)
              }
            >
              {busy ? copy.restoring : copy.restore}
            </Button>
            <ConfirmDialog
              trigger={
                <Button variant="destructive" size="sm" disabled={busy}>
                  {copy.purge}
                </Button>
              }
              title={copy.purgeTitle}
              description={copy.purgeDescription(label)}
              confirmLabel={copy.purgeConfirm}
              busyLabel={copy.purging}
              errorFallback={copy.purgeFailed}
              onConfirm={onPurge}
            />
          </>
        ) : (
          <>
            <label className="flex items-center gap-1.5 text-sm" title={copy.keepHint}>
              <input
                type="checkbox"
                className="size-4 accent-primary"
                checked={image.kept}
                disabled={busy}
                onChange={(event) => {
                  const kept = event.target.checked;
                  void run(async () => onChanged(await keepImage(image.id, kept)), copy.keepFailed);
                }}
              />
              {copy.keep}
            </label>
            {src ? (
              <Button asChild variant="outline" size="sm">
                <a href={src} target="_blank" rel="noopener noreferrer" aria-label={copy.openLabel(label)}>
                  {copy.open}
                </a>
              </Button>
            ) : null}
            <ConfirmDialog
              trigger={
                <Button variant="outline" size="sm" disabled={busy}>
                  {copy.trash}
                </Button>
              }
              title={copy.trashTitle}
              description={copy.trashDescription(label, trashDays)}
              confirmLabel={copy.trash}
              busyLabel={copy.trashing}
              errorFallback={copy.trashFailed}
              onConfirm={async () => {
                await trashImage(image.id);
                onMoved();
              }}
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
