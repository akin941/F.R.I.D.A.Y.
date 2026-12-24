"use client";

import { apiDelete, apiGetJson, apiPostForm, apiPostJson } from "@/lib/api-client";
import type {
  ApiAttachment,
  ApiAttachmentPage,
  ApiAttachmentStatus,
  KnowledgeSensitivity,
} from "@/types/api";

/**
 * Chat attachments (Phase 22 D10) over `/api/attachments/*`. Only one of these
 * calls can lead to a model: a document saved as "normal" knowledge is
 * embedded, which is why that needs `confirm_cloud`.
 */

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const ws = (workspaceId: string) => `workspace=${encodeURIComponent(workspaceId)}`;

/** `personal`: for a conversation that already holds personal data. */
export function fetchAttachmentStatus(
  workspaceId: string,
  personal: boolean,
): Promise<ApiAttachmentStatus> {
  return apiGetJson(
    `/api/attachments/status?${ws(workspaceId)}${personal ? "&personal_data=true" : ""}`,
  );
}

export function uploadAttachment(
  workspaceId: string,
  file: File,
  signal?: AbortSignal,
): Promise<ApiAttachment> {
  const form = new FormData();
  form.append("file", file, file.name);
  return apiPostForm(`/api/attachments?${ws(workspaceId)}`, form, { signal });
}

export function trashAttachment(workspaceId: string, id: string): Promise<void> {
  return apiDelete(`/api/attachments/${encodeURIComponent(id)}?${ws(workspaceId)}`);
}

export function restoreAttachment(workspaceId: string, id: string): Promise<ApiAttachment> {
  return apiPostJson(`/api/attachments/${encodeURIComponent(id)}/restore?${ws(workspaceId)}`);
}

/** D9: a copy of a document's text in the knowledge base. `normal` without
 *  `confirm_cloud` is refused (409). */
export function saveAttachmentToKnowledge(
  workspaceId: string,
  id: string,
  body: { title: string; sensitivity: KnowledgeSensitivity; confirm_cloud: boolean },
): Promise<{ document_id: string }> {
  return apiPostJson(`/api/attachments/${encodeURIComponent(id)}/to-knowledge?${ws(workspaceId)}`, body);
}

/** Pages of 50 the trash view reads: as many as one purge request may name. */
export const TRASH_PAGES_MAX = 4;

/** The trashed attachments, newest first; `more` when not all were read. */
export async function fetchTrashedAttachments(
  workspaceId: string,
): Promise<{ attachments: ApiAttachment[]; more: boolean }> {
  // By id: a row trashed between two reads moves the others to the next page.
  const rows = new Map<string, ApiAttachment>();
  let more = true;
  for (let page = 1; more && page <= TRASH_PAGES_MAX; page += 1) {
    const found = await apiGetJson<ApiAttachmentPage>(
      `/api/attachments/trash?${ws(workspaceId)}&page=${page}`,
    );
    for (const row of found.attachments) rows.set(row.id, row);
    more = found.has_next;
  }
  return { attachments: [...rows.values()], more };
}

/** Live files looked through before giving up: 1 000. */
export const LIVE_PAGES_MAX = 20;

/**
 * Which of `ids` are no longer live (trashed or purged). There is no read of
 * one attachment, so this pages through the live list until it has met every
 * id; empty when the list is too long to be sure.
 */
export async function missingAttachments(
  workspaceId: string,
  ids: string[],
): Promise<Set<string>> {
  const missing = new Set(ids);
  for (let page = 1; missing.size > 0 && page <= LIVE_PAGES_MAX; page += 1) {
    const found = await apiGetJson<ApiAttachmentPage>(
      `/api/attachments?${ws(workspaceId)}&page=${page}`,
    );
    for (const row of found.attachments) missing.delete(row.id);
    if (!found.has_next) return missing;
  }
  return new Set();
}

/** The BFF URL of a picture (`<img src>`), or null for a malformed id. */
export function attachmentImageUrl(workspaceId: string, id: string | null): string | null {
  return id && UUID.test(id) ? `/api/attachments/${id}/image?${ws(workspaceId)}` : null;
}
