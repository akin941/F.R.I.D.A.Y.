"use client";

import { apiDelete, apiGetJson, apiPostJson } from "@/lib/api-client";

/** The owner's RSS/Atom feeds (Phase 15 D4) over `/api/connectors/feeds*`. */

export interface Feed {
  id: string;
  workspace: string;
  name: string;
  url: string;
  created_at: string;
  deleted_at: string | null;
}

const ws = (workspaceId: string) => `workspace=${encodeURIComponent(workspaceId)}`;
const id = (value: string) => encodeURIComponent(value);

export function fetchFeeds(workspaceId: string, trashed = false): Promise<{ results: Feed[] }> {
  return apiGetJson(`/api/connectors/feeds?${ws(workspaceId)}${trashed ? "&trashed=1" : ""}`);
}

export function addFeed(workspaceId: string, body: { name: string; url: string }): Promise<Feed> {
  return apiPostJson(`/api/connectors/feeds?${ws(workspaceId)}`, body);
}

export function trashFeed(feedId: string): Promise<void> {
  return apiDelete(`/api/connectors/feeds/${id(feedId)}`);
}

export function restoreFeed(feedId: string): Promise<Feed> {
  return apiPostJson(`/api/connectors/feeds/${id(feedId)}/restore`);
}
