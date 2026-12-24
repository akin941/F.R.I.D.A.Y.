"use client";

import { useState } from "react";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { StatusPill } from "@/components/ui/status-pill";
import { ProblemList } from "@/components/flows/ProblemList";
import { ApiError, errorMessage } from "@/lib/api-client";
import {
  EFFECT_LABELS,
  VERSION_STATUS_LABELS,
  approveVersion,
  codeLabel,
  describeTrigger,
  retireVersion,
  reviewVersion,
  type AllowlistEntry,
  type FlowTrigger,
  type SubflowReviewNode,
  type FlowVersion,
  type VersionReview,
} from "@/lib/api/flows";
import { formatDateTime } from "@/lib/format/relative-time";

/**
 * A flow's versions (ADR-019 decisions 1-3). A draft is approved only from
 * its review: the allowlist Friday computed from the definition, its hash
 * and any problem that blocks approval. The approve call echoes the
 * sha256 and allowlist hash shown here; if either changed since, the
 * server refuses with a conflict and the owner reviews again.
 */
export function FlowVersions({
  flowId,
  versions,
  busy,
  onChanged,
}: {
  flowId: string;
  versions: FlowVersion[];
  busy: boolean;
  onChanged: (notice: string) => Promise<void>;
}) {
  if (versions.length === 0) {
    return <p className="text-sm text-muted-foreground">Sürüm yok.</p>;
  }
  return (
    <ul className="flex flex-col gap-2" aria-label="Sürümler">
      {versions.map((version) => (
        <VersionRow key={version.id} flowId={flowId} version={version} busy={busy} onChanged={onChanged} />
      ))}
    </ul>
  );
}

function VersionRow({
  flowId,
  version,
  busy,
  onChanged,
}: {
  flowId: string;
  version: FlowVersion;
  busy: boolean;
  onChanged: (notice: string) => Promise<void>;
}) {
  const [review, setReview] = useState<VersionReview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [working, setWorking] = useState(false);
  const trigger = (version.definition.trigger ?? null) as FlowTrigger | null;
  const disabled = busy || working;

  async function act(action: () => Promise<unknown>, success: string, failure: string) {
    setWorking(true);
    setError(null);
    try {
      await action();
      setReview(null);
      await onChanged(success);
    } catch (err) {
      // A conflict means the version or its allowlist changed since this
      // review: drop the stale hashes so the owner reviews again.
      if (err instanceof ApiError && err.status === 409) setReview(null);
      setError(errorMessage(err, failure));
    } finally {
      setWorking(false);
    }
  }

  async function loadReview() {
    setWorking(true);
    setError(null);
    try {
      setReview(await reviewVersion(flowId, version.id));
    } catch (err) {
      setError(errorMessage(err, "İnceleme yüklenemedi."));
    } finally {
      setWorking(false);
    }
  }

  return (
    <li className="flex flex-col gap-2 rounded-md border px-3 py-2 text-sm" data-testid={`flow-version-${version.number}`}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="flex flex-wrap items-center gap-2">
          <span className="font-medium">v{version.number}</span>
          <StatusPill domain="flowVersion" status={version.status} label={VERSION_STATUS_LABELS[version.status]} />
          <span className="text-xs text-muted-foreground">
            {describeTrigger(trigger)} · {formatDateTime(version.created_at)}
          </span>
        </span>
        <span className="flex gap-2">
          {version.status === "draft" && review === null ? (
            <Button type="button" size="sm" variant="outline" disabled={disabled} onClick={() => void loadReview()}>
              İncele ve onayla
            </Button>
          ) : null}
          {version.status === "approved" ? (
            <Button
              type="button"
              size="sm"
              variant="outline"
              disabled={disabled}
              onClick={() =>
                void act(
                  () => retireVersion(flowId, version.id),
                  `v${version.number} emekliye ayrıldı; artık kendiliğinden çalışmayacak.`,
                  "Sürüm emekliye ayrılamadı.",
                )
              }
            >
              Emekliye ayır
            </Button>
          ) : null}
        </span>
      </div>
      {error ? (
        <Alert variant="destructive">
          <AlertDescription>{error}</AlertDescription>
        </Alert>
      ) : null}
      {review ? (
        <ReviewPanel
          review={review}
          disabled={disabled}
          onCancel={() => setReview(null)}
          onApprove={() =>
            void act(
              () => approveVersion(flowId, version.id, review.review.sha256, review.review.allowlist_hash),
              `v${version.number} onaylandı. Tetikleyicisiyle kendiliğinden çalışabilir.`,
              "Sürüm onaylanamadı.",
            )
          }
        />
      ) : null}
      <details>
        <summary className="cursor-pointer text-xs text-muted-foreground">Tanımı göster</summary>
        <pre className="mt-2 max-h-80 overflow-auto rounded bg-muted p-2 font-mono text-xs">
          {JSON.stringify(version.definition, null, 2)}
        </pre>
      </details>
    </li>
  );
}

function AllowlistItems({ entries, label }: { entries: AllowlistEntry[]; label: string }) {
  return (
    <ul className="flex flex-col gap-1" aria-label={label}>
      {entries.map((entry) => (
        <li key={`${entry.effect}:${entry.subject}`} className="flex flex-wrap gap-2">
          <span>{EFFECT_LABELS[entry.effect] ?? entry.effect}</span>
          <code className="font-mono text-xs">{entry.subject}</code>
        </li>
      ))}
    </ul>
  );
}

/** The review's folded call tree (Phase 21 D4): per callee its approved
 * version and stored allowlist, then its own callees, indented. */
function SubflowTree({ nodes }: { nodes: SubflowReviewNode[] }) {
  return (
    <ul className="flex flex-col gap-2" aria-label="Alt akışlar">
      {nodes.map((node, index) => {
        const name = node.name || "Bilinmeyen akış";
        return (
          <li
            key={`${node.flow_id}:${index}`}
            className="flex flex-col gap-1 border-l-2 pl-3"
            data-testid={`flow-review-subflow-${node.flow_id}`}
          >
            <span className="flex flex-wrap items-center gap-2">
              <span>{EFFECT_LABELS.subflow}:</span>
              <span className="font-medium">{name}</span>
              {node.version !== null ? (
                <span className="text-xs text-muted-foreground">v{node.version}</span>
              ) : (
                <span className="text-xs text-warning">{codeLabel("subflow_not_callable")}</span>
              )}
            </span>
            {node.version !== null ? (
              node.allowlist.filter((entry) => entry.effect !== "subflow").length === 0 ? (
                <p className="text-xs text-muted-foreground">Kendisi hiçbir araç, model ya da bildirim kullanmıyor.</p>
              ) : (
                <AllowlistItems
                  entries={node.allowlist.filter((entry) => entry.effect !== "subflow")}
                  label={`${name} izin listesi`}
                />
              )
            ) : null}
            {node.nested.length > 0 ? <SubflowTree nodes={node.nested} /> : null}
          </li>
        );
      })}
    </ul>
  );
}

function ReviewPanel({
  review,
  disabled,
  onApprove,
  onCancel,
}: {
  review: VersionReview;
  disabled: boolean;
  onApprove: () => void;
  onCancel: () => void;
}) {
  const { allowlist, problems, approvable, sha256 } = review.review;
  const subflows = review.review.subflows ?? [];
  return (
    <div className="flex flex-col gap-2 rounded-md bg-muted/50 p-3" data-testid="flow-review">
      <p className="font-medium">Bu sürüm onaylanırsa sen yokken şunları yapabilir:</p>
      {allowlist.length === 0 ? (
        <p className="text-muted-foreground">Hiçbir araç, model ya da bildirim kullanmıyor.</p>
      ) : (
        <AllowlistItems entries={allowlist} label="İzin listesi" />
      )}
      {subflows.length > 0 ? (
        <section aria-labelledby={`flow-review-subflows-${sha256.slice(0, 8)}`} className="flex flex-col gap-1">
          <p id={`flow-review-subflows-${sha256.slice(0, 8)}`} className="font-medium">
            Çağırdığı alt akışlar şunları yapabilir:
          </p>
          <SubflowTree nodes={subflows} />
          <p className="text-xs text-muted-foreground">
            Bu onay alt akışlarda hiçbir şeyi onaylamaz: her biri kendi onaylı sürümüyle çalışır,
            onay adımları kendi kartını açar. Bir alt akış değişirse bu sürüm yeniden onay ister.
          </p>
        </section>
      ) : null}
      <p className="text-xs text-muted-foreground">
        Yazma işlemleri yine her seferinde onay kartı açar. Listede olmayan her işlem engellenir ve
        denetim kaydına yazılır.
      </p>
      <p className="text-xs text-muted-foreground">
        Özet: <code className="font-mono">{sha256.slice(0, 12)}</code>
      </p>
      {problems.length > 0 ? <ProblemList problems={problems} title="Onaylanamaz" /> : null}
      <div className="flex gap-2">
        <Button type="button" size="sm" disabled={disabled || !approvable} onClick={onApprove}>
          Onayla
        </Button>
        <Button type="button" size="sm" variant="ghost" disabled={disabled} onClick={onCancel}>
          Vazgeç
        </Button>
      </div>
    </div>
  );
}
