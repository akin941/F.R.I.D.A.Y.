"use client";

import { ApiError, apiGetJson, apiPatchJson, apiPostForm, apiPostJson } from "@/lib/api-client";
import type {
  WorkshopBuild,
  WorkshopBuildPage,
  WorkshopCall,
  WorkshopDraft,
  WorkshopDraftList,
  WorkshopFinish,
  WorkshopFinishList,
  WorkshopMesh,
  WorkshopMode,
  WorkshopProviderClass,
  WorkshopReceipt,
  WorkshopReference,
  WorkshopRevertResult,
  WorkshopStatus,
  WorkshopVersionDetail,
  WorkshopVersionList,
} from "@/lib/workshop/types";

/**
 * The Workshop client over `/api/workshop/*` (Phase 7 brief D7, D12). Only
 * `startCall` spends money, and only the prompt box's send button calls it
 * (the owner's click is the confirm). Revert, shelf, rename, trash and
 * restore never make a model call. Downloads are not fetched here at all:
 * they are plain `<a download>` links to `exportUrl` (brief D9).
 */

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;

export function isUuid(value: unknown): value is string {
  return typeof value === "string" && UUID.test(value);
}

function id(value: string): string {
  if (!isUuid(value)) throw new Error("invalid id");
  return value;
}

function versionNumber(value: number): number {
  if (!Number.isSafeInteger(value) || value < 1) throw new Error("invalid version number");
  return value;
}

const ws = (workspaceId?: string) =>
  workspaceId && isUuid(workspaceId) ? `workspace=${workspaceId}` : "";

function withQuery(path: string, ...parts: string[]): string {
  const query = parts.filter(Boolean).join("&");
  return query ? `${path}?${query}` : path;
}

export const STATUS_PATH = "/api/workshop/status";

export function fetchStatus(workspaceId?: string): Promise<WorkshopStatus> {
  return apiGetJson(withQuery(STATUS_PATH, ws(workspaceId)));
}

export type BuildListKind = "shelf" | "recent" | "trash";

export function fetchBuilds(kind: BuildListKind, workspaceId?: string, page = 1): Promise<WorkshopBuildPage> {
  const pageQuery = page > 1 ? `page=${versionNumber(page)}` : "";
  if (kind === "trash") return apiGetJson(withQuery("/api/workshop/builds/trash", ws(workspaceId), pageQuery));
  return apiGetJson(
    withQuery("/api/workshop/builds", ws(workspaceId), kind === "shelf" ? "shelf=1" : "", pageQuery),
  );
}

export function fetchBuild(buildId: string): Promise<WorkshopBuild> {
  return apiGetJson(`/api/workshop/builds/${id(buildId)}`);
}

export function updateBuild(
  buildId: string,
  changes: Partial<Pick<WorkshopBuild, "title" | "on_shelf" | "provider_class">>,
): Promise<WorkshopBuild> {
  return apiPatchJson(`/api/workshop/builds/${id(buildId)}`, changes);
}

export function trashBuild(buildId: string): Promise<WorkshopBuild> {
  return apiPostJson(`/api/workshop/builds/${id(buildId)}/trash`);
}

export function restoreBuild(buildId: string): Promise<WorkshopBuild> {
  return apiPostJson(`/api/workshop/builds/${id(buildId)}/restore`);
}

export function fetchVersions(buildId: string): Promise<WorkshopVersionList> {
  return apiGetJson(`/api/workshop/builds/${id(buildId)}/versions`);
}

export function fetchVersion(buildId: string, number: number): Promise<WorkshopVersionDetail> {
  return apiGetJson(`/api/workshop/builds/${id(buildId)}/versions/${versionNumber(number)}`);
}

/** A new version copying `number` -- zero model calls (brief D10). */
export function revertTo(buildId: string, number: number): Promise<WorkshopRevertResult> {
  return apiPostJson(`/api/workshop/builds/${id(buildId)}/versions/${versionNumber(number)}/revert`);
}

export function fetchMesh(buildId: string, number: number): Promise<WorkshopMesh> {
  return apiGetJson(`/api/workshop/builds/${id(buildId)}/versions/${versionNumber(number)}/mesh`);
}

export function fetchReceipt(buildId: string): Promise<WorkshopReceipt> {
  return apiGetJson(`/api/workshop/builds/${id(buildId)}/receipt`);
}

export function fetchCall(callId: string): Promise<WorkshopCall> {
  return apiGetJson(`/api/workshop/calls/${id(callId)}`);
}

/** Phase 7b D4: the live voice drafts (reads only). */
export function fetchDrafts(workspaceId?: string): Promise<WorkshopDraftList> {
  return apiGetJson(withQuery("/api/workshop/drafts", ws(workspaceId)));
}

/** One live voice draft (the backend records the first open). */
export function fetchDraft(draftId: string, workspaceId?: string): Promise<WorkshopDraft> {
  return apiGetJson(withQuery(`/api/workshop/drafts/${id(draftId)}`, ws(workspaceId)));
}

/** Hide a voice draft (a confirm-class in-app write; no model call). */
export function dismissDraft(draftId: string, workspaceId?: string): Promise<{ id: string; dismissed: boolean }> {
  return apiPostJson(withQuery(`/api/workshop/drafts/${id(draftId)}/dismiss`, ws(workspaceId)));
}

/** `POST calls` -- the only request that spends money (brief D6). */
export async function startCall(
  args: {
    text: string;
    mode: WorkshopMode;
    build?: string | null;
    provider_class?: WorkshopProviderClass;
    /** Phase 7b D4: the voice draft the text came from (marked used). */
    draft?: string | null;
    /** Phase 7b D9: a picture for a new build (`mode` must be "new"). */
    reference?: string | null;
  },
  workspaceId?: string,
): Promise<WorkshopCall> {
  const body: Record<string, unknown> = { text: args.text, mode: args.mode };
  if (args.build) body.build = id(args.build);
  if (args.provider_class) body.provider_class = args.provider_class;
  if (args.draft) body.draft = id(args.draft);
  if (args.reference) body.reference = id(args.reference);
  const response = await apiPostJson<{ call: WorkshopCall }>(
    withQuery("/api/workshop/calls", ws(workspaceId)),
    body,
  );
  return response.call;
}

/**
 * Phase 7b D8: upload one picture. `form` carries the re-encoded `image`
 * (from `encode-image.ts`) and `provider_class`; no model call.
 */
export async function uploadReference(form: FormData, workspaceId?: string): Promise<WorkshopReference> {
  const response = await apiPostForm<{ reference: WorkshopReference }>(
    withQuery("/api/workshop/references", ws(workspaceId)),
    form,
  );
  return response.reference;
}

/** Phase 7b D8: move a picture to the trash (ADR-009; "Görseli çıkar"). */
export function trashReference(referenceId: string, workspaceId?: string): Promise<unknown> {
  return apiPostJson(withQuery(`/api/workshop/references/${id(referenceId)}/trash`, ws(workspaceId)));
}

/**
 * Phase 7b branch 5 (D8): copy one of the owner's generated images into a
 * picture ("Görseller'den seç"); the backend reads it through media's own
 * service and sanitises it again. No model call.
 */
export async function referenceFromMedia(
  imageId: string,
  providerClass: WorkshopProviderClass,
  workspaceId?: string,
): Promise<WorkshopReference> {
  const response = await apiPostJson<{ reference: WorkshopReference }>(
    withQuery("/api/workshop/references/from-media", ws(workspaceId)),
    { image_id: id(imageId), provider_class: providerClass },
  );
  return response.reference;
}

/**
 * Phase 7b D11: request a studio finish of a version. `form` carries the
 * stage `snapshot` and the fields. The backend stores the snapshot and
 * PROPOSES the gated `image_generate` card -- nothing runs (or costs) until
 * the owner approves it on `/approvals`.
 */
export async function requestFinish(
  buildId: string,
  number: number,
  form: FormData,
  workspaceId?: string,
): Promise<WorkshopFinish> {
  const response = await apiPostForm<{ finish: WorkshopFinish }>(
    withQuery(`/api/workshop/builds/${id(buildId)}/versions/${versionNumber(number)}/finish`, ws(workspaceId)),
    form,
  );
  return response.finish;
}

/** Phase 7b D11: the build's studio finishes with their live state. */
export function fetchFinishes(buildId: string): Promise<WorkshopFinishList> {
  return apiGetJson(`/api/workshop/builds/${id(buildId)}/finishes`);
}

/** The BFF URL of a picture's bytes (an `<img src>`), or null for a bad id. */
export function referenceImageUrl(referenceId: string): string | null {
  return isUuid(referenceId) ? `/api/workshop/references/${referenceId}/image` : null;
}

/** The BFF download URL (a plain `<a href download>`), or null for a bad id. */
export function exportUrl(buildId: string, number: number, format: "stl" | "json"): string | null {
  if (!isUuid(buildId) || !Number.isSafeInteger(number) || number < 1) return null;
  return `/api/workshop/builds/${buildId}/versions/${number}/export.${format}`;
}

/**
 * An API error that asking again will not fix: a 4xx other than a timeout
 * or a rate limit (e.g. 404 -- the pack is off, the call or its build is
 * gone). A network error, a 5xx, a 408 or a 429 is transient.
 */
export function isPermanentApiError(error: unknown): boolean {
  return (
    error instanceof ApiError &&
    error.status >= 400 &&
    error.status < 500 &&
    error.status !== 408 &&
    error.status !== 429
  );
}

/** Final call states: nothing more will change on the server. */
export function isFinalStatus(status: WorkshopCall["status"]): boolean {
  return status !== "pending" && status !== "running";
}

/**
 * The poll delay after `attempt` polls: 1.5 s, growing by half each time,
 * never above 5 s (brief D12).
 */
export function pollDelay(attempt: number): number {
  return Math.min(5000, Math.round(1500 * Math.pow(1.5, Math.max(0, attempt))));
}

/** A backend decimal USD string ("0.040000") shown as "$0.04"; "—" when absent. */
export function formatUsd(value: string | null | undefined): string {
  const number = Number(value);
  if (value === null || value === undefined || value === "" || !Number.isFinite(number)) return "—";
  return `$${number.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 4 })}`;
}

export function formatCount(value: number): string {
  return Number.isFinite(value) ? value.toLocaleString("tr-TR") : "—";
}
