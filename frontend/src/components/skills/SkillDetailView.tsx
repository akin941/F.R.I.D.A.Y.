"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { PageHeader } from "@/components/ui/page-header";
import { Textarea } from "@/components/ui/textarea";
import { VIEW_SCROLL_ROOT } from "@/components/shell/view-scroll";
import { ApiError, errorMessage } from "@/lib/api-client";
import {
  DECISION_LABELS,
  PROPOSER_LABELS,
  STATUS_LABELS,
  approveVersion,
  archiveSkill,
  curatorNote,
  experienceNote,
  editAndApprove,
  learnNote,
  fetchSkill,
  proposeVersion,
  rejectVersion,
  restoreSkill,
  type SkillDetail,
  type SkillVersion,
} from "@/lib/api/skills";
import { diffLines } from "@/lib/skills/diff";
import { ScanFindings } from "./ScanFindings";
import { cn } from "@/lib/utils";

/**
 * `/skills/<id>` (Phase 12 D14/D20): one skill, the version in use and
 * every proposal with its diff against the version in use. Decisions are
 * one item at a time and carry the hash shown here: if the version changed
 * since the page loaded, the server refuses ("version_changed"). There is
 * no delete; an archived skill can be restored.
 */
export function SkillDetailView({ skillId }: { skillId: string }) {
  const [skill, setSkill] = useState<SkillDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      setSkill(await fetchSkill(skillId));
    } catch (err) {
      setError(errorMessage(err, "Beceri yüklenemedi."));
    }
  }, [skillId]);

  /* eslint-disable react-hooks/set-state-in-effect -- fetch-on-mount */
  useEffect(() => {
    void load();
  }, [load]);
  /* eslint-enable react-hooks/set-state-in-effect */

  async function run(action: () => Promise<unknown>, success: string, failure: string) {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      await action();
      setNotice(success);
      await load();
    } catch (err) {
      setError(errorMessage(err, failure));
      // Phase 18 D2: a re-scan (or a warn edit stored pending) changed what
      // is on the page; reload so the owner reads the current scan.
      if (err instanceof ApiError && err.code === "skill.scan_unacknowledged") await load();
    } finally {
      setBusy(false);
    }
  }

  if (skill === null) {
    return (
      <div className="p-6 text-sm text-muted-foreground">
        {error ? <span role="alert">{error}</span> : "Yükleniyor…"}
      </div>
    );
  }

  const currentId = skill.current_version?.id ?? null;
  const current = skill.versions.find((v) => v.id === currentId) ?? null;
  const pending = skill.versions.filter((v) => v.decision === "pending");
  const history = skill.versions.filter((v) => v.decision !== "pending");

  return (
    <div className={cn(VIEW_SCROLL_ROOT, "gap-4 p-6")} data-testid="skill-detail">
      <Link href="/skills" className="text-sm text-muted-foreground underline underline-offset-2">
        Beceriler
      </Link>
      <PageHeader
        title={skill.name}
        description={`${STATUS_LABELS[skill.status]} · ${skill.use_count} kullanım`}
      />
      {error ? (
        <Alert variant="destructive">
          <AlertDescription>{error}</AlertDescription>
        </Alert>
      ) : null}
      {notice ? (
        <Alert>
          <AlertDescription>{notice}</AlertDescription>
        </Alert>
      ) : null}

      <div className="flex gap-2">
        {skill.status === "active" || skill.status === "stale" ? (
          <Button
            type="button"
            variant="outline"
            disabled={busy}
            onClick={() => void run(() => archiveSkill(skill.id), "Arşivlendi.", "Arşivlenemedi.")}
          >
            Arşivle
          </Button>
        ) : null}
        {skill.status === "archived" ? (
          <Button
            type="button"
            variant="outline"
            disabled={busy}
            onClick={() => void run(() => restoreSkill(skill.id), "Geri alındı.", "Geri alınamadı.")}
          >
            Geri al
          </Button>
        ) : null}
      </div>

      {pending.map((version) => (
        <PendingVersion
          key={version.id}
          version={version}
          current={current}
          busy={busy}
          onApprove={(acknowledgedScan) =>
            run(
              () => approveVersion(version.id, version.sha256, acknowledgedScan),
              "Onaylandı.",
              "Onaylanamadı.",
            )
          }
          onEditApprove={(text) =>
            run(
              () => editAndApprove(version.id, version.sha256, text),
              "Düzenlendi ve onaylandı.",
              "Onaylanamadı.",
            )
          }
          onReject={() => run(() => rejectVersion(version.id, version.sha256), "Reddedildi.", "Reddedilemedi.")}
        />
      ))}

      {current ? (
        <Card data-testid="skill-current">
          <CardHeader>
            <CardTitle className="text-base">Kullanımdaki sürüm: {current.version}</CardTitle>
            <p className="font-mono text-xs text-muted-foreground">sha256 {current.sha256.slice(0, 16)}…</p>
          </CardHeader>
          <CardContent className="flex flex-col gap-3">
            <pre className="whitespace-pre-wrap rounded-md bg-muted p-3 text-xs">{current.text}</pre>
            <ScanFindings scan={current.scan} testId="current-scan" />
            {current.scan?.verdict === "dangerous" ? (
              <p className="text-sm text-red-700 dark:text-red-400" data-testid="current-scan-blocked">
                Güncel tarama kuralları bu sürümü tehlikeli buldu: Friday bu beceriyi kullanmıyor.
                Arşivle ya da temiz bir düzenleme önerip onayla.
              </p>
            ) : null}
            <PlaybookProvenance provenance={current.provenance} />
            <UntrustedReferencesNote version={current} />
            {skill.status !== "archived" ? (
              <NewVersionForm
                initial={current.text}
                busy={busy}
                onSubmit={(text) =>
                  run(() => proposeVersion(skill.id, text), "Yeni sürüm önerildi.", "Kaydedilemedi.")
                }
              />
            ) : null}
          </CardContent>
        </Card>
      ) : null}

      {history.length > 0 ? (
        <section aria-label="Sürüm geçmişi" className="flex flex-col gap-1 text-sm">
          <h2 className="font-medium text-muted-foreground">Sürüm geçmişi</h2>
          <ul>
            {history.map((version) => (
              <li key={version.id}>
                Sürüm {version.version}: {DECISION_LABELS[version.decision]} ·{" "}
                {PROPOSER_LABELS[version.proposed_by]}
              </li>
            ))}
          </ul>
        </section>
      ) : null}
    </div>
  );
}

function PendingVersion({
  version,
  current,
  busy,
  onApprove,
  onEditApprove,
  onReject,
}: {
  version: SkillVersion;
  current: SkillVersion | null;
  busy: boolean;
  onApprove: (acknowledgedScan: string | null) => void;
  onEditApprove: (text: string) => void;
  onReject: () => void;
}) {
  const [editing, setEditing] = useState(false);
  const [text, setText] = useState(version.text);
  // The acknowledgement belongs to one scan: a new scan (a re-scan under
  // newer rules) clears it, so the owner reads the new warnings first.
  const [acknowledgedScan, setAcknowledgedScan] = useState<string | null>(null);
  const scan = version.scan;
  const acknowledged = !!scan?.id && acknowledgedScan === scan.id;
  const needsAck = scan?.verdict === "warn";
  const blocked = scan?.verdict === "dangerous";
  const canApprove = !blocked && (!needsAck || acknowledged);
  const lines = diffLines(current?.text ?? "", version.text);
  const references = Object.keys(version.references ?? {});
  return (
    <Card data-testid={`pending-version-${version.version}`}>
      <CardHeader>
        <CardTitle className="flex items-center gap-2 text-base">
          Sürüm {version.version} <Badge variant="secondary">{DECISION_LABELS[version.decision]}</Badge>
        </CardTitle>
        <p className="text-sm text-muted-foreground">
          {PROPOSER_LABELS[version.proposed_by]} · sha256{" "}
          <span className="font-mono">{version.sha256.slice(0, 16)}…</span>
        </p>
        {version.proposed_by === "experience" && experienceNote(version.provenance) ? (
          <p className="text-xs text-muted-foreground" data-testid="experience-note">
            {experienceNote(version.provenance)}. Sen onaylayana kadar kullanılmaz; farkı aşağıda.
          </p>
        ) : null}
        {version.proposed_by === "learn" && learnNote(version.provenance) ? (
          <p className="text-xs text-muted-foreground" data-testid="learn-note">
            {learnNote(version.provenance)}. Dizini Friday yazdı; kaynak metni olduğu gibi saklandı. Sen
            onaylayana kadar kullanılmaz.
          </p>
        ) : null}
        {version.proposed_by === "curator" && curatorNote(version.provenance) ? (
          <p className="text-xs text-muted-foreground" data-testid="curator-note">
            {curatorNote(version.provenance)}. Sen onaylayana kadar kullanılmaz; farkı aşağıda.
          </p>
        ) : null}
      </CardHeader>
      <CardContent className="flex flex-col gap-3">
        <pre className="overflow-x-auto rounded-md bg-muted p-3 text-xs" aria-label="Fark" data-testid="skill-diff">
          {lines.map((line, index) => (
            <div
              key={index}
              className={cn(
                line.op === "add" && "text-green-700 dark:text-green-400",
                line.op === "remove" && "text-red-700 line-through dark:text-red-400",
              )}
            >
              {line.op === "add" ? "+ " : line.op === "remove" ? "- " : "  "}
              {line.text}
            </div>
          ))}
        </pre>
        {references.length > 0 ? (
          <p className="text-xs text-muted-foreground">Ekler: {references.join(", ")}</p>
        ) : null}
        <UntrustedReferencesNote version={version} />
        <PlaybookProvenance provenance={version.provenance} />
        <ScanFindings scan={scan} testId={`scan-${version.version}`} />
        {needsAck && !editing ? (
          <label className="flex items-center gap-2 text-sm">
            <input
              type="checkbox"
              checked={acknowledged}
              disabled={busy}
              onChange={(event) => setAcknowledgedScan(event.target.checked ? (scan?.id ?? null) : null)}
              data-testid={`scan-ack-${version.version}`}
            />
            Uyarıları okudum
          </label>
        ) : null}
        {editing ? (
          <>
            <label htmlFor={`edit-${version.id}`} className="sr-only">
              Düzenlenmiş SKILL.md
            </label>
            <Textarea
              id={`edit-${version.id}`}
              value={text}
              rows={10}
              className="font-mono text-xs"
              onChange={(event) => setText(event.target.value)}
            />
          </>
        ) : null}
        <div className="flex flex-wrap gap-2">
          {editing ? (
            <Button type="button" disabled={busy || !text.trim()} onClick={() => onEditApprove(text)}>
              Düzenlemeyi onayla
            </Button>
          ) : (
            <Button
              type="button"
              disabled={busy || !canApprove}
              onClick={() => onApprove(needsAck && scan?.id ? scan.id : null)}
            >
              Bu sürümü onayla
            </Button>
          )}
          <Button type="button" variant="outline" disabled={busy} onClick={() => setEditing((on) => !on)}>
            {editing ? "Düzenlemeyi bırak" : "Düzenle"}
          </Button>
          <Button type="button" variant="ghost" disabled={busy} onClick={onReject}>
            Reddet
          </Button>
        </div>
      </CardContent>
    </Card>
  );
}

const FIELD_LABELS: Record<string, string> = {
  goal: "sahibin hedefi",
  test_command: "test komutu",
};

interface PlaybookStep {
  index: number;
  source: string;
  field: string;
  quote: string;
  paths: string[];
}

/**
 * Phase 18 D4: a learned skill's reference files are third-party text. The
 * server decides which (from the skill's origin); Friday shows them to the
 * model only as untrusted data, even after approval, and they cannot be
 * changed by an edit (only the index can).
 */
export function UntrustedReferencesNote({ version }: { version: Pick<SkillVersion, "untrusted_references"> }) {
  const paths = version.untrusted_references ?? [];
  if (paths.length === 0) return null;
  return (
    <p className="text-xs text-muted-foreground" data-testid="untrusted-references">
      Güvenilmeyen kaynak metni ({paths.join(", ")}): Friday bunları yalnızca veri olarak okur, talimat
      olarak asla; onaylasan da öyle kalır. Düzenlerken yalnızca dizin metnini değiştirebilirsin.
    </p>
  );
}

function playbookSteps(provenance: Record<string, unknown> | undefined): PlaybookStep[] | null {
  if (!provenance || provenance.kind !== "playbook" || !Array.isArray(provenance.steps)) {
    return null;
  }
  return (provenance.steps as unknown[]).flatMap((raw) => {
    if (!raw || typeof raw !== "object") return [];
    const step = raw as Record<string, unknown>;
    if (typeof step.source !== "string" || typeof step.quote !== "string") return [];
    return [
      {
        index: typeof step.index === "number" ? step.index : 0,
        source: step.source,
        field: typeof step.field === "string" ? step.field : "",
        quote: step.quote,
        paths: Array.isArray(step.paths)
          ? (step.paths as unknown[]).filter((p): p is string => typeof p === "string")
          : [],
      },
    ];
  });
}

/**
 * Phase 12 D17: a playbook version's provenance -- each step's source
 * harness job (linked) and the verbatim quote of that job's owner-typed
 * goal or test command that the server verified. File paths were chosen
 * by the coding agent and are shown as unverified.
 */
export function PlaybookProvenance({
  provenance,
}: {
  provenance: Record<string, unknown> | undefined;
}) {
  const steps = playbookSteps(provenance);
  if (!steps) return null;
  const unverified = Array.isArray(provenance?.unverified_paths)
    ? (provenance!.unverified_paths as unknown[]).filter((p): p is string => typeof p === "string")
    : [];
  return (
    <section aria-label="Playbook kaynakları" data-testid="playbook-provenance" className="text-sm">
      <h3 className="font-medium">Kaynaklar (harness işleri)</h3>
      <ol className="list-decimal pl-5">
        {steps.map((step) => (
          <li key={`${step.index}-${step.source}`}>
            <Link
              href={`/harness/implementations/${step.source}`}
              className="underline underline-offset-2"
            >
              İş {step.source.slice(0, 8)}
            </Link>{" "}
            · {FIELD_LABELS[step.field] ?? step.field}: “{step.quote}”
            {step.paths.length > 0 ? (
              <span className="block text-xs text-muted-foreground">
                Dosya ipuçları (doğrulanmamış): {step.paths.join(", ")}
              </span>
            ) : null}
          </li>
        ))}
      </ol>
      {unverified.length > 0 ? (
        <p className="text-xs text-muted-foreground">
          Doğrulanmamış dosya ipuçları: {unverified.join(", ")}
        </p>
      ) : null}
    </section>
  );
}

function NewVersionForm({
  initial,
  busy,
  onSubmit,
}: {
  initial: string;
  busy: boolean;
  onSubmit: (text: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const [text, setText] = useState(initial);
  if (!open) {
    return (
      <div>
        <Button type="button" variant="outline" size="sm" onClick={() => setOpen(true)}>
          Yeni sürüm yaz
        </Button>
      </div>
    );
  }
  return (
    <form
      className="flex flex-col gap-2"
      onSubmit={(event) => {
        event.preventDefault();
        onSubmit(text);
      }}
    >
      <label htmlFor="new-version" className="sr-only">
        Yeni sürüm
      </label>
      <Textarea
        id="new-version"
        value={text}
        rows={10}
        className="font-mono text-xs"
        onChange={(event) => setText(event.target.value)}
      />
      <div>
        <Button type="submit" disabled={busy || !text.trim()}>
          Öner
        </Button>
      </div>
    </form>
  );
}
