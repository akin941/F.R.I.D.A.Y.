"use client";

import { useEffect, useRef, useState } from "react";
import { trashAttachment, uploadAttachment } from "@/lib/api/attachments";
import { ApiError } from "@/lib/api-client";
import { UndecodablePictureError } from "@/lib/attachments/encode-picture";
import {
  FileTooLargeError,
  attachmentKind,
  prepareUpload,
  type UploadLimits,
} from "@/lib/attachments/files";
import { messageForError } from "@/lib/i18n/error-codes";
import { tr } from "@/lib/i18n/tr";
import type { ApiMessageAttachment, AttachmentKind } from "@/types/api";

const copy = tr.chat.attachments;

/** One file in the composer. */
export interface ComposerAttachment {
  key: string;
  kind: AttachmentKind;
  /** The owner's file name: plain text, never markup. */
  name: string;
  size: number | null;
  state: "uploading" | "ready" | "failed";
  error: string | null;
  /** Could the same upload work later? */
  retryable: boolean;
  /** The stored file's id, once uploaded. */
  id: string | null;
  width: number | null;
  height: number | null;
  truncated: boolean;
  /** This owner's consent for this file in the message being written. */
  cloudAllowed: boolean;
  /** Uploaded here and in no message yet: "Kaldır" also trashes it. */
  unused: boolean;
}

/** The composer's file as the message list would show it. */
export function asMessageAttachment(item: ComposerAttachment): ApiMessageAttachment {
  return {
    id: item.id,
    kind: item.kind,
    label: item.name,
    width: item.width,
    height: item.height,
    page_count: null,
    truncated: item.truncated,
    cloud_allowed: item.cloudAllowed,
    available: true,
  };
}

function uploadError(err: unknown): { error: string; retryable: boolean } {
  if (err instanceof UndecodablePictureError) return { error: copy.undecodable, retryable: false };
  if (err instanceof FileTooLargeError) {
    return { error: messageForError("attachment_too_large", 413), retryable: false };
  }
  if (!(err instanceof ApiError)) return { error: copy.uploadFailed, retryable: true };
  const reason = typeof err.body.reason === "string" ? copy.invalidReasons[err.body.reason] : null;
  const error =
    err.code === "attachment_invalid" && reason
      ? reason
      : err.specific
        ? err.message
        : copy.uploadFailed;
  return { error, retryable: ![400, 413, 415].includes(err.status) };
}

/**
 * The files of the message being written (Phase 22 D15). Each file is
 * uploaded as soon as it is added; nothing is sent to a model until the
 * owner sends the message. Consent starts off for every file, also for one
 * added again from an old message, and leaves with the sent message.
 */
export function useComposerAttachments(workspaceId: string, limits: UploadLimits) {
  const [items, setItems] = useState<ComposerAttachment[]>([]);
  const [problems, setProblems] = useState<string[]>([]);
  const [live, setLive] = useState("");
  // The same list for the async upload steps, which outlive a render.
  const itemsRef = useRef<ComposerAttachment[]>([]);
  const filesRef = useRef(new Map<string, File>());
  const uploadsRef = useRef(new Map<string, AbortController>());
  const nextKeyRef = useRef(0);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    const uploads = uploadsRef.current;
    return () => {
      mountedRef.current = false;
      // Another workspace or page: stop sending; what was stored unused
      // expires by itself.
      for (const controller of uploads.values()) controller.abort();
      uploads.clear();
    };
  }, []);

  function update(change: (prev: ComposerAttachment[]) => ComposerAttachment[]) {
    itemsRef.current = change(itemsRef.current);
    setItems(itemsRef.current);
  }

  function patch(key: string, fields: Partial<ComposerAttachment>) {
    update((prev) => prev.map((item) => (item.key === key ? { ...item, ...fields } : item)));
  }

  function newKey(): string {
    nextKeyRef.current += 1;
    return `attachment-${nextKeyRef.current}`;
  }

  async function upload(key: string) {
    const item = itemsRef.current.find((row) => row.key === key);
    const file = filesRef.current.get(key);
    if (!mountedRef.current || !item || !file || uploadsRef.current.has(key)) return;
    const controller = new AbortController();
    uploadsRef.current.set(key, controller);
    patch(key, { state: "uploading", error: null });
    setLive(copy.live.uploading(item.name));
    try {
      const prepared = await prepareUpload(file, item.kind, limits);
      if (controller.signal.aborted) return;
      const row = await uploadAttachment(workspaceId, prepared, controller.signal);
      if (controller.signal.aborted) {
        // Removed while the answer was on its way.
        void trashAttachment(workspaceId, row.id).catch(() => undefined);
        return;
      }
      filesRef.current.delete(key);
      patch(key, {
        state: "ready",
        id: row.id,
        name: row.label || item.name,
        size: row.size,
        width: row.width,
        height: row.height,
        truncated: row.truncated,
        unused: true,
      });
      setLive(copy.live.ready(item.name));
    } catch (err) {
      if (controller.signal.aborted) return;
      const failure = uploadError(err);
      patch(key, { state: "failed", ...failure });
      setLive(copy.live.failed(item.name, failure.error));
    } finally {
      if (uploadsRef.current.get(key) === controller) uploadsRef.current.delete(key);
    }
  }

  /** Why one more file of `kind` does not fit into this message, if so. */
  function full(list: ComposerAttachment[], kind: AttachmentKind): string | null {
    if (list.length >= limits.per_message) return copy.tooMany(limits.per_message);
    const images = list.filter((item) => item.kind === "image").length;
    return kind === "image" && images >= limits.images_per_message
      ? copy.tooManyImages(limits.images_per_message)
      : null;
  }

  function blank(kind: AttachmentKind, name: string): ComposerAttachment {
    return {
      key: newKey(),
      kind,
      name,
      size: null,
      state: "uploading",
      error: null,
      retryable: false,
      id: null,
      width: null,
      height: null,
      truncated: false,
      cloudAllowed: false,
      unused: false,
    };
  }

  function add(files: File[]) {
    const refused = new Set<string>();
    const added: ComposerAttachment[] = [];
    for (const file of files) {
      const kind = attachmentKind(file);
      if (!kind) {
        refused.add(
          copy.refusedFile(file.name, messageForError("attachment_unsupported_type", 415)),
        );
        continue;
      }
      const reason = full([...itemsRef.current, ...added], kind);
      if (reason) {
        refused.add(reason);
        continue;
      }
      const item = { ...blank(kind, file.name || copy.unnamed), size: file.size };
      filesRef.current.set(item.key, file);
      added.push(item);
    }
    setProblems([...refused]);
    update((prev) => [...prev, ...added]);
    void (async () => {
      // One after the other: decoding several large photos at once is heavy.
      for (const item of added) await upload(item.key);
    })();
  }

  /** "Tekrar ekle": a file of an old message, with consent off again. */
  function addAgain(source: ApiMessageAttachment) {
    if (!source.id || !source.available) return;
    const reason = itemsRef.current.some((item) => item.id === source.id)
      ? copy.alreadyAdded
      : full(itemsRef.current, source.kind);
    setProblems(reason ? [reason] : []);
    if (reason) return;
    const item: ComposerAttachment = {
      ...blank(source.kind, source.label || copy.unnamed),
      state: "ready",
      id: source.id,
      width: source.width,
      height: source.height,
      truncated: source.truncated,
    };
    update((prev) => [...prev, item]);
    setLive(copy.live.ready(item.name));
  }

  function remove(key: string) {
    const item = itemsRef.current.find((row) => row.key === key);
    if (!item) return;
    uploadsRef.current.get(key)?.abort();
    uploadsRef.current.delete(key);
    filesRef.current.delete(key);
    update((prev) => prev.filter((row) => row.key !== key));
    setProblems([]);
    setLive(copy.live.removed(item.name));
    if (item.id && item.unused) {
      // Best effort: an unused file moves to the trash by itself later.
      void trashAttachment(workspaceId, item.id).catch(() => undefined);
    }
  }

  /** The message was sent: the composer starts empty, consent included. */
  function clear() {
    update(() => []);
    setProblems([]);
    setLive("");
  }

  /** The message was refused and nothing was stored: it is back as it was. */
  function restore(sent: ComposerAttachment[]) {
    update((prev) => [
      ...sent,
      ...prev.filter((item) => !sent.some((row) => row.key === item.key)),
    ]);
  }

  /** Consent is for one message in one conversation. */
  function resetConsent() {
    update((prev) =>
      prev.map((item) => (item.cloudAllowed ? { ...item, cloudAllowed: false } : item)),
    );
  }

  return {
    items,
    problems,
    live,
    add,
    addAgain,
    remove,
    retry: (key: string) => void upload(key),
    setCloud: (key: string, cloudAllowed: boolean) => patch(key, { cloudAllowed }),
    clear,
    restore,
    resetConsent,
  };
}

export type ComposerAttachments = ReturnType<typeof useComposerAttachments>;
