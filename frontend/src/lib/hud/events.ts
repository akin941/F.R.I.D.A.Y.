/**
 * The HUD event stream client (Phase 6 brief A8): `GET /api/hud/events`
 * (BFF) -> backend `GET /api/v1/hud/events`. Server-Sent Events read over
 * `fetch` (not `EventSource`) so a 401 goes through the api-client's single
 * refresh-and-retry path like every other request.
 *
 * The backend closes each stream on purpose after a bounded window (an
 * `end` frame); the client then reconnects after the `retry:` hint without
 * flagging anything. Any other close, a non-2xx answer or a network error is
 * a LOST stream: the HUD shows *disconnected* and the client retries with a
 * capped backoff. The stream only reads: nothing here writes or decides.
 */

import { apiFetch } from "@/lib/api-client";

export interface HudApprovalItem {
  id: string;
  tool_name: string;
  origin: string;
  requested_channel: string;
  created_at: string;
}

export interface HudApprovals {
  pending_count: number;
  items: HudApprovalItem[];
  tools_running: number;
}

export interface HudTaskItem {
  id: string;
  title: string;
  due_date: string;
  priority: string;
  overdue: boolean;
}

export interface HudTasks {
  date: string;
  open_count: number;
  items: HudTaskItem[];
}

export interface HudCost {
  since: string | null;
  calls: number;
  failed_calls: number;
  input_tokens: number;
  output_tokens: number;
  estimated_cost: string;
  local_only: boolean;
}

export type HudProviderStatus = "ok" | "down" | "unknown" | "disabled";

export interface HudProvider {
  name: string;
  capability: string;
  status: HudProviderStatus;
  personal_data_allowed: boolean;
  local: boolean;
  last_call: { at: string | null; error_type: string | null } | null;
}

export interface HudBudgetWindow {
  window: string;
  limit_usd: string;
  spent_usd: string;
  exhausted: boolean;
}

export interface HudBudget {
  name: string;
  windows: HudBudgetWindow[];
  exhausted: boolean;
}

export interface HudPreflight {
  status: "pass" | "fail" | "warn" | null;
  pass: number | null;
  fail: number | null;
  warn: number | null;
  at: string | null;
  failed_checks: string[] | null;
}

// Phase 9 D11: the actor's own node link (codes and counts, no paths).
export type HudNodeStatus =
  | "connected"
  | "disconnected"
  | "kill_switch"
  | "revoked"
  | "credential_expiring"
  | "never_paired";

// Phase 11 D15: the Mac's mic state from the node's `voice.state` event.
// `unknown` when the node is offline or its last report is older than two
// heartbeats; `off` while the node is cut off (kill switch, revoked).
export type HudNodeVoiceState =
  | "off"
  | "armed_ptt"
  | "armed_wake"
  | "listening"
  | "thinking"
  | "speaking"
  | "muted"
  | "storm_muted"
  | "error"
  | "unknown";

export type HudNodeVoiceMode = "" | "off" | "push_to_talk" | "always_on";

export interface HudNodeVoice {
  state: HudNodeVoiceState;
  mode: HudNodeVoiceMode;
  session_open: boolean;
  wake_accepts_today: number;
  wake_discards_today: number;
  storm_mutes_today: number;
  at: string | null;
}

export interface HudNodeLine {
  status: HudNodeStatus;
  last_heartbeat_at: string | null;
  catalogue_sha256: string;
  invocable_count: number;
  advertised_count: number;
  spool_depth: number;
  node_version: string;
  /** Optional: absent from a backend predating Phase 11 branch 7. */
  voice?: HudNodeVoice | null;
}

// Phase 13b D11 (ADR-018): the direct media class's state and counts (no
// entity, service or call content). The HUD shows it; it never toggles it.
export type HudHomeDirectState = "on" | "off_owner" | "off_env" | "not_configured";

export interface HudHomeDirect {
  state: HudHomeDirectState;
  flagged: number;
  calls_last_hour: number;
}

export interface HudHealth {
  providers: HudProvider[];
  providers_down: number;
  budgets: HudBudget[];
  budgets_exhausted: number;
  preflight: HudPreflight | null;
  /** Optional: absent from a backend predating Phase 9 branch 7. */
  node?: HudNodeLine | null;
  /** Optional: absent from a backend predating Phase 13b branch 1d. */
  home_direct?: HudHomeDirect | null;
}

// Phase 10 D12: the actor's last five node action executions (no output).
export interface HudTerminalItem {
  id: string;
  capability: string;
  label: string;
  class: string;
  repo_name: string;
  status: string;
  running: boolean;
  terminal: boolean;
  exit_code: number | null;
  duration_ms: number;
  created_at: string | null;
  finished_at: string | null;
}

export interface HudTerminal {
  items: HudTerminalItem[];
  running_count: number;
}

export const EMPTY_TERMINAL: HudTerminal = { items: [], running_count: 0 };

// Phase 12 D5/D20: unread proactive notices -- count and five titles, no body.
export interface HudNotices {
  unread: number;
  latest: { title: string; link: string }[];
}

export const EMPTY_NOTICES: HudNotices = { unread: 0, latest: [] };

// Phase 12 D7: the newest morning digest's card (null: none yet).
export interface HudDigest {
  id: string;
  created_at: string | null;
  spoken_text: string;
  opened: boolean;
  spoken: boolean;
  speak_on_open: boolean;
}

// Phase 13 D4: one row per non-revoked node of the owner (codes, labels,
// times and counts; never a path or a capability name).
export type HudNodePlatform = "macos" | "linux" | "windows";
export type HudNodeRole = "workstation" | "laptop" | "media" | "server" | "other";

export interface HudNodePresence {
  id: string;
  name: string;
  room: { id: string; name: string } | null;
  role: HudNodeRole | string;
  platform: HudNodePlatform | string;
  status: Exclude<HudNodeStatus, "never_paired">;
  online: boolean;
  last_heartbeat_at: string | null;
  last_active_at: string | null;
  invocable_read_count: number;
  invocable_action_count: number;
  voice: HudNodeVoice;
}

export interface HudNodes {
  items: HudNodePresence[];
  /** How many non-revoked nodes the owner has (the list is capped at 16). */
  total: number;
  online: number;
}

export const EMPTY_NODES: HudNodes = { items: [], total: 0, online: 0 };

// Phase 14: the workspace's flows -- counts, the next start and the latest
// run's status and closed code; never a flow name or output.
export interface HudFlows {
  enabled: number;
  next_run_at: string | null;
  running: number;
  waiting: number;
  failed_recent: number;
  last_run: { status: string; error_code: string; finished_at: string } | null;
}

export const EMPTY_FLOWS: HudFlows = {
  enabled: 0,
  next_run_at: null,
  running: 0,
  waiting: 0,
  failed_recent: 0,
  last_run: null,
};

export interface HudData {
  approvals: HudApprovals;
  tasks: HudTasks;
  cost: HudCost;
  health: HudHealth;
  /** Optional: absent from a backend predating Phase 10. */
  terminal?: HudTerminal;
  /** Optional: absent from a backend predating Phase 12 branch 2. */
  notices?: HudNotices;
  digest?: HudDigest | null;
  /** Optional: absent from a backend predating Phase 13 branch 3. */
  nodes?: HudNodes;
  /** Optional: absent from a backend predating Phase 14. */
  flows?: HudFlows;
}

export const HUD_SECTIONS = ["approvals", "tasks", "cost", "health"] as const;

export type HudFrame =
  | ({ type: "snapshot"; workspace: string; interval_seconds: number } & HudData)
  | ({ type: "delta" } & Partial<HudData>)
  | { type: "end"; reason: string }
  | { type: "retry"; ms: number };

function isObject(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

/** One raw SSE frame -> a typed frame, or null (comment, unknown type). */
export function parseHudFrame(raw: string): HudFrame | null {
  const lines = raw.split(/\r\n|\n/);
  const retry = lines.find((line) => line.startsWith("retry:"));
  if (retry) {
    const ms = Number(retry.slice(6).trim());
    return Number.isFinite(ms) && ms > 0 ? { type: "retry", ms } : null;
  }
  const data = lines
    .filter((line) => line.startsWith("data:"))
    .map((line) => line.slice(5).replace(/^ /, ""));
  if (data.length === 0) return null;
  let payload: unknown;
  try {
    payload = JSON.parse(data.join("\n"));
  } catch {
    return null;
  }
  if (!isObject(payload) || typeof payload.type !== "string") return null;
  if (payload.type === "snapshot") {
    if (!HUD_SECTIONS.every((name) => isObject(payload[name]))) return null;
    return payload as HudFrame;
  }
  if (payload.type === "delta") {
    const delta: Record<string, unknown> = { type: "delta" };
    for (const name of HUD_SECTIONS) {
      if (isObject(payload[name])) delta[name] = payload[name];
    }
    if (isObject(payload.terminal)) delta.terminal = payload.terminal;
    if (isObject(payload.notices)) delta.notices = payload.notices;
    if (isObject(payload.nodes)) delta.nodes = payload.nodes;
    if (isObject(payload.flows)) delta.flows = payload.flows;
    // The digest section may turn null (no digest): `in`, not isObject.
    if ("digest" in payload && (payload.digest === null || isObject(payload.digest))) {
      delta.digest = payload.digest;
    }
    return delta as HudFrame;
  }
  if (payload.type === "end") {
    return { type: "end", reason: typeof payload.reason === "string" ? payload.reason : "" };
  }
  return null;
}

/** Applies a snapshot (replace) or a delta (replace changed sections). */
export function applyHudFrame(data: HudData | null, frame: HudFrame): HudData | null {
  if (frame.type === "snapshot") {
    return {
      approvals: frame.approvals,
      tasks: frame.tasks,
      cost: frame.cost,
      health: frame.health,
      terminal: isObject(frame.terminal) ? frame.terminal : EMPTY_TERMINAL,
      notices: isObject(frame.notices) ? frame.notices : EMPTY_NOTICES,
      digest: isObject(frame.digest) ? frame.digest : null,
      nodes: isObject(frame.nodes) ? frame.nodes : EMPTY_NODES,
      flows: isObject(frame.flows) ? frame.flows : EMPTY_FLOWS,
    };
  }
  if (frame.type === "delta") {
    if (!data) return data;
    return {
      approvals: frame.approvals ?? data.approvals,
      tasks: frame.tasks ?? data.tasks,
      cost: frame.cost ?? data.cost,
      health: frame.health ?? data.health,
      terminal: frame.terminal ?? data.terminal,
      notices: frame.notices ?? data.notices,
      digest: frame.digest !== undefined ? frame.digest : data.digest,
      nodes: frame.nodes ?? data.nodes,
      flows: frame.flows ?? data.flows,
    };
  }
  return data;
}

export type HudStreamStatus = "connecting" | "open" | "lost";

export interface HudStreamCallbacks {
  onData: (data: HudData) => void;
  onStatus: (status: HudStreamStatus) => void;
}

export interface HudStreamDeps {
  fetch: (url: string, init: RequestInit) => Promise<Response>;
  setTimeout: (cb: () => void, ms: number) => unknown;
  clearTimeout: (handle: unknown) => void;
}

const DEFAULT_RETRY_MS = 3000;
const MAX_BACKOFF_MS = 60_000;

export function hudEventsUrl(workspace: string, date?: string): string {
  const query = new URLSearchParams({ workspace });
  if (date) query.set("date", date);
  return `/api/hud/events?${query.toString()}`;
}

export class HudStream {
  private readonly url: string;
  private readonly callbacks: HudStreamCallbacks;
  private readonly deps: HudStreamDeps;
  private controller: AbortController | null = null;
  private timer: unknown = null;
  private stopped = true;
  private retryMs = DEFAULT_RETRY_MS;
  private failures = 0;
  private data: HudData | null = null;
  private status: HudStreamStatus | null = null;

  constructor(url: string, callbacks: HudStreamCallbacks, deps?: Partial<HudStreamDeps>) {
    this.url = url;
    this.callbacks = callbacks;
    this.deps = {
      fetch: (input, init) => apiFetch(input, init),
      setTimeout: (cb, ms) => globalThis.setTimeout(cb, ms),
      clearTimeout: (handle) => globalThis.clearTimeout(handle as ReturnType<typeof setTimeout>),
      ...deps,
    };
  }

  start(): void {
    if (!this.stopped) return;
    this.stopped = false;
    this.setStatus("connecting");
    void this.connect();
  }

  stop(): void {
    this.stopped = true;
    this.controller?.abort();
    this.controller = null;
    if (this.timer !== null) this.deps.clearTimeout(this.timer);
    this.timer = null;
  }

  private setStatus(status: HudStreamStatus) {
    if (this.status === status) return;
    this.status = status;
    this.callbacks.onStatus(status);
  }

  private schedule(ms: number) {
    if (this.stopped) return;
    this.timer = this.deps.setTimeout(() => {
      this.timer = null;
      void this.connect();
    }, ms);
  }

  private lost() {
    if (this.stopped) return;
    this.failures += 1;
    this.setStatus("lost");
    this.schedule(Math.min(MAX_BACKOFF_MS, this.retryMs * 2 ** (this.failures - 1)));
  }

  private async connect(): Promise<void> {
    if (this.stopped) return;
    const controller = new AbortController();
    this.controller = controller;
    let ended = false;
    try {
      const response = await this.deps.fetch(this.url, {
        headers: { Accept: "text/event-stream" },
        signal: controller.signal,
        cache: "no-store",
      });
      if (!response.ok || !response.body) {
        this.lost();
        return;
      }
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        let boundary = buffer.search(/\r\n\r\n|\n\n/);
        while (boundary >= 0) {
          const raw = buffer.slice(0, boundary);
          buffer = buffer.slice(boundary).replace(/^(\r\n\r\n|\n\n)/, "");
          const frame = parseHudFrame(raw);
          if (frame?.type === "retry") this.retryMs = frame.ms;
          else if (frame?.type === "end") ended = true;
          else if (frame) {
            const next = applyHudFrame(this.data, frame);
            if (next && next !== this.data) {
              this.data = next;
              if (frame.type === "snapshot") {
                this.failures = 0;
                this.setStatus("open");
              }
              this.callbacks.onData(next);
            }
          }
          boundary = buffer.search(/\r\n\r\n|\n\n/);
        }
      }
    } catch {
      if (this.stopped || controller.signal.aborted) return;
      this.lost();
      return;
    }
    if (this.stopped) return;
    if (ended) this.schedule(this.retryMs);
    else this.lost();
  }
}
