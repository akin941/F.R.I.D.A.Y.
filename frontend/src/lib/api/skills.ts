"use client";

import { apiGetJson, apiPostForm, apiPostJson } from "@/lib/api-client";

/**
 * SKILL.md instruction skills (Phase 12 D13/D14/D20) over the same-origin
 * BFF routes (`/api/skills*` -> backend `/api/v1/skills*`). Owner, web
 * session only on the backend. A skill is text: approving one changes what
 * Friday is told for a kind of request, never which tools exist or what
 * needs approval. Every version is approved by the hash the owner was
 * shown; there is no bulk approve and no delete (archive instead).
 */

export type SkillStatus = "proposed" | "active" | "stale" | "rejected" | "archived";
export type VersionDecision = "pending" | "approved" | "rejected" | "superseded";
export type ProposedBy = "owner" | "curator" | "playbook" | "experience" | "learn";

export interface SkillVersionSummary {
  id: string;
  version: number;
  sha256: string;
  decision: VersionDecision;
  proposed_by: ProposedBy;
  description: string;
  created_at: string;
  decided_at: string | null;
}

/**
 * Phase 18 D2: the static scanner's verdict on a version. `dangerous` text is
 * never stored (the server refuses it with `skill.scan_dangerous` and the
 * findings); a `warn` version is approved only with its scan id
 * acknowledged ("Uyarıları okudum").
 */
export type ScanVerdict = "clean" | "warn" | "dangerous";

export interface ScanFinding {
  rule: string;
  severity: "warn" | "dangerous";
  file: string;
  line: number;
  /** <= 80 chars, invisible characters as U+XXXX; rendered as text only. */
  excerpt: string;
}

export interface SkillScan {
  id?: string;
  verdict: ScanVerdict;
  scanner_version: number;
  current?: boolean;
  findings: ScanFinding[];
  created_at?: string;
}

export interface SkillVersion extends SkillVersionSummary {
  skill_id: string;
  front_matter: Record<string, unknown>;
  body: string;
  references: Record<string, string>;
  text: string;
  provenance: Record<string, unknown>;
  scan: SkillScan | null;
  /**
   * Phase 18 D4: reference files that are third-party text (a learned
   * skill's page or file). Decided by the server from the skill's origin;
   * Friday uses them only as untrusted data, never as instructions.
   */
  untrusted_references?: string[];
}

export const VERDICT_LABELS: Record<ScanVerdict, string> = {
  clean: "Tarama temiz",
  warn: "Tarama uyarıları var",
  dangerous: "Tarama: tehlikeli",
};

/** Each scanner rule in Friday's words (closed rule ids, `skills/scanner.py`). */
export const SCAN_RULE_LABELS: Record<string, string> = {
  exfiltration: "Veriyi dışarı gönderme",
  credential_access: "Parola, anahtar ya da çerez okuma",
  destructive: "Yıkıcı komut",
  pipe_to_shell: "İndirileni doğrudan çalıştırma",
  invisible_unicode: "Görünmeyen karakter",
  injection_marker: "Talimatları ele geçirme ifadesi",
  encoded_blob: "Kodlanmış uzun veri",
  oversized: "Çok uzun dosya",
  shell_code_block: "Kabuk kodu bloğu",
  package_install: "Paket kurulumu",
  sudo: "Yönetici yetkisi (sudo)",
  url: "Bağlantı",
  hidden_markdown: "Gizli içerik (HTML yorumu)",
  credential_word: "Parola/anahtar sözcüğü",
  mixed_script: "Karışık alfabe (benzer harf)",
  foreign_key_dropped: "Başka biçimden gelen alan atıldı",
  invisible_stripped: "Görünmeyen karakter temizlendi",
  third_party_injection_text: "Alıntılanan sayfada talimat ifadesi",
  hidden_character: "Gizli karakter (kaydederken silinir)",
};

export function scanRuleLabel(rule: string): string {
  return SCAN_RULE_LABELS[rule] ?? rule;
}

export interface SkillSummary {
  id: string;
  workspace: string;
  name: string;
  status: SkillStatus;
  origin: "owner" | "upload" | "curator" | "playbook" | "experience" | "learn";
  use_count: number;
  last_used_at: string | null;
  current_version: SkillVersionSummary | null;
  pending_versions: number;
  created_at: string;
}

export interface SkillDetail extends SkillSummary {
  versions: SkillVersion[];
}

export interface SkillList {
  workspace: string;
  limits: { max_active: number; body_max_chars: number; bundle_max_bytes: number };
  skills: SkillSummary[];
}

export const STATUS_LABELS: Record<SkillStatus, string> = {
  proposed: "Önerildi",
  active: "Etkin",
  stale: "Kullanılmıyor",
  rejected: "Reddedildi",
  archived: "Arşivde",
};

export const DECISION_LABELS: Record<VersionDecision, string> = {
  pending: "Karar bekliyor",
  approved: "Onaylandı",
  rejected: "Reddedildi",
  superseded: "Yerine yenisi geldi",
};

export const PROPOSER_LABELS: Record<ProposedBy, string> = {
  owner: "Sen",
  curator: "Küratör önerisi",
  playbook: "Harness oyun kitabı önerisi",
  experience: "Deneyimden öneri",
  learn: "Öğrenilen kaynaktan öneri",
};

const ws = (workspaceId: string) => `workspace=${encodeURIComponent(workspaceId)}`;
const id = (value: string) => encodeURIComponent(value);

export function fetchSkills(workspaceId: string): Promise<SkillList> {
  return apiGetJson(`/api/skills?${ws(workspaceId)}`);
}

export function fetchSkill(skillId: string): Promise<SkillDetail> {
  return apiGetJson(`/api/skills/${id(skillId)}`);
}

export function createSkillFromText(workspaceId: string, text: string): Promise<SkillVersion> {
  return apiPostJson(`/api/skills?${ws(workspaceId)}`, { text });
}

export function uploadSkill(workspaceId: string, file: File): Promise<SkillVersion> {
  const form = new FormData();
  form.set("file", file, file.name);
  return apiPostForm(`/api/skills/upload?${ws(workspaceId)}`, form);
}

export function proposeVersion(skillId: string, text: string): Promise<SkillVersion> {
  return apiPostJson(`/api/skills/${id(skillId)}/versions`, { text });
}

export function approveVersion(
  versionId: string,
  sha256: string,
  acknowledgedScan?: string | null,
): Promise<SkillVersion> {
  const body: Record<string, string> = { sha256 };
  if (acknowledgedScan) body.acknowledged_scan = acknowledgedScan;
  return apiPostJson(`/api/skills/versions/${id(versionId)}/approve`, body);
}

/** The scan carried by a refused text's error body (`skill.scan_dangerous`). */
export function scanFromError(err: unknown): SkillScan | null {
  if (!err || typeof err !== "object" || !("body" in err)) return null;
  const body = (err as { body: unknown }).body;
  if (!body || typeof body !== "object") return null;
  const scan = (body as Record<string, unknown>).scan;
  if (!scan || typeof scan !== "object") return null;
  const candidate = scan as Partial<SkillScan>;
  if (typeof candidate.verdict !== "string" || !Array.isArray(candidate.findings)) return null;
  return candidate as SkillScan;
}

export function editAndApprove(versionId: string, sha256: string, text: string): Promise<SkillVersion> {
  return apiPostJson(`/api/skills/versions/${id(versionId)}/edit-approve`, { sha256, text });
}

export function rejectVersion(versionId: string, sha256: string): Promise<SkillVersion> {
  return apiPostJson(`/api/skills/versions/${id(versionId)}/reject`, { sha256 });
}

export function archiveSkill(skillId: string): Promise<SkillDetail> {
  return apiPostJson(`/api/skills/${id(skillId)}/archive`);
}

export function restoreSkill(skillId: string): Promise<SkillDetail> {
  return apiPostJson(`/api/skills/${id(skillId)}/restore`);
}

/**
 * The weekly curator (Phase 12 D16): stale marks, at most three proposals
 * (pending versions, decided on each skill's page) and archive suggestions
 * the owner archives or dismisses here. The curator never applies anything.
 */
export type ArchiveReason = "unused" | "duplicate" | "outdated" | "merged";

export interface CuratorRun {
  id: string;
  week: string;
  outcome: string;
  started_at: string;
  finished_at: string | null;
  stale_marked: number;
  reactivated: number;
  skills_considered: number;
  proposals_created: number;
  proposals_dropped: number;
  drop_reasons: Record<string, number>;
  proposal_version_ids: string[];
}

export interface ArchiveSuggestion {
  run_id: string;
  skill_id: string;
  skill_name: string;
  skill_status: SkillStatus;
  use_count: number;
  last_used_at: string | null;
  reason: ArchiveReason;
  into_skill_id: string | null;
  into_skill_name: string | null;
}

export interface CuratorState {
  workspace: string;
  latest_run: CuratorRun | null;
  suggestions: ArchiveSuggestion[];
}

export const ARCHIVE_REASON_LABELS: Record<ArchiveReason, string> = {
  unused: "Uzun süredir kullanılmıyor",
  duplicate: "Başka bir beceriyle aynı işi yapıyor",
  outdated: "Güncelliğini yitirmiş",
  merged: "Başka bir beceriyle birleştirilmesi önerildi",
};

export const CURATOR_ACTION_LABELS: Record<string, string> = {
  edit: "düzenleme",
  merge: "birleştirme",
};

export function fetchCurator(workspaceId: string): Promise<CuratorState> {
  return apiGetJson(`/api/skills/curator?${ws(workspaceId)}`);
}

export function dismissSuggestion(runId: string, skillId: string): Promise<unknown> {
  return apiPostJson(`/api/skills/curator/dismiss`, { run_id: runId, skill_id: skillId });
}

/** A curator version's provenance, in Friday's words (no model text). */
export function curatorNote(provenance: Record<string, unknown> | null | undefined): string | null {
  if (!provenance || typeof provenance.curator_run_id !== "string") return null;
  const action = typeof provenance.action === "string" ? CURATOR_ACTION_LABELS[provenance.action] : undefined;
  const week = typeof provenance.week === "string" ? provenance.week : "";
  return [action ? `Haftalık küratör ${action} önerisi` : "Haftalık küratör önerisi", week].filter(Boolean).join(" · ");
}

/**
 * Phase 18 D3: an experience version's provenance, in Friday's words (no
 * model text): a new skill or a correction, and how many conversations it
 * was drawn from.
 */
export function experienceNote(provenance: Record<string, unknown> | null | undefined): string | null {
  if (!provenance || provenance.kind !== "experience") return null;
  const count = Array.isArray(provenance.sources) ? provenance.sources.length : 0;
  const kind = provenance.action === "patch" ? "düzeltme önerisi" : "yeni beceri önerisi";
  return `Deneyimden ${kind} · ${count} konuşmadan`;
}

/**
 * Phase 18 D4: knowledge skills from a page (`/öğren <url>` in chat) or a
 * file ("Dosyadan öğren" here). Friday stores the source text word for word
 * as references (always untrusted data) and writes only the index; the
 * result is a pending version the owner approves like any other.
 */
export type LearnStatus = "queued" | "running" | "done" | "failed";

export interface LearnJobSource {
  label: string;
  url: string;
  sha256: string;
  chars: number;
  fetched_at: string;
}

export interface LearnJob {
  id: string;
  kind: "web" | "file";
  status: LearnStatus;
  outcome: string;
  reason: string;
  sources: LearnJobSource[];
  references: number;
  truncated: boolean;
  text_deleted: boolean;
  version_id: string | null;
  skill_id: string | null;
  created_at: string;
  finished_at: string | null;
}

export interface LearnJobList {
  workspace: string;
  limits: { per_day: number; file_max_bytes: number };
  jobs: LearnJob[];
}

/** Each closed learn outcome in Friday's words (`SkillLearnJob.Outcome`). */
export const LEARN_OUTCOME_LABELS: Record<string, string> = {
  pending: "Sırada",
  proposed: "Taslak hazır, onayını bekliyor",
  skipped_cap: "Bekleyen öğrenme taslakları dolu; önce onlara karar ver",
  skipped_budget: "Bütçe sınırı: bugün öğrenilemedi",
  no_prompt: "Öğrenme komutu kurulmamış",
  no_provider: "Uygun model yok",
  gateway_error: "Model yanıt vermedi",
  parse_error: "Model yanıtı okunamadı",
  dropped: "Taslak reddedildi",
  empty: "Kaynakta metin yok",
  expired: "Süresi doldu (metin silindi)",
  denied: "Güvenlik kuralı engelledi",
  failed: "Başarısız",
};

/** Closed drop reasons that deserve their own words. */
export const LEARN_REASON_LABELS: Record<string, string> = {
  scan_dangerous: "güvenlik taraması tehlikeli bir kalıp buldu",
  invalid_name: "geçersiz ad",
  invalid_description: "geçersiz açıklama",
  index_too_long: "dizin çok uzun",
  name_taken: "uygun ad bulunamadı",
};

export function learnOutcomeLabel(job: Pick<LearnJob, "status" | "outcome" | "reason">): string {
  if (job.status === "queued" || job.status === "running") return "Okunuyor, taslak hazırlanıyor…";
  const base = LEARN_OUTCOME_LABELS[job.outcome] ?? job.outcome;
  const reason = job.reason ? (LEARN_REASON_LABELS[job.reason] ?? job.reason) : "";
  return reason ? `${base} (${reason})` : base;
}

export function fetchLearnJobs(workspaceId: string): Promise<LearnJobList> {
  return apiGetJson(`/api/skills/learn?${ws(workspaceId)}`);
}

export function learnFromFile(workspaceId: string, file: File): Promise<LearnJob> {
  const form = new FormData();
  form.set("file", file, file.name);
  return apiPostForm(`/api/skills/learn?${ws(workspaceId)}`, form);
}

/** The file types "Dosyadan öğren" accepts (the server checks again). */
export function isLearnableFile(name: string): boolean {
  const lower = name.toLowerCase();
  return lower.endsWith(".md") || lower.endsWith(".txt");
}

/**
 * A learned version's provenance, in Friday's words: where it came from
 * (the owner's own URLs or file name), never model text.
 */
export function learnNote(provenance: Record<string, unknown> | null | undefined): string | null {
  if (!provenance || provenance.kind !== "learn") return null;
  const sources = Array.isArray(provenance.sources) ? provenance.sources : [];
  const labels = sources
    .map((s) => (s && typeof s === "object" ? String((s as Record<string, unknown>).label ?? "") : ""))
    .filter(Boolean);
  const kind = provenance.learn_source === "file" ? "dosyadan" : "web sayfasından";
  return labels.length ? `Öğrenilen ${kind}: ${labels.join(", ")}` : `Öğrenilen ${kind}`;
}

/** True when the chat draft is a `/öğren` command (the composer's hint). */
export function isLearnCommand(text: string): boolean {
  return /^\s*\/(öğren|ogren|learn)(\s|$)/i.test(text);
}
