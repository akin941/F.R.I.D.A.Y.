"use client";

import { useRef } from "react";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { useWorkspace } from "@/contexts/workspace-context";
import { trashAttachment } from "@/lib/api/attachments";
import { ApiError } from "@/lib/api-client";
import { tr } from "@/lib/i18n/tr";
import { TRASH_RETENTION_DAYS_DEFAULT } from "@/lib/trash";
import type { ApiMessageAttachment } from "@/types/api";

const copy = tr.chat.attachments;

/** A sent file the owner wants to delete, and the "Sil" button that asked. */
export interface DeletableAttachment {
  id: string;
  kind: ApiMessageAttachment["kind"];
  name: string;
  opener: HTMLElement;
}

/**
 * "Sil" on a sent file: to the trash, reversible (ADR-009). A file that is
 * already gone (another tab, the retention sweep) is what the owner asked
 * for, so it is not an error; any other failure stays in the dialog.
 */
export function DeleteAttachmentDialog({
  workspaceId,
  file,
  onTrashed,
  onAnnounce,
  onClose,
  focusFallback,
}: {
  workspaceId: string;
  file: DeletableAttachment;
  onTrashed: (file: DeletableAttachment) => void;
  /** After the dialog has closed: until then the page, live regions included,
   *  may be hidden from a screen reader. `already`: the server had no live
   *  file with this id any more. */
  onAnnounce: (file: DeletableAttachment, already: boolean) => void;
  onClose: () => void;
  /** Takes focus when the file's card is no longer on the page. */
  focusFallback: () => void;
}) {
  const retentionDays = useWorkspace().trashRetentionDays ?? TRASH_RETENTION_DAYS_DEFAULT;
  const card = useRef(file.opener.closest<HTMLElement>("li"));
  const trashed = useRef<{ already: boolean } | null>(null);

  async function handleConfirm() {
    let already = false;
    try {
      await trashAttachment(workspaceId, file.id);
    } catch (err) {
      if (!(err instanceof ApiError) || err.code !== "attachment_not_found") throw err;
      already = true;
    }
    trashed.current = { already };
    onTrashed(file);
  }

  return (
    <ConfirmDialog
      open
      onOpenChange={(open) => {
        if (!open) onClose();
      }}
      title={copy.deleteTitle}
      description={
        <span className="break-words">
          {copy.deleteDescription(file.name, retentionDays)}
          {file.kind === "document" ? ` ${copy.deleteKeepsKnowledge}` : null}
        </span>
      }
      confirmLabel={tr.confirm.trash.confirm}
      busyLabel={tr.confirm.trash.deleting}
      errorFallback={copy.deleteFailed}
      onConfirm={handleConfirm}
      onClosed={() => {
        // The "Sil" button goes with the file; its card stays.
        const target = trashed.current ? card.current : file.opener;
        if (target?.isConnected) target.focus();
        else focusFallback();
        if (trashed.current) onAnnounce(file, trashed.current.already);
      }}
    />
  );
}
