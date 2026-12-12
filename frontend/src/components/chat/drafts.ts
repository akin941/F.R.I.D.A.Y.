import type { ChatMessageView } from "@/components/chat/types";
import { type Handoff, validHandoff } from "@/components/chat/HandoffCard";
import { migrateLegacyStorageKey } from "@/lib/legacy-storage";

export interface TaskDraft {
  sourceMessageId: string;
  title: string;
  dueDate: string | null;
}

export interface ToolRequestDraft {
  sourceMessageId: string;
  toolName: string;
  payload: Record<string, unknown>;
  /** Phase 13b D7: the closed reason a `home.control` card is not direct. */
  directReason?: string;
}

/** Phase 18 D6: a standing-intent draft ("X olunca haber ver"). */
export interface IntentDraft {
  sourceMessageId: string;
  eventKind: string;
  /** Data only: may be a device's self-chosen name. Rendered as plain text. */
  subjectLabel: string;
  condition: string;
  /** The Turkish phrase of `condition` (from the backend), "" for none. */
  conditionLabel: string;
  label: string;
  ttlHours: number;
  /** Whether the heartbeat delivers the notice now (live drafts only). */
  noticesEnabled: boolean | null;
}

/**
 * Persisted draft reconstruction (Phase 4 branch 4, carried forward from
 * MVP 9): a reloaded chat re-renders a task/tool draft from the persisted
 * USER message's `intent`/`intent_payload`. Only web-channel turns and (Phase
 * 11 D4) live voice turns from the Mac (`node_voice`): voice proposes, the
 * screen approves -- the card click here is the only path to a task or an
 * approval. A CLI/Telegram turn's draft was offered (or not) on that channel.
 */
export const DRAFT_CHANNELS: ReadonlySet<string> = new Set(["web", "node_voice"]);

function draftable(message: ChatMessageView): boolean {
  return !message.local && message.role === "user" && DRAFT_CHANNELS.has(message.channel ?? "");
}

export function taskDraftFromMessage(message: ChatMessageView): TaskDraft | null {
  if (!draftable(message)) return null;
  if (message.intent !== "task_draft") return null;
  const title = message.intentPayload?.title;
  if (typeof title !== "string" || !title.trim()) return null;
  const due = message.intentPayload?.due_date;
  return {
    sourceMessageId: message.id,
    title,
    dueDate: typeof due === "string" ? due : null,
  };
}

export function toolDraftFromMessage(message: ChatMessageView): ToolRequestDraft | null {
  if (!draftable(message)) return null;
  if (message.intent !== "tool_request") return null;
  const toolName = message.intentPayload?.tool_name;
  if (typeof toolName !== "string" || !toolName) return null;
  const payload = message.intentPayload?.payload;
  const directReason = message.intentPayload?.direct_reason;
  return {
    sourceMessageId: message.id,
    toolName,
    ...(typeof directReason === "string" ? { directReason } : {}),
    payload:
      payload && typeof payload === "object" && !Array.isArray(payload)
        ? (payload as Record<string, unknown>)
        : {},
  };
}

export function intentDraftFromMessage(message: ChatMessageView): IntentDraft | null {
  if (!draftable(message)) return null;
  if (message.intent !== "standing_intent") return null;
  const payload = message.intentPayload ?? {};
  const eventKind = payload.event_kind;
  const label = payload.label;
  const ttl = payload.ttl_hours;
  if (typeof eventKind !== "string" || typeof label !== "string") return null;
  return {
    sourceMessageId: message.id,
    eventKind,
    subjectLabel: typeof payload.subject_label === "string" ? payload.subject_label : "",
    condition: typeof payload.condition === "string" ? payload.condition : "",
    conditionLabel:
      typeof payload.condition_label === "string" ? payload.condition_label : "",
    label,
    ttlHours: typeof ttl === "number" ? ttl : 168,
    noticesEnabled: null,
  };
}

/**
 * Phase 7b D3: a `handoff` card rebuilt from the persisted voice turn's
 * stored payload (web voice and node voice turns). Validated by the card.
 */
export function handoffFromMessage(message: ChatMessageView): Handoff | null {
  if (!draftable(message)) return null;
  if (message.intent !== "handoff") return null;
  const payload = message.intentPayload ?? {};
  return validHandoff({ page: payload.page, draftId: payload.draft_id, label: payload.label });
}

/**
 * Discarding a draft creates nothing server-side (MVP 6), so "discarded"
 * is a per-browser convenience: remembered in localStorage so a reload does
 * not offer the same draft again. Bounded; a blocked or unavailable storage
 * just means discarded drafts reappear after a reload.
 */
const DISMISSED_KEY = "friday:chat:dismissed-drafts";
const LEGACY_DISMISSED_KEY = "jarvis:chat:dismissed-drafts";
const DISMISSED_LIMIT = 200;

export function loadDismissedDrafts(): Set<string> {
  migrateLegacyStorageKey(DISMISSED_KEY, LEGACY_DISMISSED_KEY);
  try {
    const raw = window.localStorage.getItem(DISMISSED_KEY);
    const parsed: unknown = raw ? JSON.parse(raw) : [];
    return new Set(Array.isArray(parsed) ? parsed.filter((v) => typeof v === "string") : []);
  } catch {
    return new Set();
  }
}

export function dismissDraft(current: ReadonlySet<string>, messageId: string): Set<string> {
  const next = new Set(current);
  next.add(messageId);
  try {
    window.localStorage.setItem(
      DISMISSED_KEY,
      JSON.stringify([...next].slice(-DISMISSED_LIMIT)),
    );
  } catch {
    // Storage unavailable: the dismissal still holds for this session.
  }
  return next;
}
