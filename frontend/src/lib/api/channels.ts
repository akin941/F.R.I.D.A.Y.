"use client";

import { apiGetJson, apiPatchJson, apiPostJson } from "@/lib/api-client";

/**
 * Channels (Phase 16 D8) over `/api/channels/*`: the owner's chat
 * accounts, paired peers and pending pairing requests. Owner, web session,
 * personal workspace only (the backend enforces it). No raw sender id ever
 * reaches the browser.
 */

export type ChannelKind = "telegram" | "discord" | "slack" | "signal" | "email";
export type PairingMode = "reply" | "silent";

export interface ChannelAccount {
  id: string;
  workspace: string;
  kind: ChannelKind;
  enabled: boolean;
  personal: boolean;
  pairing_mode: PairingMode;
  last_ok_at: string | null;
  last_error: string;
  pairing_locked_until: string | null;
  created_at: string;
}

export interface ChannelPeer {
  id: string;
  account: string;
  kind: ChannelKind;
  display: string;
  conversation: string;
  paired_at: string;
  revoked_at: string | null;
}

export interface PairingRequest {
  id: string;
  account: string;
  kind: ChannelKind;
  pairing_mode: PairingMode;
  display: string;
  /** Only on a `silent` account (the sender was shown nothing). */
  code: string | null;
  created_at: string;
  expires_at: string;
}

export const CHANNEL_KINDS: ChannelKind[] = ["telegram", "discord", "slack", "signal", "email"];

export const CHANNEL_LABELS: Record<ChannelKind, string> = {
  telegram: "Telegram",
  discord: "Discord",
  slack: "Slack",
  signal: "Signal",
  email: "E-posta",
};

const ws = (workspaceId: string) => `workspace=${encodeURIComponent(workspaceId)}`;
const id = (value: string) => encodeURIComponent(value);

function results<T>(body: unknown): T[] {
  const rows = (body as { results?: unknown } | null)?.results;
  return Array.isArray(rows) ? (rows as T[]) : [];
}

export async function fetchChannelAccounts(workspaceId: string): Promise<ChannelAccount[]> {
  return results(await apiGetJson(`/api/channels/accounts?${ws(workspaceId)}`));
}

export function createChannelAccount(workspaceId: string, kind: ChannelKind): Promise<ChannelAccount> {
  return apiPostJson(`/api/channels/accounts?${ws(workspaceId)}`, { kind });
}

export function updateChannelAccount(
  accountId: string,
  changes: Partial<Pick<ChannelAccount, "enabled" | "personal" | "pairing_mode">>,
): Promise<ChannelAccount> {
  return apiPatchJson(`/api/channels/accounts/${id(accountId)}`, changes);
}

export async function fetchChannelPeers(workspaceId: string): Promise<ChannelPeer[]> {
  return results(await apiGetJson(`/api/channels/peers?${ws(workspaceId)}`));
}

export function revokeChannelPeer(peerId: string): Promise<ChannelPeer> {
  return apiPostJson(`/api/channels/peers/${id(peerId)}/revoke`, {});
}

export async function fetchPairingRequests(workspaceId: string): Promise<PairingRequest[]> {
  return results(await apiGetJson(`/api/channels/pairing?${ws(workspaceId)}`));
}

export function approvePairing(requestId: string, code: string): Promise<ChannelPeer> {
  return apiPostJson(`/api/channels/pairing/${id(requestId)}/approve`, { code });
}

export function denyPairing(requestId: string): Promise<void> {
  return apiPostJson(`/api/channels/pairing/${id(requestId)}/deny`, {});
}
