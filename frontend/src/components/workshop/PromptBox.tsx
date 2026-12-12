"use client";

import { useEffect, useId, useRef, useState, type ReactNode } from "react";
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
 *
 * Phase 7b D12 (prefill): `prefill` puts a voice draft's text in the box
 * (the textarea's controlled value -- plain text, never markup), sets the
 * mode to "Yeni yapı" and focuses the box, once per `prefill.key`. It never
 * submits: only the owner's own click on "Gönder" does.
 *
 * Phase 7b D12 (picture): `picture` is the "Görsel ekle" control
 * (`ReferencePicker`), shown under the text; while a picture is attached
 * (`lockNew`) the mode is "Yeni yapı" only -- a picture starts a new build.
 */
export function PromptBox({
  maxChars,
  canChange,
  inFlight,
  local,
  localBusy,
  onLocalChange,
  onSend,
  prefill = null,
  picture = null,
  lockNew = false,
}: {
  maxChars: number;
  canChange: boolean;
  inFlight: boolean;
  local: boolean;
  localBusy?: boolean;
  onLocalChange: (local: boolean) => void;
  onSend: (args: { text: string; mode: WorkshopMode }) => Promise<void>;
  prefill?: { key: string; text: string; notice: string } | null;
  picture?: ReactNode;
  lockNew?: boolean;
}) {
  const [text, setText] = useState("");
  const [mode, setMode] = useState<WorkshopMode>("auto");
  const [prefillKey, setPrefillKey] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const textRef = useRef<HTMLTextAreaElement>(null);
  // Adjust state while rendering when a new draft arrives (no effect, no
  // submit): the draft's text becomes the box's value.
  if (prefill && prefill.key !== prefillKey) {
    setPrefillKey(prefill.key);
    setText(prefill.text);
    setMode("new");
    setNotice(prefill.notice);
  }
  useEffect(() => {
    if (prefillKey !== null) textRef.current?.focus();
  }, [prefillKey]);
  const [sending, setSending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const textId = useId();
  const countId = useId();
  const localHintId = useId();
  const length = [...text].length;
  const effectiveMode: WorkshopMode = lockNew ? "new" : mode === "change" && !canChange ? "auto" : mode;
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
            setNotice(null);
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
          {notice ? (
            <p className="text-xs font-medium text-warning" data-testid="workshop-draft-notice">
              {notice}
            </p>
          ) : null}
          <Textarea
            ref={textRef}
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

        {picture}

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
                  disabled={(value === "change" && !canChange) || (lockNew && value !== "new")}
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
