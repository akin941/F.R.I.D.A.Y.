"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { PageHeader } from "@/components/ui/page-header";
import { StatusPill } from "@/components/ui/status-pill";
import { Textarea } from "@/components/ui/textarea";
import { VIEW_SCROLL_ROOT } from "@/components/shell/view-scroll";
import { ProblemList } from "@/components/flows/ProblemList";
import { useWorkspace } from "@/contexts/workspace-context";
import { errorMessage } from "@/lib/api-client";
import {
  DRAFT_REQUEST_MAX_CHARS,
  NEW_FLOW_TEMPLATE,
  VERSION_STATUS_LABELS,
  createFlow,
  describeTrigger,
  draftFlow,
  fetchFlows,
  flowErrorMessage,
  problemsOf,
  type FlowSummary,
  type Problem,
} from "@/lib/api/flows";
import { formatDateTime, formatRelativeTime } from "@/lib/format/relative-time";
import { cn } from "@/lib/utils";

/** Parses the editor's JSON; a syntax error is shown, never sent. */
export function parseDefinition(text: string): { value: unknown } | { error: string } {
  try {
    return { value: JSON.parse(text) };
  } catch {
    return { error: "Tanım geçerli bir JSON değil." };
  }
}

/**
 * `/flows` (Phase 14, ADR-019): the workspace's flows and a JSON editor
 * for a new one. A new flow is a draft: it runs only when started by hand
 * until the owner approves a version on its page.
 */
export function FlowsView() {
  const router = useRouter();
  const { activeWorkspace } = useWorkspace();
  const workspaceId = activeWorkspace?.id ?? null;
  const [flows, setFlows] = useState<FlowSummary[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [problems, setProblems] = useState<Problem[]>([]);
  const [busy, setBusy] = useState(false);
  const [name, setName] = useState("");
  const [definition, setDefinition] = useState(NEW_FLOW_TEMPLATE);
  const [describe, setDescribe] = useState("");
  const [notice, setNotice] = useState<string | null>(null);
  const [drafting, setDrafting] = useState(false);
  const current = useRef<string | null>(null);

  const load = useCallback(async (id: string) => {
    try {
      const data = await fetchFlows(id);
      if (current.current === id) setFlows(data.flows);
    } catch (err) {
      if (current.current === id) setError(errorMessage(err, "Akışlar yüklenemedi."));
    }
  }, []);

  /* eslint-disable react-hooks/set-state-in-effect -- fetch-on-workspace-change */
  useEffect(() => {
    current.current = workspaceId;
    setFlows(null);
    setError(null);
    if (workspaceId) void load(workspaceId);
  }, [workspaceId, load]);
  /* eslint-enable react-hooks/set-state-in-effect */

  async function askDraft() {
    if (!workspaceId) return;
    const edited = definition.trim() !== NEW_FLOW_TEMPLATE.trim() && definition.trim() !== "";
    if (edited && !window.confirm("Editördeki tanımın yerine Friday'in taslağı konacak. Devam edilsin mi?")) {
      return;
    }
    const asked = workspaceId;
    setError(null);
    setProblems([]);
    setNotice(null);
    setBusy(true);
    setDrafting(true);
    try {
      const draft = await draftFlow(asked, describe.trim());
      // The owner switched workspace meanwhile: this draft is not for it.
      if (current.current !== asked) return;
      setName(draft.name);
      setDefinition(`${JSON.stringify(draft.definition, null, 2)}\n`);
      setProblems(draft.problems);
      setNotice(
        draft.problems.length > 0
          ? "Friday bir taslak yazdı ama düzeltilmesi gereken yerler var. Aşağıdaki editörde düzelt, sonra kaydet."
          : "Friday bir taslak yazdı. Aşağıdaki editörde gözden geçir; kaydedip onaylayana kadar hiçbir şey çalışmaz.",
      );
    } catch (err) {
      if (current.current === asked) setError(flowErrorMessage(err, "Taslak yazılamadı."));
    } finally {
      setBusy(false);
      setDrafting(false);
    }
  }

  async function submit() {
    if (!workspaceId) return;
    setError(null);
    setNotice(null);
    setProblems([]);
    const parsed = parseDefinition(definition);
    if ("error" in parsed) {
      setError(parsed.error);
      return;
    }
    setBusy(true);
    try {
      const flow = await createFlow(workspaceId, { name: name.trim(), definition: parsed.value });
      router.push(`/flows/${flow.id}`);
    } catch (err) {
      setProblems(problemsOf(err));
      setError(errorMessage(err, "Akış kaydedilemedi."));
    } finally {
      setBusy(false);
    }
  }

  if (!workspaceId) {
    return <div className="p-6 text-sm text-muted-foreground">Kullanılabilir çalışma alanı yok.</div>;
  }

  return (
    <div className={cn(VIEW_SCROLL_ROOT, "gap-4 p-6")} data-testid="flows-view">
      <PageHeader
        title="Akışlar"
        description={
          "Adım adım çalışan otomasyonlar. Yeni bir sürüm, sen neye erişeceğini görüp onaylayana " +
          "kadar yalnızca elle çalışır; yazma işlemleri her zaman onay kartından geçer."
        }
      />
      {error ? (
        <Alert variant="destructive">
          <AlertDescription>{error}</AlertDescription>
        </Alert>
      ) : null}
      {notice ? (
        <Alert data-testid="flow-draft-notice">
          <AlertDescription>{notice}</AlertDescription>
        </Alert>
      ) : null}
      {problems.length > 0 ? <ProblemList problems={problems} /> : null}
      {flows === null && !error ? <p className="text-sm text-muted-foreground">Yükleniyor…</p> : null}
      {flows !== null && flows.length === 0 ? (
        <p className="text-sm text-muted-foreground" data-testid="flows-empty">
          Henüz akış yok. Aşağıdan ilkini yaz.
        </p>
      ) : null}
      {flows !== null && flows.length > 0 ? (
        <ul className="flex flex-col gap-2" aria-label="Akışlar">
          {flows.map((flow) => (
            <FlowRow key={flow.id} flow={flow} />
          ))}
        </ul>
      ) : null}

      <Card>
        <CardHeader>
          <CardTitle className="text-base">Friday&apos;e tarif et</CardTitle>
          <p className="text-sm text-muted-foreground">
            Ne olmasını istediğini kendi sözlerinle yaz; Friday bunu bir akış taslağına çevirip
            aşağıdaki editöre koyar. Taslak kaydedilmez ve çalışmaz: kaydetmek ve onaylamak senin
            elinde.
          </p>
        </CardHeader>
        <CardContent>
          <form
            className="flex flex-col gap-2"
            onSubmit={(event) => {
              event.preventDefault();
              void askDraft();
            }}
          >
            <Label htmlFor="flow-describe" className="sr-only">
              Akış tarifi
            </Label>
            <Textarea
              id="flow-describe"
              value={describe}
              rows={3}
              maxLength={DRAFT_REQUEST_MAX_CHARS}
              placeholder="Örneğin: Her hafta içi sabah 9'da takvimimdeki toplantıları özetleyip bana bildir."
              disabled={busy}
              onChange={(event) => setDescribe(event.target.value)}
            />
            <div>
              <Button type="submit" variant="outline" disabled={busy || !describe.trim()}>
                {drafting ? "Friday yazıyor…" : "Taslak yaz"}
              </Button>
            </div>
          </form>
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle className="text-base">Yeni akış</CardTitle>
          <p className="text-sm text-muted-foreground">
            Tanım JSON biçiminde: bir tetikleyici ve adımlar (read, transform, foreach, notify, llm,
            approval). İlk sürüm taslak olarak kaydedilir.
          </p>
        </CardHeader>
        <CardContent>
          <form
            className="flex flex-col gap-3"
            onSubmit={(event) => {
              event.preventDefault();
              void submit();
            }}
          >
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="flow-name">Ad</Label>
              <Input
                id="flow-name"
                value={name}
                maxLength={80}
                disabled={busy}
                onChange={(event) => setName(event.target.value)}
              />
            </div>
            <div className="flex flex-col gap-1.5">
              <Label htmlFor="flow-definition">Tanım</Label>
              <Textarea
                id="flow-definition"
                value={definition}
                rows={12}
                spellCheck={false}
                className="font-mono text-xs"
                disabled={busy}
                onChange={(event) => setDefinition(event.target.value)}
              />
            </div>
            <div>
              <Button type="submit" disabled={busy || !name.trim() || !definition.trim()}>
                Taslak olarak kaydet
              </Button>
            </div>
          </form>
        </CardContent>
      </Card>
    </div>
  );
}

function FlowRow({ flow }: { flow: FlowSummary }) {
  const trigger = flow.approved_version ? describeTrigger(flow.approved_version.trigger) : "Onaylı sürüm yok";
  return (
    <li data-testid={`flow-${flow.id}`}>
      <Link
        href={`/flows/${flow.id}`}
        className={cn(
          "flex flex-wrap items-center justify-between gap-2 rounded-md border px-3 py-2 text-sm hover:bg-muted",
          !flow.enabled && "opacity-60",
        )}
      >
        <span className="flex min-w-0 flex-col">
          <span className="font-medium">{flow.name}</span>
          <span className="text-xs text-muted-foreground">
            {flow.enabled ? trigger : "Kapalı"}
            {flow.enabled && flow.next_run_at ? (
              <>
                {" · sıradaki "}
                <time dateTime={flow.next_run_at} title={formatDateTime(flow.next_run_at)}>
                  {formatRelativeTime(flow.next_run_at)}
                </time>
              </>
            ) : null}
          </span>
        </span>
        {flow.latest_version ? (
          <StatusPill
            domain="flowVersion"
            status={flow.latest_version.status}
            label={`v${flow.latest_version.number} · ${VERSION_STATUS_LABELS[flow.latest_version.status]}`}
          />
        ) : null}
      </Link>
    </li>
  );
}
