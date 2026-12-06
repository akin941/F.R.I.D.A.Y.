"use client";

import { apiDelete, apiGetJson, apiPostJson } from "@/lib/api-client";

/** The owner's browser allowlist (Phase 17 D4) over `/api/connectors/browser/hosts*`. */

export interface BrowserHost {
  id: string;
  workspace: string;
  host: string;
  include_subdomains: boolean;
  created_at: string;
  deleted_at: string | null;
}

const ws = (workspaceId: string) => `workspace=${encodeURIComponent(workspaceId)}`;
const id = (value: string) => encodeURIComponent(value);

export function fetchBrowserHosts(workspaceId: string, trashed = false): Promise<{ results: BrowserHost[] }> {
  return apiGetJson(`/api/connectors/browser/hosts?${ws(workspaceId)}${trashed ? "&trashed=1" : ""}`);
}

export function addBrowserHost(
  workspaceId: string,
  body: { host: string; include_subdomains: boolean },
): Promise<BrowserHost> {
  return apiPostJson(`/api/connectors/browser/hosts?${ws(workspaceId)}`, body);
}

export function trashBrowserHost(hostId: string): Promise<void> {
  return apiDelete(`/api/connectors/browser/hosts/${id(hostId)}`);
}

export function restoreBrowserHost(hostId: string): Promise<BrowserHost> {
  return apiPostJson(`/api/connectors/browser/hosts/${id(hostId)}/restore`);
}

/** The BFF URL of one screenshot (`<img src>`), or null for a malformed id. */
export function browserCaptureUrl(captureId: string): string | null {
  return /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/.test(captureId)
    ? `/api/connectors/browser/captures/${captureId}`
    : null;
}
