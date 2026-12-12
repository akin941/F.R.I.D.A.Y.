"use client";

import { apiGetJson, apiPatchJson, apiPostJson } from "@/lib/api-client";
import type { JourneyAction, JourneyKind } from "@/lib/journey";

/**
 * The learning timeline (Phase 18 D7) over `/api/journey*` and the
 * standing-intent API it builds its form on (`/api/intents*`). Titles are
 * owner text or approved text; `subject_label` may be a device's
 * self-chosen name -- both are rendered as plain text only.
 */

export interface JourneyItem {
  kind: JourneyKind;
  id: string;
  title: string;
  happened_at: string;
  event: "approved" | "created" | "fired" | "expired";
  origin: string;
  proposer?: string;
  version?: number;
  current?: boolean;
  /** The skill id for a skill version; the row id otherwise. */
  target_id: string;
  link: string;
  state: string;
  /** From a `personal_data` conversation: title only, the "kişisel" badge. */
  personal: boolean;
  actions: ("edit" | "forget" | "restore")[];
}

export interface JourneyDetail extends JourneyItem {
  /** A memory's content (null for a personal one). */
  content?: string | null;
}

export interface JourneyPage {
  items: JourneyItem[];
  next: string | null;
}

export interface JourneyQuery {
  kind?: JourneyKind | null;
  q?: string;
  before?: string | null;
}

export function fetchJourney({ kind, q, before }: JourneyQuery = {}): Promise<JourneyPage> {
  const query = new URLSearchParams();
  if (kind) query.set("kind", kind);
  if (q && q.trim()) query.set("q", q.trim());
  if (before) query.set("before", before);
  const suffix = query.size > 0 ? `?${query.toString()}` : "";
  return apiGetJson(`/api/journey${suffix}`);
}

const seg = (value: string) => encodeURIComponent(value);

export function fetchJourneyItem(kind: JourneyKind, id: string): Promise<JourneyDetail> {
  return apiGetJson(`/api/journey/${kind}/${seg(id)}`);
}

export function journeyAction(
  kind: JourneyKind,
  id: string,
  action: JourneyAction,
): Promise<JourneyItem | { kind: JourneyKind; id: string; removed: true }> {
  return apiPostJson(`/api/journey/${kind}/${seg(id)}/${action}`);
}

export function editJourneyItem(
  kind: JourneyKind,
  id: string,
  fields: Record<string, string | number>,
): Promise<JourneyItem | { kind: JourneyKind; id: string; removed: true }> {
  return apiPatchJson(`/api/journey/${kind}/${seg(id)}`, fields);
}

// --- standing intents ---------------------------------------------------------

export interface IntentKindOption {
  event_kind: string;
  label: string;
  conditions: { value: string; label: string }[];
  /** Labels are data (a device names itself at pairing): plain text only. */
  subjects: { id: string; label: string }[];
}

export interface StandingIntent {
  id: string;
  label: string;
  event_kind: string;
  kind_label: string;
  subject: string;
  subject_label: string;
  condition: string;
  condition_label: string;
  origin: "form" | "chat";
  status: "active" | "fired" | "expired" | "cancelled";
  created_at: string;
  expires_at: string;
  fired_at: string | null;
  deleted_at: string | null;
  notices_enabled?: boolean | null;
}

export interface IntentList {
  intents: StandingIntent[];
  notices_enabled: boolean | null;
  active: number;
  max_active: number;
}

export interface IntentCreate {
  event_kind: string;
  subject?: string;
  condition?: string;
  label?: string;
  ttl_hours?: number | null;
}

export function fetchIntentKinds(): Promise<{ kinds: IntentKindOption[] }> {
  return apiGetJson("/api/intents/kinds");
}

export function fetchIntents(trashed = false): Promise<IntentList> {
  return apiGetJson(`/api/intents${trashed ? "?trashed=1" : ""}`);
}

export function fetchIntent(id: string): Promise<StandingIntent> {
  return apiGetJson(`/api/intents/${seg(id)}`);
}

export function createIntent(body: IntentCreate): Promise<StandingIntent> {
  return apiPostJson("/api/intents", body);
}

export function updateIntent(
  id: string,
  body: { label?: string; ttl_hours?: number },
): Promise<StandingIntent> {
  return apiPatchJson(`/api/intents/${seg(id)}`, body);
}

export function cancelIntent(id: string): Promise<StandingIntent> {
  return apiPostJson(`/api/intents/${seg(id)}/cancel`);
}

export function restoreIntent(id: string): Promise<StandingIntent> {
  return apiPostJson(`/api/intents/${seg(id)}/restore`);
}
