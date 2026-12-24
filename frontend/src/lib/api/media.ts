"use client";

import { apiGetJson, apiPostJson } from "@/lib/api-client";
import type {
  ApiApprovalRequest,
  ApiGeneratedImage,
  ApiGeneratedImageList,
  ApiImageOptions,
  ImageProviderClass,
} from "@/types/api";

/**
 * The owner's generated images (Phase 19 D7) over `/api/media/*`. Images
 * are made only through the gated `image_generate` approval and purged
 * early only through the gated `purge_trash` approval (`image_ids`).
 */

const ws = (workspaceId: string) => `workspace=${encodeURIComponent(workspaceId)}`;
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;

export function fetchImages(workspaceId: string, trashed = false): Promise<ApiGeneratedImageList> {
  return apiGetJson(`/api/media/images?${ws(workspaceId)}${trashed ? "&trashed=1" : ""}`);
}

export function fetchImageOptions(workspaceId: string): Promise<ApiImageOptions> {
  return apiGetJson(`/api/media/options?${ws(workspaceId)}`);
}

export function keepImage(imageId: string, kept: boolean): Promise<ApiGeneratedImage> {
  return apiPostJson(`/api/media/images/${encodeURIComponent(imageId)}/keep`, { kept });
}

export function trashImage(imageId: string): Promise<ApiGeneratedImage> {
  return apiPostJson(`/api/media/images/${encodeURIComponent(imageId)}/trash`);
}

export function restoreImage(imageId: string): Promise<ApiGeneratedImage> {
  return apiPostJson(`/api/media/images/${encodeURIComponent(imageId)}/restore`);
}

/** Creates the gated `image_generate` card; nothing runs until the owner approves it. */
export function requestImage(
  workspaceId: string,
  args: { prompt: string; size: string; provider_class: ImageProviderClass },
): Promise<ApiApprovalRequest> {
  return apiPostJson("/api/approvals/requests", {
    workspace: workspaceId,
    tool_name: "image_generate",
    payload: { arguments: args },
  });
}

/** Creates the gated `purge_trash` card for trashed images (ADR-009). */
export function requestImagePurge(workspaceId: string, imageIds: string[]): Promise<ApiApprovalRequest> {
  return apiPostJson("/api/approvals/requests", {
    workspace: workspaceId,
    tool_name: "purge_trash",
    payload: { image_ids: imageIds },
  });
}

/** The BFF URL of one image (`<img src>`), or null for a malformed id. */
export function imageUrl(imageId: string | null | undefined): string | null {
  return imageId && UUID.test(imageId) ? `/api/media/images/${imageId}` : null;
}

/** Phase 7b D10: the BFF URL of a card's reference picture, or null for a malformed id. */
export function referenceUrl(referenceId: string | null | undefined): string | null {
  return referenceId && UUID.test(referenceId) ? `/api/media/references/${referenceId}` : null;
}

/** "12,3 MB" style, Turkish decimal comma. */
export function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  const units = ["KB", "MB", "GB"];
  let value = bytes / 1024;
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit += 1;
  }
  return `${value.toLocaleString("tr-TR", { maximumFractionDigits: 1 })} ${units[unit]}`;
}

/** A backend decimal USD string ("0.040000") shown as "$0.04". */
export function formatUsd(value: string | null | undefined): string {
  const number = Number(value);
  if (value === null || value === undefined || value === "" || !Number.isFinite(number)) return "—";
  return `$${number.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 4 })}`;
}

/** The prompt cut to `max` characters for an `alt` text or a dialog title. */
export function truncatePrompt(prompt: string, max = 80): string {
  const flat = prompt.replace(/\s+/g, " ").trim();
  return flat.length > max ? `${flat.slice(0, max - 1)}…` : flat;
}
