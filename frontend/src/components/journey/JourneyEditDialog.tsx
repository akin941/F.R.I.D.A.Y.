"use client";

import { useId, useState } from "react";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import { editJourneyItem, fetchJourneyItem, type JourneyItem } from "@/lib/api/journey";
import { errorMessage } from "@/lib/api-client";
import { tr } from "@/lib/i18n/tr";

const copy = tr.journey;
export const MAX_TTL_HOURS = 720;
const LIMITS = { title: 255, statement: 500, label: 120 } as const;

/**
 * Edit one timeline item through its owning service (Phase 18 D7): a
 * memory's title and content (`edit_memory`; a personal memory's content is
 * never shown here, so only its title), a fact's statement (`edit_fact`: a
 * new version that supersedes the old one), an intent's label and TTL
 * (`update_intent`). A skill is edited in the `/skills` editor instead.
 */
export function JourneyEditDialog({
  item,
  onSaved,
}: {
  item: JourneyItem;
  onSaved: () => void;
}) {
  const [open, setOpen] = useState(false);
  const [title, setTitle] = useState(item.title);
  const [content, setContent] = useState<string | null>(null);
  const [ttl, setTtl] = useState("");
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const titleId = useId();
  const contentId = useId();
  const ttlId = useId();
  const kindLabel = copy.kindLabel[item.kind];

  async function load() {
    setTitle(item.title);
    setContent(null);
    setTtl("");
    setError(null);
    if (item.kind !== "memory") return;
    setLoading(true);
    try {
      const detail = await fetchJourneyItem(item.kind, item.id);
      setTitle(detail.title);
      setContent(detail.content ?? null);
    } catch (err) {
      setError(errorMessage(err, copy.editFailed));
    } finally {
      setLoading(false);
    }
  }

  const titleField = item.kind === "fact" ? "statement" : item.kind === "intent" ? "label" : "title";
  const limit = LIMITS[titleField];
  const ttlNumber = Number(ttl);
  const ttlValid =
    item.kind !== "intent" ||
    ttl === "" ||
    (Number.isInteger(ttlNumber) && ttlNumber >= 1 && ttlNumber <= MAX_TTL_HOURS);
  const valid =
    title.trim().length > 0 &&
    title.length <= limit &&
    ttlValid &&
    (content === null || content.trim().length > 0);

  async function save() {
    if (!valid || busy) return;
    setBusy(true);
    setError(null);
    const fields: Record<string, string | number> = {};
    if (title.trim() !== item.title) fields[titleField] = title.trim();
    if (item.kind === "memory" && content !== null) fields.content = content;
    if (item.kind === "intent" && ttl !== "") fields.ttl_hours = ttlNumber;
    if (Object.keys(fields).length === 0) {
      setBusy(false);
      setOpen(false);
      return;
    }
    try {
      await editJourneyItem(item.kind, item.id, fields);
      setOpen(false);
      onSaved();
    } catch (err) {
      setError(errorMessage(err, copy.editFailed));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        if (busy) return;
        if (next) void load();
        setOpen(next);
      }}
    >
      <DialogTrigger asChild>
        <Button variant="outline" size="sm" aria-label={`${copy.edit}: ${item.title}`}>
          {copy.edit}
        </Button>
      </DialogTrigger>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{copy.editTitle(kindLabel)}</DialogTitle>
          <DialogDescription>
            {item.kind === "fact"
              ? copy.factEditNote
              : item.kind === "memory" && item.personal
                ? copy.personalContentNote
                : item.title}
          </DialogDescription>
        </DialogHeader>
        <form
          className="flex flex-col gap-3"
          onSubmit={(event) => {
            event.preventDefault();
            void save();
          }}
        >
          <div className="flex flex-col gap-1">
            <Label htmlFor={titleId}>{copy.fields[titleField]}</Label>
            <Input
              id={titleId}
              value={title}
              maxLength={limit}
              aria-invalid={!title.trim()}
              onChange={(event) => setTitle(event.target.value)}
              disabled={busy || loading}
            />
          </div>
          {item.kind === "memory" && content !== null ? (
            <div className="flex flex-col gap-1">
              <Label htmlFor={contentId}>{copy.fields.content}</Label>
              <Textarea
                id={contentId}
                value={content}
                rows={5}
                aria-invalid={!content.trim()}
                onChange={(event) => setContent(event.target.value)}
                disabled={busy}
              />
            </div>
          ) : null}
          {item.kind === "intent" ? (
            <div className="flex flex-col gap-1">
              <Label htmlFor={ttlId}>{copy.fields.ttl}</Label>
              <Input
                id={ttlId}
                type="number"
                inputMode="numeric"
                min={1}
                max={MAX_TTL_HOURS}
                value={ttl}
                aria-invalid={!ttlValid}
                onChange={(event) => setTtl(event.target.value)}
                disabled={busy}
              />
            </div>
          ) : null}
          {error ? (
            <Alert variant="destructive" role="alert">
              <AlertDescription>{error}</AlertDescription>
            </Alert>
          ) : null}
          <div className="flex justify-end gap-2">
            <Button type="button" variant="outline" onClick={() => setOpen(false)} disabled={busy}>
              {copy.cancel}
            </Button>
            <Button type="submit" disabled={busy || loading || !valid}>
              {busy ? copy.saving : copy.save}
            </Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}
