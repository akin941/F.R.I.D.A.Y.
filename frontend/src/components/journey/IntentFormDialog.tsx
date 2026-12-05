"use client";

import { useId, useState } from "react";
import { Plus } from "lucide-react";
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
import {
  createIntent,
  fetchIntentKinds,
  type IntentKindOption,
  type StandingIntent,
} from "@/lib/api/journey";
import { errorMessage } from "@/lib/api-client";
import { tr } from "@/lib/i18n/tr";
import { MAX_TTL_HOURS } from "@/components/journey/JourneyEditDialog";

const copy = tr.journey.intentForm;
const DEFAULT_TTL_HOURS = 168;
const LABEL_MAX = 120;
const SELECT_CLASS = "h-9 rounded-md border bg-background px-2 text-sm";

/**
 * The `/journey` standing-intent form (Phase 18 D6/D7): pick an event kind,
 * then one of that kind's current subjects -- listed by the owning app
 * through `core.events` (`/api/intents/kinds`), never fetched from tasks,
 * approvals, flows, harness or nodes here -- or "any", a closed condition,
 * an optional label and a TTL. The server re-validates the subject
 * (`intent.subject_invalid`). Subject labels are data (a device names
 * itself at pairing) and render as plain text only.
 */
export function IntentFormDialog({
  onCreated,
}: {
  onCreated: (intent: StandingIntent) => void;
}) {
  const [open, setOpen] = useState(false);
  const [kinds, setKinds] = useState<IntentKindOption[] | null>(null);
  const [eventKind, setEventKind] = useState("");
  const [subject, setSubject] = useState("");
  const [condition, setCondition] = useState("");
  const [label, setLabel] = useState("");
  const [ttl, setTtl] = useState(String(DEFAULT_TTL_HOURS));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const ids = { kind: useId(), subject: useId(), condition: useId(), label: useId(), ttl: useId() };

  async function load() {
    setError(null);
    setKinds(null);
    setSubject("");
    setCondition("");
    setLabel("");
    setTtl(String(DEFAULT_TTL_HOURS));
    try {
      const data = await fetchIntentKinds();
      setKinds(data.kinds);
      setEventKind(data.kinds[0]?.event_kind ?? "");
    } catch (err) {
      setKinds([]);
      setError(errorMessage(err, copy.kindsFailed));
    }
  }

  const selected = kinds?.find((kind) => kind.event_kind === eventKind) ?? null;
  const ttlNumber = Number(ttl);
  const ttlValid = Number.isInteger(ttlNumber) && ttlNumber >= 1 && ttlNumber <= MAX_TTL_HOURS;
  const valid = selected !== null && ttlValid && label.length <= LABEL_MAX;

  async function submit() {
    if (!valid || busy) return;
    setBusy(true);
    setError(null);
    try {
      const intent = await createIntent({
        event_kind: eventKind,
        subject,
        condition,
        label: label.trim(),
        ttl_hours: ttlNumber,
      });
      setOpen(false);
      onCreated(intent);
    } catch (err) {
      setError(errorMessage(err, copy.failed));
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
        <Button size="sm">
          <Plus aria-hidden className="size-4" />
          {tr.journey.newIntent}
        </Button>
      </DialogTrigger>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{copy.title}</DialogTitle>
          <DialogDescription>{copy.hint}</DialogDescription>
        </DialogHeader>
        <form
          className="flex flex-col gap-3"
          onSubmit={(event) => {
            event.preventDefault();
            void submit();
          }}
        >
          <div className="flex flex-col gap-1">
            <Label htmlFor={ids.kind}>{copy.kind}</Label>
            <select
              id={ids.kind}
              className={SELECT_CLASS}
              value={eventKind}
              disabled={busy || kinds === null}
              onChange={(event) => {
                setEventKind(event.target.value);
                setSubject("");
                setCondition("");
              }}
            >
              {(kinds ?? []).map((kind) => (
                <option key={kind.event_kind} value={kind.event_kind}>
                  {kind.label}
                </option>
              ))}
            </select>
          </div>
          <div className="flex flex-col gap-1">
            <Label htmlFor={ids.subject}>{copy.subject}</Label>
            <select
              id={ids.subject}
              className={SELECT_CLASS}
              value={subject}
              disabled={busy || selected === null}
              onChange={(event) => setSubject(event.target.value)}
            >
              <option value="">{copy.anySubject}</option>
              {(selected?.subjects ?? []).map((option) => (
                <option key={option.id} value={option.id}>
                  {option.label}
                </option>
              ))}
            </select>
          </div>
          {selected && selected.conditions.length > 0 ? (
            <div className="flex flex-col gap-1">
              <Label htmlFor={ids.condition}>{copy.condition}</Label>
              <select
                id={ids.condition}
                className={SELECT_CLASS}
                value={condition}
                disabled={busy}
                onChange={(event) => setCondition(event.target.value)}
              >
                <option value="">{copy.anyCondition}</option>
                {selected.conditions.map((option) => (
                  <option key={option.value} value={option.value}>
                    {option.label}
                  </option>
                ))}
              </select>
            </div>
          ) : null}
          <div className="flex flex-col gap-1">
            <Label htmlFor={ids.label}>{copy.label}</Label>
            <Input
              id={ids.label}
              value={label}
              maxLength={LABEL_MAX}
              onChange={(event) => setLabel(event.target.value)}
              disabled={busy}
            />
          </div>
          <div className="flex flex-col gap-1">
            <Label htmlFor={ids.ttl}>{copy.ttl}</Label>
            <Input
              id={ids.ttl}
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
          {error ? (
            <Alert variant="destructive" role="alert">
              <AlertDescription>{error}</AlertDescription>
            </Alert>
          ) : null}
          <div className="flex justify-end gap-2">
            <Button type="button" variant="outline" onClick={() => setOpen(false)} disabled={busy}>
              {tr.journey.cancel}
            </Button>
            <Button type="submit" disabled={busy || !valid}>
              {busy ? copy.creating : copy.create}
            </Button>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  );
}
