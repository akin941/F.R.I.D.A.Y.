"use client";

import { useId, useRef } from "react";
import { CircleAlert, CircleCheck, FileText, ImageIcon, LoaderCircle, RotateCcw, X } from "lucide-react";
import { Button } from "@/components/ui/button";
import type { ComposerAttachment, ComposerAttachments } from "@/components/chat/useComposerAttachments";
import { attachmentImageUrl } from "@/lib/api/attachments";
import { formatBytes } from "@/lib/api/media";
import { tr } from "@/lib/i18n/tr";
import type { ApiAttachmentLimits, ApiAttachmentModels } from "@/types/api";

const copy = tr.chat.attachments;

/**
 * What the owner should know before sending (Phase 22 D6, D15). Advice only:
 * the server decides, and may know of a model that has come or gone since.
 */
export function attachmentNotices(
  items: ComposerAttachment[],
  models: ApiAttachmentModels | null,
  personal: boolean,
  localOnly = false,
): {
  privacy: string | null;
  mixed: string | null;
  model: string | null;
  cloudUsable: boolean;
  cloudReason: string;
} {
  const files = items.filter((item) => item.state !== "failed" && item.state !== "gone");
  const image = files.some((item) => item.kind === "image");
  // The whole message is one call: one picture makes it a vision call.
  const cloud = !models || (image ? models.vision.cloud : models.chat_cloud);
  const local = !models || (image ? models.vision.local : models.chat_local);
  const staysLocal = files.some((item) => !item.cloudAllowed);
  if (localOnly) {
    // Consent changes nothing here: no file of this conversation goes out.
    return {
      privacy: null,
      mixed: null,
      model: files.length > 0 && !local ? tr.chat.streamErrors.conversation_local_only! : null,
      cloudUsable: false,
      cloudReason: copy.cloudLocalOnly,
    };
  }
  let model: string | null = null;
  if (files.length > 0 && !local && (staysLocal || !cloud)) {
    if (cloud) model = image ? copy.models.imageNeedsConsent : copy.models.documentNeedsConsent;
    else model = image ? copy.models.imageNone : copy.models.documentNone;
  }
  return {
    privacy: staysLocal && !personal ? copy.privacyNotice : null,
    mixed: staysLocal && files.some((item) => item.cloudAllowed) ? copy.mixedConsent : null,
    model,
    cloudUsable: cloud,
    cloudReason: copy.cloudUnavailable,
  };
}

/** Why the message cannot be sent yet because of its files; null when it can. */
export function attachmentsBlock(items: ComposerAttachment[]): string | null {
  if (items.some((item) => item.state === "uploading")) return copy.waitForUploads;
  if (items.some((item) => item.state === "failed")) return copy.fixFailed;
  if (items.some((item) => item.state === "gone")) return copy.fixGone;
  return null;
}

/**
 * The files of the message being written, above the text box (Phase 22 D15):
 * one chip each with its state, its own cloud switch (off by default) and
 * "Kaldır", then what sending them means.
 */
export function AttachmentTray({
  workspaceId,
  attachments,
  models,
  limits,
  personal,
  localOnly,
  onEmptied,
}: {
  workspaceId: string;
  attachments: ComposerAttachments;
  models: ApiAttachmentModels | null;
  limits: ApiAttachmentLimits | null;
  /** The conversation already holds personal data: nothing left to warn about. */
  personal: boolean;
  /** Only models on this Mac answer here, whatever a file's consent. */
  localOnly: boolean;
  /** The last chip was removed: where focus goes then. */
  onEmptied: () => void;
}) {
  const { items, problems, live } = attachments;
  const removeButtons = useRef(new Map<string, HTMLButtonElement>());
  const cloudReasonId = useId();
  const notices = attachmentNotices(items, models, personal, localOnly);
  const block = attachmentsBlock(items);

  function remove(index: number) {
    const neighbour = items[index + 1] ?? items[index - 1];
    const button = neighbour && removeButtons.current.get(neighbour.key);
    if (button) button.focus();
    else onEmptied();
    attachments.remove(items[index]!.key);
  }

  return (
    <div className="mx-auto w-full max-w-3xl" data-testid="attachment-tray">
      <p className="sr-only" role="status" data-testid="attachment-live">
        {live}
      </p>
      {problems.length > 0 ? (
        <div role="alert" className="mb-2 flex flex-col gap-1 text-xs text-destructive">
          {problems.map((problem) => (
            <p key={problem} className="flex items-start gap-1.5 break-words">
              <CircleAlert aria-hidden className="mt-0.5 size-3.5 shrink-0" />
              <span className="min-w-0">{problem}</span>
            </p>
          ))}
        </div>
      ) : null}
      {items.length > 0 ? (
        // One sideways row on a phone, so four files never push the chat away.
        <ul
          aria-label={copy.list}
          className="mb-2 flex gap-2 overflow-x-auto sm:grid sm:grid-cols-2 sm:overflow-visible"
        >
          {items.map((item, index) => (
            <Chip
              key={item.key}
              item={item}
              workspaceId={workspaceId}
              cloudUsable={notices.cloudUsable}
              cloudReasonId={cloudReasonId}
              onCloud={(allowed) => attachments.setCloud(item.key, allowed)}
              onRetry={() => attachments.retry(item.key)}
              onRemove={() => remove(index)}
              removeRef={(element) => {
                if (element) removeButtons.current.set(item.key, element);
                else removeButtons.current.delete(item.key);
              }}
            />
          ))}
        </ul>
      ) : null}
      <div role="status" data-testid="attachment-notices" className="text-xs">
        {notices.model || notices.privacy || notices.mixed ? (
          <div className="mb-2 flex flex-col gap-1">
            {notices.model ? <p className="font-medium text-warning">{notices.model}</p> : null}
            {notices.privacy ? <p className="text-warning">{notices.privacy}</p> : null}
            {notices.mixed ? <p className="text-muted-foreground">{notices.mixed}</p> : null}
          </div>
        ) : null}
      </div>
      {items.length > 0 ? (
        <div className="mb-2 flex flex-col gap-1 text-xs text-muted-foreground">
          {block ? <p>{block}</p> : null}
          {notices.cloudUsable ? null : <p id={cloudReasonId}>{notices.cloudReason}</p>}
          {limits ? <p>{copy.retention(limits.unattached_hours, limits.retention_days)}</p> : null}
        </div>
      ) : null}
    </div>
  );
}

function Chip({
  item,
  workspaceId,
  cloudUsable,
  cloudReasonId,
  onCloud,
  onRetry,
  onRemove,
  removeRef,
}: {
  item: ComposerAttachment;
  workspaceId: string;
  cloudUsable: boolean;
  cloudReasonId: string;
  onCloud: (allowed: boolean) => void;
  onRetry: () => void;
  onRemove: () => void;
  removeRef: (element: HTMLButtonElement | null) => void;
}) {
  const usable = item.state === "uploading" || item.state === "ready";
  const picture = item.kind === "image" && usable ? attachmentImageUrl(workspaceId, item.id) : null;
  const Icon = item.kind === "image" ? ImageIcon : FileText;
  return (
    <li
      className="flex w-64 shrink-0 items-start gap-2 rounded-md border border-border p-2 text-xs sm:w-auto"
      data-testid="attachment-chip"
      data-state={item.state}
    >
      {picture ? (
        // eslint-disable-next-line @next/next/no-img-element -- an owner-only BFF image route, never optimised or cached
        <img
          src={picture}
          alt=""
          width={40}
          height={40}
          className="size-10 shrink-0 rounded bg-muted object-cover"
        />
      ) : (
        <span aria-hidden className="flex size-10 shrink-0 items-center justify-center rounded bg-muted">
          <Icon className="size-5 text-muted-foreground" />
        </span>
      )}
      <div className="flex min-w-0 flex-1 flex-col gap-1">
        <span className="truncate font-medium" title={item.name}>
          {item.name}
        </span>
        <span className="flex flex-wrap items-center gap-x-1.5 text-muted-foreground">
          <span>{copy.kinds[item.kind]}</span>
          {item.size !== null ? <span>{formatBytes(item.size)}</span> : null}
          {item.pageCount !== null ? <span>{copy.pages(item.pageCount)}</span> : null}
          <ChipState item={item} />
        </span>
        {item.error ? <span className="break-words text-destructive">{item.error}</span> : null}
        {item.state === "gone" ? (
          <span className="break-words text-destructive">{copy.goneHint}</span>
        ) : null}
        {item.truncated ? <span className="text-warning">{copy.storedTruncated}</span> : null}
        {usable ? (
          <label className="flex items-center gap-1.5">
            <input
              type="checkbox"
              role="switch"
              className="size-4 accent-primary"
              aria-label={copy.cloudFor(item.name)}
              aria-describedby={cloudUsable ? undefined : cloudReasonId}
              checked={item.cloudAllowed}
              // Never locked in the "on" position.
              disabled={!cloudUsable && !item.cloudAllowed}
              onChange={(event) => onCloud(event.target.checked)}
            />
            {copy.cloud}
          </label>
        ) : item.retryable ? (
          <span>
            <Button
              type="button"
              variant="outline"
              size="xs"
              aria-label={copy.retryUpload(item.name)}
              onClick={onRetry}
            >
              <RotateCcw aria-hidden />
              {copy.retryUploadShort}
            </Button>
          </span>
        ) : null}
      </div>
      <Button
        ref={removeRef}
        type="button"
        variant="ghost"
        size="icon-xs"
        aria-label={copy.remove(item.name)}
        title={copy.removeShort}
        onClick={onRemove}
      >
        <X aria-hidden />
      </Button>
    </li>
  );
}

function ChipState({ item }: { item: ComposerAttachment }) {
  const [Icon, text, className] =
    item.state === "uploading"
      ? [LoaderCircle, copy.uploading, "motion-safe:animate-spin"]
      : item.state === "failed"
        ? [CircleAlert, copy.failed, "text-destructive"]
        : item.state === "gone"
          ? [CircleAlert, copy.gone, "text-destructive"]
          : [CircleCheck, copy.ready, ""];
  return (
    <span className="inline-flex items-center gap-1">
      <Icon aria-hidden className={`size-3.5 ${className}`} />
      {text}
    </span>
  );
}
