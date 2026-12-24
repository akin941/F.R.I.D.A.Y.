"use client";

import { useId, useRef, useState } from "react";
import Link from "next/link";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { KNOWLEDGE_SENSITIVITY_LABELS } from "@/components/knowledge/labels";
import { saveAttachmentToKnowledge } from "@/lib/api/attachments";
import { errorMessage } from "@/lib/api-client";
import { tr } from "@/lib/i18n/tr";
import type { KnowledgeSensitivity } from "@/types/api";

const copy = tr.knowledge.save;
const TITLE_MAX = 255;
const CHOICES: KnowledgeSensitivity[] = ["private", "normal"];

/** An uploaded document; `label` is the owner's file name, plain text. */
export interface SavableDocument {
  id: string;
  label: string;
  truncated: boolean;
}

/**
 * "Bilgi tabanına ekle" (Phase 22 D9): private unless the owner chooses
 * otherwise, and a second confirmation before the text may reach cloud
 * models. The server checks both again. Every opening starts from these
 * defaults; nothing is remembered.
 */
export function SaveToKnowledgeDialog({
  workspaceId,
  source,
  suggestedTitle = source.label,
  onSaved,
  onClose,
  onClosed,
}: {
  workspaceId: string;
  source: SavableDocument;
  suggestedTitle?: string;
  /** Takes over after a save; without it the dialog says so itself. */
  onSaved?: () => void;
  onClose: () => void;
  /** Where focus goes when the dialog closes; by default where it was. */
  onClosed?: () => void;
}) {
  const id = useId();
  // Radix returns focus only to its own trigger, and this dialog has none.
  const [opener] = useState(() => document.activeElement);
  const [title, setTitle] = useState(suggestedTitle.slice(0, TITLE_MAX));
  const [sensitivity, setSensitivity] = useState<KnowledgeSensitivity>("private");
  const [confirmed, setConfirmed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [savedId, setSavedId] = useState<string | null>(null);
  const busyRef = useRef(false);
  const confirmRef = useRef<HTMLInputElement>(null);

  async function handleSubmit(event: React.FormEvent) {
    event.preventDefault();
    if (busyRef.current) return;
    if (!title.trim()) {
      setError(copy.titleRequired);
      return;
    }
    if (sensitivity === "normal" && !confirmed) {
      setError(copy.confirmRequired);
      confirmRef.current?.focus();
      return;
    }
    busyRef.current = true;
    setBusy(true);
    setError(null);
    try {
      const saved = await saveAttachmentToKnowledge(workspaceId, source.id, {
        title: title.trim(),
        sensitivity,
        confirm_cloud: sensitivity === "normal" && confirmed,
      });
      if (onSaved) onSaved();
      else setSavedId(saved.document_id);
    } catch (err) {
      setError(errorMessage(err, copy.failed));
    } finally {
      busyRef.current = false;
      setBusy(false);
    }
  }

  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open && !busyRef.current) onClose();
      }}
    >
      <DialogContent
        // Scrolls as a whole on a short screen (a dialog, not a view's scroll root).
        className="max-h-[calc(100dvh-2rem)] overflow-auto sm:max-w-md"
        data-testid="save-to-knowledge"
        onCloseAutoFocus={(event) => {
          event.preventDefault();
          if (onClosed) onClosed();
          else if (opener instanceof HTMLElement) opener.focus();
        }}
      >
        <DialogHeader>
          <DialogTitle>{copy.title}</DialogTitle>
          <DialogDescription className="break-words">
            {copy.description(source.label || tr.chat.attachments.unnamed)}
          </DialogDescription>
        </DialogHeader>
        <div role="status">
          {savedId ? (
            <p>
              {copy.saved}{" "}
              <Link
                href={`/knowledge?document=${encodeURIComponent(savedId)}`}
                className="underline underline-offset-4"
              >
                {copy.open}
              </Link>
            </p>
          ) : null}
        </div>
        {savedId ? (
          <DialogFooter>
            {/* The submit button that had focus is gone. */}
            <Button type="button" autoFocus onClick={onClose}>
              {copy.close}
            </Button>
          </DialogFooter>
        ) : (
          <form onSubmit={(event) => void handleSubmit(event)} className="flex flex-col gap-4" noValidate>
            {error ? (
              <Alert variant="destructive" role="alert">
                <AlertDescription>{error}</AlertDescription>
              </Alert>
            ) : null}
            <div className="flex flex-col gap-2">
              <Label htmlFor={`${id}-title`}>{copy.titleLabel}</Label>
              <Input
                id={`${id}-title`}
                value={title}
                maxLength={TITLE_MAX}
                required
                onChange={(event) => setTitle(event.target.value)}
              />
            </div>
            <fieldset className="flex flex-col gap-2">
              <legend className="mb-2 font-medium">{copy.choice}</legend>
              {CHOICES.map((choice) => (
                <div key={choice} className="flex items-start gap-2">
                  <input
                    id={`${id}-choice-${choice}`}
                    type="radio"
                    name={`${id}-sensitivity`}
                    className="mt-0.5 size-4 accent-primary"
                    aria-describedby={`${id}-${choice}`}
                    checked={sensitivity === choice}
                    onChange={() => {
                      setSensitivity(choice);
                      setConfirmed(false);
                      setError(null);
                    }}
                  />
                  <span className="flex min-w-0 flex-col">
                    <label htmlFor={`${id}-choice-${choice}`}>
                      {KNOWLEDGE_SENSITIVITY_LABELS[choice]}
                    </label>
                    <span id={`${id}-${choice}`} className="text-xs text-muted-foreground">
                      {copy.hint[choice]}
                    </span>
                  </span>
                </div>
              ))}
              {sensitivity === "normal" ? (
                <label className="flex items-start gap-2 rounded-md border border-warning/30 bg-warning-muted p-2 text-warning">
                  <input
                    ref={confirmRef}
                    type="checkbox"
                    className="mt-0.5 size-4 shrink-0 accent-primary"
                    checked={confirmed}
                    onChange={(event) => {
                      setConfirmed(event.target.checked);
                      setError(null);
                    }}
                  />
                  {copy.confirmCloud}
                </label>
              ) : null}
            </fieldset>
            <div className="flex flex-col gap-1 text-xs text-muted-foreground">
              <p>{copy.verbatim}</p>
              {source.truncated ? <p className="text-warning">{copy.truncated}</p> : null}
            </div>
            <DialogFooter>
              <Button type="button" variant="outline" disabled={busy} onClick={onClose}>
                {tr.common.cancel}
              </Button>
              <Button type="submit" disabled={busy}>
                {busy ? copy.saving : copy.submit}
              </Button>
            </DialogFooter>
          </form>
        )}
      </DialogContent>
    </Dialog>
  );
}
