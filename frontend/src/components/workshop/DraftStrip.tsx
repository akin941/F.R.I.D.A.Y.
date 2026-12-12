"use client";

import { useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Mic, X } from "lucide-react";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { errorMessage } from "@/lib/api-client";
import { tr } from "@/lib/i18n/tr";
import { queryKeys } from "@/lib/query/keys";
import { dismissDraft, fetchDrafts } from "@/lib/workshop/api";

const copy = tr.workshop.drafts;
const PREVIEW_CHARS = 120;

function preview(text: string): string {
  const chars = [...text];
  return chars.length > PREVIEW_CHARS ? `${chars.slice(0, PREVIEW_CHARS).join("")}…` : text;
}

/**
 * "Sesli taslaklar" (Phase 7b D4/D12): the live voice drafts. "Aç" puts one
 * in the prompt box (nothing is sent); "Kapat" hides it. The text is a
 * transcript and is shown as plain text only. Renders nothing when there
 * are no live drafts.
 */
export function DraftStrip({
  workspaceId,
  openDraftId,
  onOpen,
  onDismissed,
}: {
  workspaceId: string;
  openDraftId: string | null;
  onOpen: (draftId: string) => void;
  onDismissed: (draftId: string) => void;
}) {
  const queryClient = useQueryClient();
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const list = useQuery({
    queryKey: queryKeys.workshopDrafts(workspaceId),
    queryFn: () => fetchDrafts(workspaceId),
    retry: false,
  });

  async function dismiss(draftId: string) {
    setBusy(draftId);
    setError(null);
    try {
      await dismissDraft(draftId, workspaceId);
      onDismissed(draftId);
      await queryClient.invalidateQueries({ queryKey: queryKeys.workshopDrafts(workspaceId) });
    } catch (err) {
      setError(errorMessage(err, copy.dismissFailed));
    } finally {
      setBusy(null);
    }
  }

  if (list.isError) {
    return <p className="text-xs text-muted-foreground">{copy.loadFailed}</p>;
  }
  const drafts = list.data?.drafts ?? [];
  if (drafts.length === 0) return null;

  return (
    <section aria-labelledby="workshop-drafts-heading" className="flex flex-col gap-2" data-testid="workshop-drafts">
      <h2 id="workshop-drafts-heading" className="flex items-center gap-1.5 text-sm font-semibold">
        <Mic aria-hidden className="size-4" />
        {copy.heading}
      </h2>
      <ul className="flex flex-col gap-2">
        {drafts.map((draft) => (
          <li
            key={draft.id}
            data-testid={`workshop-draft-${draft.id}`}
            className="flex flex-col gap-1.5 rounded-md border border-border px-2.5 py-2 text-sm"
            aria-current={draft.id === openDraftId ? "true" : undefined}
          >
            <p className="break-words">{preview(draft.text)}</p>
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-xs text-muted-foreground">{copy.sources[draft.source] ?? draft.source}</span>
              <Button size="sm" variant="outline" onClick={() => onOpen(draft.id)} disabled={busy !== null}>
                {copy.open}
              </Button>
              <Button
                size="sm"
                variant="ghost"
                onClick={() => void dismiss(draft.id)}
                disabled={busy !== null}
              >
                <X aria-hidden />
                {copy.dismiss}
              </Button>
            </div>
          </li>
        ))}
      </ul>
      {error ? (
        <Alert variant="destructive" role="alert">
          <AlertDescription>{error}</AlertDescription>
        </Alert>
      ) : null}
    </section>
  );
}
