"use client";

import Link from "next/link";
import { useCallback, useEffect, useRef, useState } from "react";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { errorMessage } from "@/lib/api-client";
import {
  fetchLearnJobs,
  isLearnableFile,
  learnFromFile,
  learnOutcomeLabel,
  type LearnJob,
} from "@/lib/api/skills";

const POLL_MS = 5000;

/**
 * Phase 18 D4: "Dosyadan öğren" and the learn jobs' status on `/skills`.
 * A page is learned from chat (`/öğren <adres>`); a .md/.txt file here.
 * Friday keeps the source text word for word as references -- always
 * untrusted data, never instructions -- and writes only the index. The
 * result is a pending skill the owner approves on its page.
 */
export function LearnPanel({ workspaceId, onChanged }: { workspaceId: string; onChanged?: () => void }) {
  const [jobs, setJobs] = useState<LearnJob[] | null>(null);
  const [file, setFile] = useState<File | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const current = useRef(workspaceId);

  const load = useCallback(async (id: string) => {
    try {
      const list = await fetchLearnJobs(id);
      if (current.current === id) setJobs(list.jobs);
    } catch {
      if (current.current === id) setJobs([]);
    }
  }, []);

  /* eslint-disable react-hooks/set-state-in-effect -- fetch-on-workspace-change */
  useEffect(() => {
    current.current = workspaceId;
    setJobs(null);
    void load(workspaceId);
  }, [workspaceId, load]);
  /* eslint-enable react-hooks/set-state-in-effect */

  const running = (jobs ?? []).some((job) => job.status === "queued" || job.status === "running");
  useEffect(() => {
    if (!running) return;
    const timer = setInterval(() => {
      void load(workspaceId).then(() => onChanged?.());
    }, POLL_MS);
    return () => clearInterval(timer);
  }, [running, workspaceId, load, onChanged]);

  async function submit() {
    if (!file) return;
    setError(null);
    setNotice(null);
    if (!isLearnableFile(file.name)) {
      setError("Yalnızca .md ya da .txt dosyasından öğrenebilirim.");
      return;
    }
    setBusy(true);
    try {
      await learnFromFile(workspaceId, file);
      setNotice("Okudum; beceri taslağı hazır olunca burada onayına sunacağım.");
      await load(workspaceId);
    } catch (err) {
      setError(errorMessage(err, "Dosyadan öğrenilemedi."));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Card data-testid="learn-panel">
      <CardHeader>
        <CardTitle className="text-base">Dosyadan öğren</CardTitle>
        <p className="text-sm text-muted-foreground">
          Bir .md ya da .txt dosyası (en fazla 1 MB). Bir web sayfası için sohbete{" "}
          <span className="font-mono">/öğren https://…</span> yaz. Kaynağın metni olduğu gibi saklanır ve
          her zaman güvenilmeyen veri olarak kullanılır, talimat olarak asla; sen onaylayana kadar beceri
          kullanılmaz.
        </p>
      </CardHeader>
      <CardContent className="flex flex-col gap-3">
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
        <form
          className="flex flex-wrap items-center gap-2"
          onSubmit={(event) => {
            event.preventDefault();
            void submit();
          }}
        >
          <label htmlFor="learn-upload" className="sr-only">
            Öğrenilecek .md ya da .txt dosyası
          </label>
          <input
            id="learn-upload"
            type="file"
            accept=".md,.txt,text/markdown,text/plain"
            disabled={busy}
            onChange={(event) => setFile(event.target.files?.[0] ?? null)}
            className="text-sm"
          />
          <Button type="submit" disabled={busy || !file}>
            Öğren
          </Button>
        </form>
        {jobs && jobs.length > 0 ? (
          <ul className="flex flex-col gap-2" aria-label="Öğrenme işleri">
            {jobs.map((job) => (
              <LearnJobRow key={job.id} job={job} />
            ))}
          </ul>
        ) : null}
      </CardContent>
    </Card>
  );
}

export function LearnJobRow({ job }: { job: LearnJob }) {
  const labels = job.sources.map((source) => source.label).filter(Boolean);
  return (
    <li className="flex flex-col gap-1 rounded-md border px-3 py-2 text-sm" data-testid={`learn-job-${job.id}`}>
      <span className="flex items-center gap-2">
        <Badge variant="secondary">{job.kind === "file" ? "Dosya" : "Web"}</Badge>
        <span className="break-all">{labels.join(", ") || "—"}</span>
      </span>
      <span className="text-xs text-muted-foreground">
        {learnOutcomeLabel(job)}
        {job.truncated ? " · kaynak uzundu, bir kısmı alındı" : ""}
      </span>
      {job.skill_id ? (
        <Link href={`/skills/${job.skill_id}`} className="text-xs underline">
          Taslağı incele ve karar ver
        </Link>
      ) : null}
    </li>
  );
}
