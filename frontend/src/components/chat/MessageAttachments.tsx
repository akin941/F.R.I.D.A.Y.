"use client";

import { useState } from "react";
import Link from "next/link";
import { BookPlus, Cloud, FileText, FileX, ImageIcon, Paperclip, Trash2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { attachmentImageUrl } from "@/lib/api/attachments";
import { tr } from "@/lib/i18n/tr";
import type { ApiMessageAttachment } from "@/types/api";

const copy = tr.chat.attachments;

/**
 * The files of a sent message (Phase 22 D15). A trashed file is named and
 * points to the trash; a purged one has neither id nor name left. File
 * names are plain text.
 */
export function MessageAttachments({
  attachments,
  workspaceId,
  onAgain,
  onToKnowledge,
  onDelete,
}: {
  attachments: ApiMessageAttachment[];
  workspaceId: string;
  /** "Tekrar ekle": the file joins the message being written. */
  onAgain?: (attachment: ApiMessageAttachment) => void;
  /** "Bilgi tabanına ekle", for documents: opens the dialog (D9). */
  onToKnowledge?: (attachment: ApiMessageAttachment) => void;
  /** "Sil": opens the confirmation; `opener` is the button. */
  onDelete?: (attachment: ApiMessageAttachment, opener: HTMLElement) => void;
}) {
  if (attachments.length === 0) return null;
  return (
    <ul
      aria-label={copy.sentList}
      className="flex max-w-[85%] flex-wrap justify-end gap-2"
      data-testid="message-attachments"
    >
      {attachments.map((attachment, index) => (
        <SentAttachment
          // Purged files have no id; the order never changes.
          key={index}
          attachment={attachment}
          workspaceId={workspaceId}
          onAgain={onAgain}
          onToKnowledge={onToKnowledge}
          onDelete={onDelete}
        />
      ))}
    </ul>
  );
}

function SentAttachment({
  attachment,
  workspaceId,
  onAgain,
  onToKnowledge,
  onDelete,
}: {
  attachment: ApiMessageAttachment;
  workspaceId: string;
  onAgain?: (attachment: ApiMessageAttachment) => void;
  onToKnowledge?: (attachment: ApiMessageAttachment) => void;
  onDelete?: (attachment: ApiMessageAttachment, opener: HTMLElement) => void;
}) {
  const [broken, setBroken] = useState(false);
  const name = attachment.label || copy.unnamed;
  const available = attachment.available && attachment.id !== null;
  const picture =
    available && attachment.kind === "image" && !broken
      ? attachmentImageUrl(workspaceId, attachment.id)
      : null;
  const Icon = !available ? FileX : attachment.kind === "image" ? ImageIcon : FileText;

  return (
    <li
      // Takes focus when its file is deleted and the "Sil" button goes away.
      tabIndex={-1}
      className="flex max-w-60 flex-col gap-1.5 rounded-md border border-border p-2 text-xs"
      data-testid="message-attachment"
    >
      {picture ? (
        // eslint-disable-next-line @next/next/no-img-element -- an owner-only BFF image route, never optimised or cached
        <img
          src={picture}
          alt={copy.imageAlt(name)}
          width={160}
          height={112}
          className="h-28 w-40 rounded bg-muted object-contain"
          onError={() => setBroken(true)}
        />
      ) : null}
      <span className="flex items-start gap-1.5">
        {picture ? null : <Icon aria-hidden className="size-4 shrink-0 text-muted-foreground" />}
        {attachment.id === null ? (
          <span className="text-muted-foreground">{copy.deleted}</span>
        ) : (
          <span className="min-w-0 break-words">{name}</span>
        )}
      </span>
      {attachment.id !== null && !attachment.available ? (
        <span className="text-muted-foreground">
          {copy.inTrash}.{" "}
          <Link href="/trash" className="underline underline-offset-4">
            {copy.openTrash}
          </Link>
        </span>
      ) : null}
      {attachment.page_count !== null ? (
        <span className="text-muted-foreground">{copy.pages(attachment.page_count)}</span>
      ) : null}
      {attachment.truncated ? <span className="text-warning">{copy.storedTruncated}</span> : null}
      {attachment.cloud_allowed ? (
        <span className="inline-flex items-center gap-1 text-muted-foreground">
          <Cloud aria-hidden className="size-3.5" />
          {copy.cloudAllowed}
        </span>
      ) : null}
      {available && onAgain ? (
        <Button
          type="button"
          variant="ghost"
          size="xs"
          className="self-start"
          aria-label={copy.againFor(name)}
          onClick={() => onAgain(attachment)}
        >
          <Paperclip aria-hidden />
          {copy.again}
        </Button>
      ) : null}
      {available && attachment.kind === "document" && onToKnowledge ? (
        <Button
          type="button"
          variant="ghost"
          size="xs"
          className="self-start"
          aria-label={copy.toKnowledgeFor(name)}
          onClick={() => onToKnowledge(attachment)}
        >
          <BookPlus aria-hidden />
          {copy.toKnowledge}
        </Button>
      ) : null}
      {available && onDelete ? (
        <Button
          type="button"
          variant="ghost"
          size="xs"
          className="self-start"
          aria-label={copy.deleteFor(name)}
          onClick={(event) => onDelete(attachment, event.currentTarget)}
        >
          <Trash2 aria-hidden />
          {copy.delete}
        </Button>
      ) : null}
    </li>
  );
}
