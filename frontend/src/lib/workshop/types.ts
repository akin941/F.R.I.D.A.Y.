/**
 * Workshop API shapes (Phase 7 brief D7, ADR-026), mirrored from the pack's
 * views (`backend/apps/modules/workshop/views*.py`). Every string that came
 * from a model (titles, labels) is data: it is rendered as React text only.
 */

export type WorkshopProviderClass = "any" | "local";
export type WorkshopMode = "auto" | "new" | "change";
export type WorkshopOrigin = "build" | "change" | "revert";
export type WorkshopCallKind = "classify" | "build" | "change";
export type WorkshopCallStatus =
  | "pending"
  | "running"
  | "succeeded"
  | "invalid_output"
  | "refused"
  | "failed";

export interface WorkshopCaps {
  build_usd: string;
  daily_usd: string;
  calls_per_day: number;
  max_parts: number;
  max_triangles: number;
  max_prompt_chars: number;
  max_versions_per_build: number;
  unsaved_retention_days: number;
  trash_retention_days: number;
  /** Receipt only: the lower of the pack's daily cap and the budget's daily window. */
  effective_daily_usd?: string;
}

export interface WorkshopInFlightCall {
  id: string;
  build: string;
  kind: WorkshopCallKind;
  status: WorkshopCallStatus;
}

export interface WorkshopStatus {
  enabled: boolean;
  workspace: string;
  caps: WorkshopCaps;
  today_spent_usd: string;
  calls_today: number;
  in_flight_call: WorkshopInFlightCall | null;
  /** Phase 7b D9: can a picture build run for each provider class? */
  vision?: { local: boolean; any: boolean };
  /** Phase 7b D8: the picture caps. */
  references?: WorkshopReferenceLimits;
  /** Phase 7b D11: can a studio finish's card be served for each class? */
  finish?: WorkshopFinishOptions;
}

// --- Phase 7b D11: the studio finish ---

/**
 * The stage's snapshot (D12): one 1024 x 1024 frame, labels hidden,
 * composited onto `background` and encoded as PNG -- a request body only.
 */
export type StageSnapshot = (background: string) => Promise<Blob>;

export type WorkshopFinishStyle = "studio" | "miniature";

export interface WorkshopFinishOptions {
  local: boolean;
  any: boolean;
  styles: WorkshopFinishStyle[];
  sizes: string[];
  default_size: string;
  note_max_chars: number;
  /** The solid background the style template names (the snapshot is composited onto it). */
  background: string;
}

export type WorkshopFinishState =
  | "pending"
  | "approved"
  | "running"
  | "done"
  | "failed"
  | "rejected"
  | "expired"
  | "gone"
  /** The job succeeded but its image has since been purged. */
  | "image_gone"
  /** Approved, but no job appeared within the bound: never blocks a new finish. */
  | "stale";

/** One studio finish; its state is read live from the card and media's job. */
export interface WorkshopFinish {
  id: string;
  build: string;
  version: number;
  style: WorkshopFinishStyle;
  size: string;
  provider_class: WorkshopProviderClass;
  created_at: string;
  approval_request: string | null;
  state: WorkshopFinishState;
  outcome: string;
  /** The media image (an `<img>` of `/api/media/images/<id>`), when done. */
  image_id: string | null;
  image_trashed: boolean;
  cost: string | null;
}

export interface WorkshopFinishList {
  build: string;
  finishes: WorkshopFinish[];
  options: WorkshopFinishOptions;
}

export interface WorkshopReceiptFinish {
  finish: string;
  version: number;
  style: WorkshopFinishStyle;
  state: WorkshopFinishState;
  cost: string;
  /** Always "image": media's budget, not the Workshop's. */
  budget: "image";
}

export interface WorkshopVersionSummary {
  id: string;
  number: number;
  origin: WorkshopOrigin;
  parent_number: number | null;
  created_at: string;
  part_count: number;
  triangle_count: number;
  spec_sha256: string;
}

export interface WorkshopVersion extends WorkshopVersionSummary {
  instruction: string;
}

export interface WorkshopBuild {
  id: string;
  title: string;
  on_shelf: boolean;
  provider_class: WorkshopProviderClass;
  unfinished: boolean;
  current_version: WorkshopVersionSummary | null;
  version_count: number;
  call_in_flight: boolean;
  created_at: string;
  updated_at: string;
  deleted_at: string | null;
  purge_at: string | null;
}

export interface WorkshopBuildPage {
  builds: WorkshopBuild[];
  page: number;
  has_next: boolean;
}

export interface WorkshopVersionList {
  build: string;
  current_number: number | null;
  versions: WorkshopVersion[];
}

export interface WorkshopRevertResult {
  build: WorkshopBuild;
  version: WorkshopVersion;
}

// --- the part stream `friday.workshop/v1` (brief D3) ---

export type WorkshopKind = "box" | "cylinder" | "sphere" | "cone" | "torus" | "gear" | "extrusion";
export type WorkshopAnchor = "center" | "top" | "bottom" | "left" | "right" | "front" | "back";
export type WorkshopAxis = "x" | "y" | "z";

export type WorkshopAnimation =
  | { kind: "rotate"; axis: WorkshopAxis; rpm: number }
  | { kind: "oscillate"; axis: WorkshopAxis; amplitude_deg: number; period_s: number };

export type Vec3 = [number, number, number];

export interface WorkshopPart {
  id: string;
  kind: WorkshopKind;
  params: Record<string, unknown>;
  parent: string | null;
  transform: { position: Vec3; rotation: Vec3; scale: Vec3 };
  material: string;
  label: { text: string; anchor: WorkshopAnchor } | null;
  animation: WorkshopAnimation | null;
}

export interface WorkshopSpec {
  schema: "friday.workshop/v1";
  title: string;
  units: "mm";
  parts: WorkshopPart[];
}

export interface WorkshopVersionDetail extends WorkshopVersion {
  spec: WorkshopSpec;
}

// --- the mesh endpoint (brief D7/D11) ---

export interface WorkshopMeshPart {
  id: string;
  /** base64, little-endian Float32, local space (mm). */
  positions: string;
  /** base64, little-endian Uint32. */
  indices: string;
  vertex_count: number;
  triangle_count: number;
  label_anchor: Vec3 | null;
  bbox: [Vec3, Vec3];
}

export interface WorkshopMesh {
  geometry_version: number;
  parts: WorkshopMeshPart[];
  totals: { parts: number; vertices: number; triangles: number };
}

// --- calls and the receipt (brief D5, D7) ---

export interface WorkshopCall {
  id: string;
  build: string;
  kind: WorkshopCallKind;
  status: WorkshopCallStatus;
  error_code: string;
  error_reason: string;
  error_path: string;
  classified_as: "" | "new" | "change";
  base_version: number | null;
  result_version: number | null;
  routed_by: string | null;
  follow_up: string | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  /** Phase 7b D4: the voice draft this call came from, if any. */
  draft?: string | null;
  /** Phase 7b D9: the picture a build started from ("görselden"). */
  reference?: string | null;
  from_image?: boolean;
  image_cloud_allowed?: boolean;
}

// --- Phase 7b D8: pictures ---

export interface WorkshopReferenceLimits {
  max_bytes: number;
  per_day: number;
  today: number;
  storage_max_bytes: number;
  storage_used_bytes: number;
  unattached_hours: number;
  trash_retention_days: number;
}

/** A stored picture (never its bytes: those are `<img>` of the BFF image URL). */
export interface WorkshopReference {
  id: string;
  content_type: "image/png" | "image/jpeg";
  width: number;
  height: number;
  size: number;
  sha256: string;
  source: "upload" | "media";
  provider_class: WorkshopProviderClass;
  build: string | null;
  created_at: string;
  deleted_at: string | null;
  image_url: string;
}

export interface WorkshopReferenceList {
  references: WorkshopReference[];
  limits: WorkshopReferenceLimits;
}

/**
 * Phase 7b D4: a live voice draft. `text` is a transcript (untrusted): it
 * is shown as plain text and becomes the prompt box's value, never sent
 * until the owner presses "Gönder".
 */
export interface WorkshopDraft {
  id: string;
  text: string;
  source: "voice" | "node_voice";
  created_at: string;
  expires_at: string;
  opened_at: string | null;
}

export interface WorkshopDraftList {
  drafts: WorkshopDraft[];
}

export interface WorkshopReceiptLine {
  provider: string;
  attempts: number;
  input_tokens: number;
  output_tokens: number;
  latency_ms: number;
  estimated_cost: string;
  error_types: string[];
}

export interface WorkshopReceiptCall {
  call: string | null;
  kind: WorkshopCallKind | "";
  status: WorkshopCallStatus | "";
  error_code: string;
  prompt_version: string;
  attempts: number;
  input_tokens: number;
  output_tokens: number;
  latency_ms: number;
  estimated_cost: string;
  lines: WorkshopReceiptLine[];
  /** Phase 7b D9: "görselden" / "görsel: bulut izinli". */
  from_image?: boolean;
  image_cloud_allowed?: boolean;
}

export interface WorkshopReceipt {
  build: string;
  calls: WorkshopReceiptCall[];
  total_usd: string;
  today_workspace_usd: string;
  calls_today: number;
  caps: WorkshopCaps;
  /** Phase 7b D11: the studio finishes' card costs (the `image` budget's). */
  finishes?: WorkshopReceiptFinish[];
  finishes_total_usd?: string;
}
