"use client";

import { apiDelete, apiGetJson, apiPostJson } from "@/lib/api-client";

/**
 * The credential vault (Phase 15 D2) over `/api/connectors/credentials*`.
 * Owner, web session, personal workspace only (the backend enforces it).
 * A value is sent once (create, rotate) and never comes back: rows carry
 * a 4-character hint at most.
 */

export type CredentialKind = "api_key" | "bearer" | "basic";

export interface Credential {
  id: string;
  workspace: string;
  connector: string;
  name: string;
  kind: CredentialKind;
  hint: string;
  created_at: string;
  rotated_at: string | null;
  last_used_at: string | null;
  deleted_at: string | null;
}

export interface CredentialList {
  connectors: string[];
  kinds: CredentialKind[];
  key_configured: boolean;
  results: Credential[];
}

export const KIND_LABELS: Record<CredentialKind, string> = {
  api_key: "API anahtarı",
  bearer: "Bearer token",
  basic: "Kullanıcı:parola",
};

const ws = (workspaceId: string) => `workspace=${encodeURIComponent(workspaceId)}`;
const id = (value: string) => encodeURIComponent(value);

export function fetchCredentials(workspaceId: string, trashed = false): Promise<CredentialList> {
  return apiGetJson(`/api/connectors/credentials?${ws(workspaceId)}${trashed ? "&trashed=1" : ""}`);
}

export function createCredential(
  workspaceId: string,
  body: { connector: string; name: string; kind: CredentialKind; value: string },
): Promise<Credential> {
  return apiPostJson(`/api/connectors/credentials?${ws(workspaceId)}`, body);
}

export function rotateCredential(credentialId: string, value: string): Promise<Credential> {
  return apiPostJson(`/api/connectors/credentials/${id(credentialId)}/rotate`, { value });
}

export function trashCredential(credentialId: string): Promise<void> {
  return apiDelete(`/api/connectors/credentials/${id(credentialId)}`);
}

export function restoreCredential(credentialId: string): Promise<Credential> {
  return apiPostJson(`/api/connectors/credentials/${id(credentialId)}/restore`);
}
