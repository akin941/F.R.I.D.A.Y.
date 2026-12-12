"use client";

import type { ApiErrorBody } from "@/types/api";
import {
  ApiError,
  apiDelete,
  apiFetch,
  apiGetJson,
  apiPatchJson,
  apiPostJson,
  errorMessage,
} from "@/lib/api-client";

/**
 * Owner-approved flows (Phase 14, ADR-019) over the same-origin BFF routes
 * (`/api/flows*` -> backend `/api/v1/flows*`). Owner, web session only on
 * the backend. A flow version is immutable; it runs unattended only after
 * the owner approved it by the sha256 and allowlist hash they were shown.
 */

export type VersionStatus = "draft" | "approved" | "retired";
export type RunStatus = "queued" | "running" | "waiting" | "succeeded" | "failed" | "cancelled";
export type TriggerKind = "manual" | "schedule" | "webhook" | "event" | "error" | "poll" | "subflow";
export type StepStatus = "succeeded" | "failed" | "skipped";

/** A version's trigger (Phase 20 D3 adds `event`: a registered
 * `core.events` kind, an optional subject id and an optional closed
 * `attr=value` condition; D4 adds `error`: an error flow, started only by
 * another flow's unattended failure). */
export interface FlowTrigger {
  kind: TriggerKind;
  every_minutes?: number;
  at?: string;
  weekdays?: number[];
  event?: string;
  subject?: string;
  condition?: string;
  /** Phase 20 D5 `poll`: a pollable read and its literal arguments. */
  tool?: string;
  args?: Record<string, unknown>;
  /** Phase 21 D2 `subflow`: a callable flow's declared input names and the
   * top-level step whose output it returns ("" = none). */
  inputs?: string[];
  output?: string;
}

/** One watchable event kind for the editor (`GET /api/flows/event-kinds`). */
export interface EventKindOption {
  name: string;
  conditions: string[];
  subjects: { id: string; label: string }[];
  /** The only conditions a flow with an `approval` step may use (empty = any). */
  loop_shape_conditions: string[];
}

/** Turkish names of the watchable event kinds. */
export const EVENT_KIND_LABELS: Record<string, string> = {
  "tasks.completed": "Görev tamamlandı",
  "approvals.decided": "Onay kararı",
  "harness.implementation_finished": "Uygulama işi bitti",
  "nodes.came_online": "Cihaz çevrimiçi oldu",
  "flows.run_finished": "Akış çalışması bitti",
};

export interface FlowSummary {
  id: string;
  workspace: string;
  name: string;
  description: string;
  enabled: boolean;
  created_at: string;
  updated_at: string;
  next_run_at: string | null;
  webhook_configured: boolean;
  webhook_secret_set_at: string | null;
  latest_version: { id: string; number: number; status: VersionStatus } | null;
  approved_version: { id: string; number: number; trigger: FlowTrigger } | null;
  deleted_at?: string | null;
  /** Phase 20 D4: the error flow's id, and why it would not run today
   * (`not_error_flow`, `error_flow_disabled`; "" when it would). */
  error_flow?: string | null;
  error_flow_warning?: string;
  /** Phase 20 D5: a poll trigger's state (never the seen digests); null
   * before the first successful (baseline) poll. */
  poll_state?: PollState | null;
  /** Phase 20 closeout: for a poll flow that never baselined, the closed
   * code of its last failed poll ("" otherwise; always "" in lists). */
  poll_failure?: string;
  /** Phase 21 D6 (detail only; `[]` / "" in lists): the flows whose
   * approved version calls this one, and a closed warning about this
   * flow's own subflow steps (`subflow_drift`, `subflow_unavailable`,
   * `subflow_not_callable`; "" when none). */
  called_by?: FlowRef[];
  subflow_warning?: string;
}

export interface FlowRef {
  id: string;
  name: string;
}

/** A flow a `subflow` step may call (`GET /api/flows/subflow-targets`):
 * live, on, and approved with the `subflow` trigger. */
export interface SubflowTarget {
  id: string;
  name: string;
  version: number;
  inputs: string[];
  output: string;
}

/** One callee in a version review's folded call tree (Phase 21 D4): its
 * approved version's stored allowlist and its own callees. `version` is
 * null (and `name` "") when the callee is not callable. */
export interface SubflowReviewNode {
  flow_id: string;
  name: string;
  version: number | null;
  allowlist: AllowlistEntry[];
  nested: SubflowReviewNode[];
}

export interface PollState {
  baselined_at: string | null;
  last_polled_at: string | null;
  last_outcome: string;
  failures: number;
}

export interface AllowlistEntry {
  effect: string;
  subject: string;
  fingerprint?: string;
}

export interface FlowVersion {
  id: string;
  number: number;
  status: VersionStatus;
  sha256: string;
  definition: Record<string, unknown>;
  effect_allowlist: AllowlistEntry[] | null;
  created_at: string;
  approved_at: string | null;
}

export interface Problem {
  path: string;
  code: string;
}

export interface VersionReview extends FlowVersion {
  review: {
    sha256: string;
    allowlist: AllowlistEntry[];
    allowlist_hash: string;
    problems: Problem[];
    approvable: boolean;
    /** Phase 21 D4: what each called flow may do, nested by depth. */
    subflows?: SubflowReviewNode[];
  };
}

export interface FlowRun {
  id: string;
  flow: string;
  version: number;
  trigger_kind: TriggerKind;
  /** Phase 20 D3: event links that led to this run (0 = none). */
  trigger_depth?: number;
  status: RunStatus;
  error_code: string;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  messages: string[];
  step_count: number;
  /** Phase 21 D6: a subflow child's caller run id (null otherwise). */
  parent_run?: string | null;
}

/** The caller of a subflow child run, in the run's own workspace. */
export interface ParentRunRef {
  id: string;
  flow: string;
  flow_name: string;
  step_id: string;
}

/** A child run started by one of this run's `subflow` steps. */
export interface SubflowRunRef {
  id: string;
  flow: string;
  flow_name: string;
  status: RunStatus;
  step_id: string;
}

export interface FlowStepRun {
  step_id: string;
  path: string;
  kind: string;
  position: number;
  status: StepStatus;
  /** Phase 20 D2: 1 for a first try, 2..3 for a retry. */
  attempt?: number;
  output: unknown;
  output_truncated: boolean;
  error_code: string;
  duration_ms: number | null;
}

export interface FlowRunDetail extends Omit<FlowRun, "parent_run"> {
  input: Record<string, unknown>;
  steps: FlowStepRun[];
  /** Phase 21 D6: the caller run and the child runs (detail only). */
  parent_run?: ParentRunRef | null;
  subflow_runs?: SubflowRunRef[];
}

export interface WebhookSecret {
  secret: string;
  url: string;
}

export const VERSION_STATUS_LABELS: Record<VersionStatus, string> = {
  draft: "Taslak",
  approved: "Onaylı",
  retired: "Emekli",
};

export const RUN_STATUS_LABELS: Record<RunStatus, string> = {
  queued: "Sırada",
  running: "Çalışıyor",
  waiting: "Onay bekliyor",
  succeeded: "Tamamlandı",
  failed: "Başarısız",
  cancelled: "İptal edildi",
};

export const STEP_STATUS_LABELS: Record<StepStatus, string> = {
  succeeded: "Tamam",
  failed: "Hata",
  skipped: "Atlandı",
};

export const TRIGGER_LABELS: Record<TriggerKind, string> = {
  manual: "Elle",
  schedule: "Zamanlama",
  webhook: "Webhook",
  event: "Olay",
  error: "Hata akışı",
  poll: "Yoklama",
  subflow: "Alt akış",
};

export const EFFECT_LABELS: Record<string, string> = {
  read_tool: "Okuma aracı",
  approval_request: "Onay kartı açar",
  gateway: "Yapay zekâ çağrısı",
  flow_notify: "Bildirim",
  subflow: "Alt akış çağırır",
};

/** Turkish text for the backend's stable flow error and problem codes. */
export const CODE_LABELS: Record<string, string> = {
  read_refused: "Okuma aracı reddedildi",
  read_failed: "Okuma başarısız oldu",
  read_unavailable: "Okuma kaynağına şu anda ulaşılamadı",
  retry_not_allowed: "Yeniden deneme yalnızca okuma ve yapay zekâ adımlarında olabilir",
  template_error: "Şablon hatası",
  limit_exceeded: "Sınır aşıldı",
  timeout: "Süre doldu",
  unattended_denied: "Gözetimsiz çalışmada izin verilmeyen bir işlem engellendi",
  internal: "İç hata",
  llm_unavailable: "Yapay zekâ modeline ulaşılamadı",
  budget_exceeded: "Bütçe aşıldı",
  card_limit: "Bekleyen onay kartı sınırı doldu",
  card_refused: "Onay kartı açılamadı",
  allowlist_drift: "Kullandığı bir araç onaydan sonra değişti",
  not_approved: "Onaylı sürüm yok",
  flow_disabled: "Akış kapalı",
  card_rejected: "Onay kartı reddedildi",
  card_expired: "Onay kartının süresi doldu",
  unpinned_scope: "Kapsam alanı sabit değil: bir girdi okunacak yeri değiştirebilir",
  unpinned_destination: "Hedef alanı sabit değil: bir girdi işlemin hedefini değiştirebilir",
  unknown_tool: "Bilinmeyen araç",
  not_unattended: "Bu araç gözetimsiz akışlara açık değil",
  unknown_trigger: "Bilinmeyen tetikleyici",
  unknown_keys: "Bilinmeyen alan",
  out_of_range: "İzin verilen aralığın dışında",
  bad_time: "Saat SS:DD biçiminde olmalı",
  bad_weekdays: "Günler 0 (Pazartesi) ile 6 arasında olmalı",
  conflict: "Sürüm sen incelediğinden beri değişti; yeniden incele",
  credential_key_missing: "Sunucuda FRIDAY_CREDENTIAL_KEY tanımlı değil",
  throttled: "Günlük sınıra ulaşıldı; yarın yeniden dene",
  draft_unusable: "Friday kullanılabilir bir taslak üretemedi; tarifi biraz daha açık yazmayı dene",
  draft_unavailable: "Taslak için uygun bir yerel model ya da bütçe yok",
  not_an_object: "Bir nesne olmalı",
  required: "Zorunlu",
  bad_id: "Geçersiz kimlik",
  duplicate_id: "Bu kimlik zaten kullanılıyor",
  unknown_kind: "Bilinmeyen adım türü",
  unknown_operator: "Bilinmeyen karşılaştırma",
  too_long: "Çok uzun",
  too_deep: "Çok fazla iç içe döngü",
  templates_not_allowed: "Burada şablon kullanılamaz",
  approval_in_loop: "Onay adımı döngü içinde olamaz",
  bad_field_name: "Geçersiz alan adı",
  error_flow_invalid: "Hata akışı bu çalışma alanındaki başka, silinmemiş bir akış olmalı",
  not_error_flow:
    "Seçilen akışın onaylı sürümünün tetikleyicisi hata akışı değil; onaylayana kadar hatalar onu çalıştırmaz",
  error_flow_disabled: "Seçilen hata akışı kapalı ya da çöp kutusunda",
  unknown_event: "Bilinmeyen olay türü",
  bad_condition: "Bu olay için geçersiz koşul",
  subject_invalid: "İzlenen öğe bulunamadı",
  self_trigger: "Bir akış kendi çalışmalarını izleyemez",
  loop_shape: "Onay adımı olan bir akış yalnızca onaylanan ya da reddedilen kararları izleyebilir",
  not_pollable: "Bu okuma aracı yoklanamaz",
  invalid_arguments: "Araç bu argümanları kabul etmiyor",
  trigger_changed: "Tetikleyici değişti",
  baseline: "Başlangıç alındı (çalışma yok)",
  no_new: "Yeni öğe yok",
  started: "Yeni öğelerle çalışma başladı",
  poll_busy: "Önceki yoklama sürüyordu",
  poll_truncated: "Sonuç çok uzundu; sınırı düşür",
  poll_shape: "Sonucun biçimi beklenen gibi değil",
  poll_rate_limited: "Sağlayıcı istek sınırına ulaştı; yoklama bir saat sonra yeniden denenecek",
  subflow_failed: "Alt akış başarısız oldu",
  subflow_cancelled: "Alt akış iptal edildi ya da onay kartı reddedildi",
  subflow_unavailable: "Çağrılan alt akış kapalı ya da çöp kutusunda",
  subflow_throttled: "Alt akış günlük çalışma sınırına takıldı",
  subflow_cycle: "Alt akışlar birbirini döngüsel olarak çağıramaz",
  subflow_too_deep: "Alt akış zinciri çok derin (en fazla 3 seviye)",
  subflow_drift:
    "Çağrılan bir alt akış onaydan sonra değişti; gözetimsiz çalışmaz, alttan başlayarak yeniden onayla",
  subflow_invalid: "Alt akış bu çalışma alanındaki başka bir akış olmalı",
  subflow_in_loop: "Alt akış adımı döngü içinde olamaz",
  subflow_not_callable: "Çağrılan akışın alt akış tetikleyicili onaylı bir sürümü yok",
  subflow_input_mismatch: "Girdi adları alt akışın beklediği girdilerle aynı olmalı",
  subflow_output_invalid: "Çıktı, onay adımı olmayan bir üst düzey adım olmalı",
  subflow_missing: "Alt akış çalışması bulunamadı",
  too_many_subflows: "Bir akışta çok fazla alt akış adımı var (en fazla 5)",
  bad_inputs: "Girdi adları geçersiz ya da tekrarlı (en fazla 10)",
};

export function codeLabel(code: string): string {
  return CODE_LABELS[code] ?? code;
}

/** A flow-specific code in Turkish when the server sent one, otherwise the
 * shared catalog message (or `fallback`). */
export function flowErrorMessage(err: unknown, fallback: string): string {
  if (err instanceof ApiError) {
    const code = (err.body as { code?: unknown }).code;
    if (typeof code === "string" && code in CODE_LABELS) return `${CODE_LABELS[code]}.`;
  }
  return errorMessage(err, fallback);
}

const WEEKDAYS = ["Pzt", "Sal", "Çar", "Per", "Cum", "Cmt", "Paz"];

/** A trigger in Turkish ("Her 15 dakikada", "Pzt, Çar 09:00", "Webhook"). */
export function describeTrigger(trigger: FlowTrigger | null | undefined): string {
  if (!trigger || trigger.kind === "manual") return "Elle";
  if (trigger.kind === "webhook") return "Webhook";
  if (trigger.kind === "error") return "Hata akışı (başka bir akış başarısız olunca)";
  if (trigger.kind === "subflow") {
    const inputs = trigger.inputs ?? [];
    return inputs.length > 0
      ? `Alt akış (başka bir akış çağırınca; girdiler: ${inputs.join(", ")})`
      : "Alt akış (başka bir akış çağırınca)";
  }
  if (trigger.kind === "poll") {
    return `Yoklama: ${trigger.tool ?? "?"}, her ${trigger.every_minutes ?? "?"} dakikada`;
  }
  if (trigger.kind === "event") {
    const name = EVENT_KIND_LABELS[trigger.event ?? ""] ?? trigger.event ?? "?";
    return trigger.condition ? `Olay: ${name} (${trigger.condition})` : `Olay: ${name}`;
  }
  if (typeof trigger.every_minutes === "number") return `Her ${trigger.every_minutes} dakikada`;
  const days = trigger.weekdays ?? [0, 1, 2, 3, 4, 5, 6];
  const dayText = days.length === 7 ? "Her gün" : days.map((d) => WEEKDAYS[d] ?? String(d)).join(", ");
  return `${dayText} ${trigger.at ?? ""}`.trim();
}

/** The problems a 400 carried (`{"problems": [{path, code}]}`), if any. */
export function problemsOf(err: unknown): Problem[] {
  if (!(err instanceof ApiError)) return [];
  const raw = (err.body as { problems?: unknown }).problems;
  if (!Array.isArray(raw)) return [];
  return raw.filter(
    (p): p is Problem =>
      typeof p === "object" && p !== null && typeof (p as Problem).path === "string" &&
      typeof (p as Problem).code === "string",
  );
}

export const NEW_FLOW_TEMPLATE = `{
  "schema": 1,
  "trigger": { "kind": "manual" },
  "steps": [
    { "id": "hello", "kind": "notify", "text": "Merhaba {{ input.name | default:\\"dünya\\" }}" }
  ]
}
`;

const ws = (workspaceId: string) => `workspace=${encodeURIComponent(workspaceId)}`;
const id = (value: string) => encodeURIComponent(value);

export function fetchFlows(workspaceId: string): Promise<{ flows: FlowSummary[] }> {
  return apiGetJson(`/api/flows?${ws(workspaceId)}`);
}

export function createFlow(
  workspaceId: string,
  body: { name: string; description?: string; definition: unknown },
): Promise<FlowSummary> {
  return apiPostJson(`/api/flows?${ws(workspaceId)}`, body);
}

export interface FlowDraft {
  name: string;
  definition: Record<string, unknown>;
  problems: Problem[];
}

/** One assistant draft from the owner's words (branch 5). Never saved. */
export function draftFlow(workspaceId: string, request: string): Promise<FlowDraft> {
  return apiPostJson(`/api/flows/draft?${ws(workspaceId)}`, { request });
}

export const DRAFT_REQUEST_MAX_CHARS = 2000;

export function fetchFlow(flowId: string): Promise<FlowSummary> {
  return apiGetJson(`/api/flows/${id(flowId)}`);
}

/** ADR-009: to the trash (reversible); purged after the retention window. */
export function trashFlow(flowId: string): Promise<void> {
  return apiDelete(`/api/flows/${id(flowId)}`);
}

export function fetchTrashedFlows(workspaceId: string): Promise<{ flows: FlowSummary[] }> {
  return apiGetJson(`/api/flows/trash?${ws(workspaceId)}`);
}

export function fetchEventKinds(workspaceId: string): Promise<{ kinds: EventKindOption[] }> {
  return apiGetJson(`/api/flows/event-kinds?${ws(workspaceId)}`);
}

/** Phase 21 D6: the flows a `subflow` step may call (the editor's picker). */
export function fetchSubflowTargets(workspaceId: string): Promise<{ targets: SubflowTarget[] }> {
  return apiGetJson(`/api/flows/subflow-targets?${ws(workspaceId)}`);
}

export function restoreFlow(flowId: string): Promise<FlowSummary> {
  return apiPostJson(`/api/flows/${id(flowId)}/restore`);
}

export function updateFlow(
  flowId: string,
  fields: Partial<Pick<FlowSummary, "name" | "description" | "enabled" | "error_flow">>,
): Promise<FlowSummary> {
  return apiPatchJson(`/api/flows/${id(flowId)}`, fields);
}

export function fetchVersions(flowId: string): Promise<{ versions: FlowVersion[] }> {
  return apiGetJson(`/api/flows/${id(flowId)}/versions`);
}

export function createVersion(flowId: string, definition: unknown): Promise<FlowVersion> {
  return apiPostJson(`/api/flows/${id(flowId)}/versions`, { definition });
}

export function reviewVersion(flowId: string, versionId: string): Promise<VersionReview> {
  return apiGetJson(`/api/flows/${id(flowId)}/versions/${id(versionId)}/review`);
}

export function approveVersion(
  flowId: string,
  versionId: string,
  sha256: string,
  allowlistHash: string,
): Promise<FlowVersion> {
  return apiPostJson(`/api/flows/${id(flowId)}/versions/${id(versionId)}/approve`, {
    sha256,
    allowlist_hash: allowlistHash,
  });
}

export function retireVersion(flowId: string, versionId: string): Promise<FlowVersion> {
  return apiPostJson(`/api/flows/${id(flowId)}/versions/${id(versionId)}/retire`);
}

export function fetchRuns(flowId: string): Promise<{ runs: FlowRun[] }> {
  return apiGetJson(`/api/flows/${id(flowId)}/runs`);
}

/** Starts a manual run. The BFF forwards the backend's 202 without a body,
 * so the caller reloads the run list. */
export async function requestRun(flowId: string, input?: Record<string, unknown>): Promise<void> {
  const response = await apiFetch(`/api/flows/${id(flowId)}/runs`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(input === undefined ? {} : { input }),
  });
  if (!response.ok) {
    const body = (await response.json().catch(() => ({}))) as ApiErrorBody;
    throw new ApiError(response.status, body);
  }
}

export function fetchRun(runId: string): Promise<FlowRunDetail> {
  return apiGetJson(`/api/flows/runs/${id(runId)}`);
}

export function cancelRun(runId: string): Promise<FlowRun> {
  return apiPostJson(`/api/flows/runs/${id(runId)}/cancel`);
}

export function rotateWebhookSecret(flowId: string): Promise<WebhookSecret> {
  return apiPostJson(`/api/flows/${id(flowId)}/webhook-secret`);
}

/** Forget a poll trigger's seen items; the next poll (due now) baselines. */
export function resetPoll(flowId: string): Promise<FlowSummary> {
  return apiPostJson(`/api/flows/${id(flowId)}/poll/reset`);
}

export function clearWebhookSecret(flowId: string): Promise<void> {
  return apiDelete(`/api/flows/${id(flowId)}/webhook-secret`);
}
