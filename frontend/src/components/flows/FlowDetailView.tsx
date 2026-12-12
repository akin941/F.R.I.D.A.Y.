"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Label } from "@/components/ui/label";
import { PageHeader } from "@/components/ui/page-header";
import { StatusPill } from "@/components/ui/status-pill";
import { Textarea } from "@/components/ui/textarea";
import { VIEW_SCROLL_ROOT } from "@/components/shell/view-scroll";
import { FlowVersions } from "@/components/flows/FlowVersions";
import { parseDefinition } from "@/components/flows/FlowsView";
import { ErrorFlowPanel } from "@/components/flows/ErrorFlowPanel";
import { PollPanel } from "@/components/flows/PollPanel";
import { ProblemList } from "@/components/flows/ProblemList";
import { SubflowPanel } from "@/components/flows/SubflowPanel";
import { SubflowPicker } from "@/components/flows/SubflowPicker";
import { WebhookPanel } from "@/components/flows/WebhookPanel";
import { errorMessage } from "@/lib/api-client";
import {
  RUN_STATUS_LABELS,
  TRIGGER_LABELS,
  codeLabel,
  createVersion,
  describeTrigger,
  fetchFlow,
  fetchRuns,
  fetchVersions,
  problemsOf,
  requestRun,
  trashFlow,
  updateFlow,
  type FlowRun,
  type FlowSummary,
  type FlowVersion,
  type Problem,
} from "@/lib/api/flows";
import { formatDateTime, formatRelativeTime } from "@/lib/format/relative-time";
import { cn } from "@/lib/utils";

const ACTIVE_RUN = new Set(["queued", "running"]);
const POLL_MS = 3000;

/**
 * `/flows/<id>` (Phase 14, ADR-019): one flow -- on/off, its approved
 * trigger, a manual run, the webhook secret, every version with review and
 * approval, a new draft editor and the recent runs.
 */
export function FlowDetailView({ flowId }: { flowId: string }) {
  const router = useRouter();
  const [flow, setFlow] = useState<FlowSummary | null>(null);
  const [versions, setVersions] = useState<FlowVersion[]>([]);
  const [runs, setRuns] = useState<FlowRun[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [problems, setProblems] = useState<Problem[]>([]);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [draft, setDraft] = useState<string | null>(null);
  const [runInput, setRunInput] = useState("");

  const load = useCallback(async () => {
    try {
      const [nextFlow, nextVersions, nextRuns] = await Promise.all([
        fetchFlow(flowId),
        fetchVersions(flowId),
        fetchRuns(flowId),
      ]);
      setFlow(nextFlow);
      setVersions(nextVersions.versions);
      setRuns(nextRuns.runs);
    } catch (err) {
      setError(errorMessage(err, "Akış yüklenemedi."));
    }
  }, [flowId]);

  /* eslint-disable react-hooks/set-state-in-effect -- fetch-on-mount */
  useEffect(() => {
    void load();
  }, [load]);
  /* eslint-enable react-hooks/set-state-in-effect */

  // While a run is queued or running, refresh the run list.
  const hasActiveRun = runs.some((run) => ACTIVE_RUN.has(run.status));
  useEffect(() => {
    if (!hasActiveRun) return;
    const timer = window.setInterval(() => {
      fetchRuns(flowId)
        .then((data) => setRuns(data.runs))
        .catch(() => undefined);
    }, POLL_MS);
    return () => window.clearInterval(timer);
  }, [hasActiveRun, flowId]);

  const changed = useCallback(
    async (message: string) => {
      setNotice(message);
      setError(null);
      await load();
    },
    [load],
  );

  async function act(action: () => Promise<unknown>, success: string, failure: string) {
    setBusy(true);
    setError(null);
    setProblems([]);
    setNotice(null);
    try {
      await action();
      await changed(success);
      return true;
    } catch (err) {
      setProblems(problemsOf(err));
      setError(errorMessage(err, failure));
      return false;
    } finally {
      setBusy(false);
    }
  }

  if (flow === null) {
    return (
      <div className="p-6 text-sm text-muted-foreground">
        {error ? <span role="alert">{error}</span> : "Yükleniyor…"}
      </div>
    );
  }

  const latest = versions[0] ?? null;
  const editorText = draft ?? (latest ? `${JSON.stringify(latest.definition, null, 2)}\n` : "");

  function startRun() {
    setNotice(null);
    setProblems([]);
    let input: Record<string, unknown> | undefined;
    if (runInput.trim()) {
      const parsed = parseDefinition(runInput);
      if ("error" in parsed || typeof parsed.value !== "object" || parsed.value === null || Array.isArray(parsed.value)) {
        setError("Girdi bir JSON nesnesi olmalı.");
        return;
      }
      input = parsed.value as Record<string, unknown>;
    }
    void act(() => requestRun(flow!.id, input), "Çalışma başlatıldı.", "Çalışma başlatılamadı.");
  }

  function saveDraft() {
    setNotice(null);
    setProblems([]);
    const parsed = parseDefinition(editorText);
    if ("error" in parsed) {
      setError(parsed.error);
      return;
    }
    void act(() => createVersion(flowId, parsed.value), "Yeni taslak kaydedildi. Onaylamak için incele.", "Taslak kaydedilemedi.").then(
      (ok) => {
        if (ok) setDraft(null);
      },
    );
  }

  return (
    <div className={cn(VIEW_SCROLL_ROOT, "gap-4 p-6")} data-testid="flow-detail">
      <Link href="/flows" className="text-sm text-muted-foreground underline underline-offset-2">
        Akışlar
      </Link>
      <PageHeader
        title={flow.name}
        description={flow.description || undefined}
        actions={
          <>
            <Button
              type="button"
              variant="outline"
              disabled={busy}
              onClick={() =>
                void act(
                  () => updateFlow(flow.id, { enabled: !flow.enabled }),
                  flow.enabled ? "Akış kapatıldı; kendiliğinden çalışmayacak." : "Akış açıldı.",
                  "Akış güncellenemedi.",
                )
              }
            >
              {flow.enabled ? "Kapat" : "Aç"}
            </Button>
            <ConfirmDialog
              trigger={
                <Button type="button" variant="ghost" disabled={busy}>
                  Sil
                </Button>
              }
              title="Akış çöp kutusuna taşınsın mı?"
              description={
                "Akış hemen durur: tetikleyicileri çalışmaz, süren çalışmaları iptal edilir ve " +
                "bekleyen onay kartı geri çekilir. Çöp kutusundan geri yükleyebilirsin; süre " +
                "dolunca kalıcı olarak silinir."
              }
              confirmLabel="Çöp kutusuna taşı"
              errorFallback="Akış silinemedi."
              onConfirm={async () => {
                await trashFlow(flow.id);
                router.push("/flows");
              }}
            />
          </>
        }
      />
      {error ? (
        <Alert variant="destructive">
          <AlertDescription>{error}</AlertDescription>
        </Alert>
      ) : null}
      {problems.length > 0 ? <ProblemList problems={problems} /> : null}
      {notice ? (
        <Alert>
          <AlertDescription>{notice}</AlertDescription>
        </Alert>
      ) : null}

      <Card>
        <CardHeader>
          <CardTitle className="text-base">Tetikleyici</CardTitle>
        </CardHeader>
        <CardContent className="flex flex-col gap-3 text-sm">
          <p data-testid="flow-trigger">
            {!flow.enabled
              ? "Akış kapalı: hiçbir tetikleyici çalıştırmaz."
              : flow.approved_version
                ? `v${flow.approved_version.number}: ${describeTrigger(flow.approved_version.trigger)}`
                : "Onaylı sürüm yok: yalnızca elle çalıştırılabilir."}
            {flow.enabled && flow.next_run_at ? (
              <span className="text-muted-foreground">
                {" · sıradaki çalışma "}
                <time dateTime={flow.next_run_at} title={formatDateTime(flow.next_run_at)}>
                  {formatRelativeTime(flow.next_run_at)}
                </time>
              </span>
            ) : null}
          </p>
          <PollPanel flow={flow} onChanged={changed} />
          <SubflowPanel flow={flow} />
          <ErrorFlowPanel flow={flow} onChanged={changed} />
          <details>
            <summary className="cursor-pointer text-muted-foreground">Webhook</summary>
            <div className="mt-2">
              <WebhookPanel flow={flow} onChanged={changed} />
            </div>
          </details>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle className="text-base">Şimdi çalıştır</CardTitle>
          <p className="text-sm text-muted-foreground">
            Elle çalıştırma en son taslağı ya da onaylı sürümü kullanır ve sen buradayken çalışır.
          </p>
        </CardHeader>
        <CardContent>
          <form
            className="flex flex-col gap-2"
            onSubmit={(event) => {
              event.preventDefault();
              startRun();
            }}
          >
            <Label htmlFor="flow-run-input">Girdi (isteğe bağlı JSON nesnesi)</Label>
            <Textarea
              id="flow-run-input"
              value={runInput}
              rows={3}
              spellCheck={false}
              placeholder='{"name": "Ada"}'
              className="font-mono text-xs"
              disabled={busy}
              onChange={(event) => setRunInput(event.target.value)}
            />
            <div>
              <Button type="submit" disabled={busy || !flow.enabled}>
                Çalıştır
              </Button>
            </div>
          </form>
        </CardContent>
      </Card>

      <section aria-labelledby="flow-runs-heading" className="flex flex-col gap-2">
        <h2 id="flow-runs-heading" className="text-sm font-medium text-muted-foreground">
          Son çalışmalar
        </h2>
        {runs.length === 0 ? (
          <p className="text-sm text-muted-foreground">Henüz çalışma yok.</p>
        ) : (
          <ul className="flex flex-col gap-1.5" aria-label="Çalışmalar">
            {runs.slice(0, 20).map((run) => (
              <li key={run.id}>
                <Link
                  href={`/flows/runs/${run.id}`}
                  className="flex flex-wrap items-center justify-between gap-2 rounded-md border px-3 py-2 text-sm hover:bg-muted"
                >
                  <span className="flex flex-wrap items-center gap-2">
                    <StatusPill domain="flowRun" status={run.status} label={RUN_STATUS_LABELS[run.status]} />
                    {run.parent_run ? (
                      <span
                        className="rounded border px-1.5 py-0.5 text-xs text-muted-foreground"
                        data-testid="flow-run-child-badge"
                      >
                        Alt çalıştırma
                      </span>
                    ) : null}
                    <span className="text-xs text-muted-foreground">
                      v{run.version} · {TRIGGER_LABELS[run.trigger_kind]}
                      {run.error_code ? ` · ${codeLabel(run.error_code)}` : ""}
                    </span>
                  </span>
                  <time className="text-xs text-muted-foreground" dateTime={run.created_at} title={formatDateTime(run.created_at)}>
                    {formatRelativeTime(run.created_at)}
                  </time>
                </Link>
              </li>
            ))}
          </ul>
        )}
      </section>

      <section aria-labelledby="flow-versions-heading" className="flex flex-col gap-2">
        <h2 id="flow-versions-heading" className="text-sm font-medium text-muted-foreground">
          Sürümler
        </h2>
        <FlowVersions flowId={flow.id} versions={versions} busy={busy} onChanged={changed} />
      </section>

      <Card>
        <CardHeader>
          <CardTitle className="text-base">Yeni sürüm</CardTitle>
          <p className="text-sm text-muted-foreground">
            Sürümler değiştirilemez: düzenleme yeni bir taslak oluşturur. Onaylı sürüm, yenisini
            onaylayana kadar çalışmaya devam eder.
          </p>
        </CardHeader>
        <CardContent>
          <form
            className="flex flex-col gap-2"
            onSubmit={(event) => {
              event.preventDefault();
              saveDraft();
            }}
          >
            <Label htmlFor="flow-version-editor" className="sr-only">
              Tanım
            </Label>
            <Textarea
              id="flow-version-editor"
              value={editorText}
              rows={14}
              spellCheck={false}
              className="font-mono text-xs"
              disabled={busy}
              onChange={(event) => setDraft(event.target.value)}
            />
            <div>
              <Button type="submit" disabled={busy || !editorText.trim()}>
                Taslak olarak kaydet
              </Button>
            </div>
          </form>
          <div className="mt-4 border-t pt-4">
            <SubflowPicker
              flowId={flow.id}
              workspaceId={flow.workspace}
              editorText={editorText}
              disabled={busy}
              onInsert={(text, target) => {
                setDraft(text);
                setError(null);
                setNotice(`"${target.name}" çağıran adım taslağa eklendi; girdileri doldurup kaydet.`);
              }}
              onError={(message) => {
                setNotice(null);
                setError(message);
              }}
            />
          </div>
        </CardContent>
      </Card>
    </div>
  );
}
