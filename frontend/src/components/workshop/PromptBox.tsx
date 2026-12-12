"use client";

import { useId, useState } from "react";
import { Send } from "lucide-react";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { Button } from "@/components/ui/button";
import { Textarea } from "@/components/ui/textarea";
import { errorMessage } from "@/lib/api-client";
import { tr } from "@/lib/i18n/tr";
import type { WorkshopMode } from "@/lib/workshop/types";

const copy = tr.workshop.prompt;
const MODES: WorkshopMode[] = ["auto", "new", "change"];

/**
 * The prompt box (Phase 7 brief D12): the only control that starts a paid
 * model call. Send is disabled while a call is in flight; "Bu yapıyı
 * değiştir" needs an open build with a version; "Yalnızca yerel model" is
 * the open build's own setting (or the next new build's).
 */
export function PromptBox({
  maxChars,
  canChange,
  inFlight,
  local,
  localBusy,
  onLocalChange,
  onSend,
}: {
  maxChars: number;
  canChange: boolean;
  inFlight: boolean;
  local: boolean;
  localBusy?: boolean;
  onLocalChange: (local: boolean) => void;
  onSend: (args: { text: string; mode: WorkshopMode }) => Promise<void>;
}) {
  const [text, setText] = useState("");
  const [mode, setMode] = useState<WorkshopMode>("auto");
  const [sending, setSending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const textId = useId();
  const countId = useId();
  const localHintId = useId();
  const length = [...text].length;
  const effectiveMode: WorkshopMode = mode === "change" && !canChange ? "auto" : mode;
  const tooLong = length > maxChars;
  const disabled = inFlight || sending || text.trim() === "" || tooLong;

  return (
    <section aria-labelledby="workshop-prompt-heading" className="flex flex-col gap-3">
      <h2 id="workshop-prompt-heading" className="text-base font-semibold">
        {copy.heading}
      </h2>
      <form
        className="flex flex-col gap-3"
        onSubmit={async (event) => {
          event.preventDefault();
          if (disabled) return;
          setSending(true);
          setError(null);
          try {
            await onSend({ text, mode: effectiveMode });
            setText("");
          } catch (err) {
            setError(errorMessage(err, copy.failed));
          } finally {
            setSending(false);
          }
        }}
      >
        <div className="flex flex-col gap-1.5">
          <label htmlFor={textId} className="text-sm font-medium">
            {copy.label}
          </label>
          <Textarea
            id={textId}
            value={text}
            rows={3}
            placeholder={copy.placeholder}
            aria-describedby={countId}
            aria-invalid={tooLong || undefined}
            onChange={(event) => setText(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Enter" && (event.metaKey || event.ctrlKey)) {
                event.preventDefault();
                event.currentTarget.form?.requestSubmit();
              }
            }}
          />
          <p id={countId} className={tooLong ? "text-xs text-destructive" : "text-xs text-muted-foreground"}>
            {copy.count(length, maxChars)}
            {tooLong ? ` — ${copy.tooLong}` : null}
          </p>
        </div>

        <fieldset className="flex flex-col gap-1.5">
          <legend className="mb-1.5 text-sm font-medium">{copy.mode}</legend>
          <div className="flex flex-wrap gap-x-4 gap-y-1.5 text-sm">
            {MODES.map((value) => (
              <label key={value} className="flex items-center gap-1.5">
                <input
                  type="radio"
                  name="workshop-mode"
                  value={value}
                  className="size-4 accent-primary"
                  checked={effectiveMode === value}
                  disabled={value === "change" && !canChange}
                  onChange={() => setMode(value)}
                />
                {copy.modes[value]}
              </label>
            ))}
          </div>
          {!canChange ? <p className="text-xs text-muted-foreground">{copy.changeNeedsBuild}</p> : null}
        </fieldset>

        <div className="flex flex-col gap-1">
          <label className="flex items-center gap-2 text-sm font-medium">
            <input
              type="checkbox"
              role="switch"
              aria-checked={local}
              aria-describedby={localHintId}
              className="size-4 accent-primary"
              checked={local}
              disabled={localBusy}
              onChange={(event) => onLocalChange(event.target.checked)}
            />
            {copy.localOnly}
          </label>
          <p id={localHintId} className="text-xs text-muted-foreground">
            {copy.localOnlyHint}
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-3">
          <Button type="submit" disabled={disabled}>
            <Send aria-hidden />
            {sending ? copy.sending : copy.send}
          </Button>
          <p className="text-xs text-muted-foreground">{inFlight ? copy.inFlight : copy.costNote}</p>
        </div>
        {error ? (
          <Alert variant="destructive" role="alert">
            <AlertDescription>{error}</AlertDescription>
          </Alert>
        ) : null}
      </form>
    </section>
  );
}
