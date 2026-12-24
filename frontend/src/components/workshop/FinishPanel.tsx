"use client";

import { useId, useState, type RefObject } from "react";
import Link from "next/link";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Camera } from "lucide-react";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { imageUrl } from "@/lib/api/media";
import { ApiError, errorMessage } from "@/lib/api-client";
import { tr } from "@/lib/i18n/tr";
import { queryKeys } from "@/lib/query/keys";
import { fetchFinishes, requestFinish } from "@/lib/workshop/api";
import type {
  StageSnapshot,
  WorkshopFinish,
  WorkshopFinishOptions,
  WorkshopFinishStyle,
} from "@/lib/workshop/types";

const copy = tr.workshop.finish;
/** The style template's "nötr gri fon" (D11), used if the server sent something odd. */
const DEFAULT_BACKGROUND = "#8a8f98";
const IN_PROGRESS = new Set(["pending", "approved", "running"]);

function background(options: WorkshopFinishOptions | undefined): string {
  const value = options?.background ?? "";
  return /^#[0-9a-f]{6}$/i.test(value) ? value : DEFAULT_BACKGROUND;
}

function refusal(err: unknown): string {
  if (err instanceof ApiError) {
    const reason = typeof err.body.reason === "string" ? err.body.reason : "";
    if (err.code === "invalid" && reason && copy.refused[reason]) return copy.refused[reason]!;
  }
  return errorMessage(err, copy.failed);
}

/**
 * "Stüdyo fotoğrafı" (Phase 7b D11/D12, ADR-027 decision 6): on the version
 * shown, the owner picks a style, an optional note, a size and the provider
 * class, then presses the button -- and only then does the page take the
 * stage's snapshot (`snapshot()`: one 1024 × 1024 frame, labels hidden, on
 * the solid grey the prompt names) and post it as a `FormData` body to
 * Friday's own BFF. The backend PROPOSES the gated `image_generate` card;
 * nothing is generated or charged until the owner approves it on
 * `/approvals`. The list shows each finish's live state, a link to the card
 * while it waits, and the photograph (an `<img>` of the media BFF route)
 * when it is done. The prompt is Friday's template plus the note -- never
 * the build's title or labels.
 */
export function FinishPanel({
  workspaceId,
  buildId,
  versionNumber,
  options,
  snapshotRef,
  stageReady,
}: {
  workspaceId: string;
  buildId: string;
  versionNumber: number | null;
  options?: WorkshopFinishOptions;
  snapshotRef: RefObject<StageSnapshot | null>;
  stageReady: boolean;
}) {
  const queryClient = useQueryClient();
  const [style, setStyle] = useState<WorkshopFinishStyle>("studio");
  const [note, setNote] = useState("");
  const [size, setSize] = useState<string | null>(null);
  const [cloud, setCloud] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [status, setStatus] = useState("");
  const noteId = useId();
  const noteHintId = useId();
  const sizeId = useId();
  const styleId = useId();

  const finishes = useQuery({
    queryKey: queryKeys.workshopFinishes(workspaceId, buildId),
    queryFn: () => fetchFinishes(buildId),
    refetchInterval: (query) =>
      query.state.data?.finishes.some((item) => IN_PROGRESS.has(item.state)) ? 5000 : false,
  });

  const available = options !== undefined && (options.local || options.any);
  const classOk = options !== undefined && (cloud ? options.any : options.local);
  const maxNote = options?.note_max_chars ?? 0;
  const chosenSize = size ?? options?.default_size ?? "1024x1024";
  const canRequest = available && classOk && stageReady && versionNumber !== null && !busy;

  async function submit() {
    if (!canRequest || versionNumber === null) return;
    const snapshot = snapshotRef.current;
    if (!snapshot) {
      setError(copy.snapshotFailed);
      return;
    }
    setBusy(true);
    setError(null);
    setStatus("");
    try {
      let image: Blob;
      try {
        image = await snapshot(background(options));
      } catch {
        setError(copy.snapshotFailed);
        return;
      }
      const form = new FormData();
      form.append("snapshot", image, "snapshot.png");
      form.append("style", style);
      form.append("note", note.trim());
      form.append("size", chosenSize);
      form.append("provider_class", cloud ? "any" : "local");
      await requestFinish(buildId, versionNumber, form, workspaceId);
      setNote("");
      setStatus(copy.requested);
      void queryClient.invalidateQueries({ queryKey: queryKeys.workshopFinishes(workspaceId, buildId) });
      void queryClient.invalidateQueries({ queryKey: queryKeys.workshopReceipt(workspaceId, buildId) });
    } catch (err) {
      setError(refusal(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section aria-labelledby={`${styleId}-heading`} className="flex flex-col gap-3" data-testid="workshop-finish">
      <h2 id={`${styleId}-heading`} className="text-base font-semibold">
        {copy.heading}
      </h2>
      <p className="text-xs text-muted-foreground">{copy.intro}</p>
      <p className="sr-only" aria-live="polite" data-testid="workshop-finish-status">
        {busy ? copy.requesting : status}
      </p>
      {!available ? (
        <p className="text-sm text-muted-foreground" data-testid="workshop-finish-unavailable">
          {copy.unavailable}
        </p>
      ) : (
        <form
          className="flex flex-col gap-3"
          onSubmit={(event) => {
            event.preventDefault();
            void submit();
          }}
        >
          <fieldset className="flex flex-wrap gap-3 text-sm">
            <legend className="mb-1 text-sm font-medium">{copy.style}</legend>
            {(options?.styles ?? ["studio", "miniature"]).map((value) => (
              <label key={value} className="flex items-center gap-1.5">
                <input
                  type="radio"
                  name={`${styleId}-style`}
                  value={value}
                  checked={style === value}
                  onChange={() => setStyle(value)}
                  className="size-4 accent-primary"
                />
                {copy.styles[value] ?? value}
              </label>
            ))}
          </fieldset>
          {maxNote > 0 ? (
            <div className="flex flex-col gap-1">
              <label htmlFor={noteId} className="text-sm font-medium">
                {copy.note}
              </label>
              <textarea
                id={noteId}
                value={note}
                maxLength={maxNote}
                rows={2}
                aria-describedby={noteHintId}
                onChange={(event) => setNote(event.target.value)}
                className="rounded-md border bg-background px-2 py-1.5 text-sm"
                data-testid="workshop-finish-note"
              />
              <p id={noteHintId} className="text-xs text-muted-foreground">
                {copy.noteHint(maxNote)}
              </p>
            </div>
          ) : null}
          <div className="flex flex-wrap items-center gap-4 text-sm">
            <div className="flex items-center gap-2">
              <label htmlFor={sizeId}>{copy.size}</label>
              <select
                id={sizeId}
                value={chosenSize}
                onChange={(event) => setSize(event.target.value)}
                className="rounded-md border bg-background px-2 py-1"
              >
                {(options?.sizes ?? []).map((value) => (
                  <option key={value} value={value}>
                    {value}
                  </option>
                ))}
              </select>
            </div>
            <label className="flex items-center gap-2">
              <input
                type="checkbox"
                role="switch"
                aria-checked={cloud}
                checked={cloud}
                onChange={(event) => setCloud(event.target.checked)}
                className="size-4 accent-primary"
              />
              {copy.cloud}
            </label>
          </div>
          {!classOk ? <p className="text-xs text-muted-foreground">{copy.noLocal}</p> : null}
          {!stageReady || versionNumber === null ? (
            <p className="text-xs text-muted-foreground">{copy.noStage}</p>
          ) : null}
          <div>
            <Button type="submit" variant="outline" size="sm" disabled={!canRequest}>
              <Camera aria-hidden />
              {busy ? copy.requesting : copy.request}
            </Button>
          </div>
        </form>
      )}
      {error ? (
        <Alert variant="destructive" role="alert">
          <AlertDescription>{error}</AlertDescription>
        </Alert>
      ) : null}
      <FinishList items={finishes.data?.finishes} />
    </section>
  );
}

function FinishList({ items }: { items?: WorkshopFinish[] }) {
  if (!items) return null;
  if (items.length === 0) return <p className="text-sm text-muted-foreground">{copy.empty}</p>;
  return (
    <div className="flex flex-col gap-2">
      <h3 className="text-sm font-medium">{copy.list}</h3>
      <ul className="flex flex-col gap-2" data-testid="workshop-finish-list">
        {items.map((item) => {
          const photo = item.state === "done" && !item.image_trashed ? imageUrl(item.image_id) : null;
          return (
            <li key={item.id} className="flex flex-col gap-1.5 rounded-md border p-2.5 text-sm" data-testid="workshop-finish-item">
              <div className="flex items-baseline justify-between gap-2">
                <span>
                  {copy.version(item.version)} · {copy.styles[item.style] ?? item.style}
                </span>
                <span className="text-muted-foreground" data-testid="workshop-finish-state">
                  {copy.states[item.state] ?? item.state}
                </span>
              </div>
              {item.state === "pending" ? (
                <Link href="/approvals" className="text-xs underline underline-offset-2">
                  {copy.openCard}
                </Link>
              ) : null}
              {item.state === "done" && item.image_trashed ? (
                <p className="text-xs text-muted-foreground">{copy.trashed}</p>
              ) : null}
              {photo ? (
                // eslint-disable-next-line @next/next/no-img-element -- an owner-only BFF image route, never optimised or cached
                <img
                  src={photo}
                  alt={copy.alt(item.version)}
                  className="w-full rounded border object-contain"
                  data-testid="workshop-finish-photo"
                />
              ) : null}
            </li>
          );
        })}
      </ul>
    </div>
  );
}
