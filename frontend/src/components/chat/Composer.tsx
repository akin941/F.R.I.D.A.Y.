"use client";

import { useLayoutEffect, useRef } from "react";
import { ArrowUp, Paperclip, Square } from "lucide-react";
import { Textarea } from "@/components/ui/textarea";
import { Button } from "@/components/ui/button";
import { AttachmentTray, attachmentsBlock } from "@/components/chat/AttachmentTray";
import type { ComposerAttachments } from "@/components/chat/useComposerAttachments";
import { isLearnCommand } from "@/lib/api/skills";
import { acceptedFiles } from "@/lib/attachments/files";
import { tr } from "@/lib/i18n/tr";
import type { ApiAttachmentStatus } from "@/types/api";

/** Tallest the composer grows before its own content scrolls. */
export const COMPOSER_MAX_HEIGHT_PX = 192;

interface ComposerProps {
  value: string;
  onChange: (value: string) => void;
  onSend: () => void;
  onStop: () => void;
  isStreaming: boolean;
  disabled: boolean;
  /** The text box, for a parent that moves focus to it. */
  inputRef?: React.RefObject<HTMLTextAreaElement | null>;
  /** Phase 22 D15: files; absent where there are none (a company workspace). */
  files?: ComposerFiles;
}

export interface ComposerFiles {
  workspaceId: string;
  attachments: ComposerAttachments;
  /** Limits and models, once known. */
  status: ApiAttachmentStatus | null;
  /** May files be added? Those already here stay visible either way. */
  canAdd: boolean;
  personal: boolean;
  /** Only models on this Mac answer in this conversation. */
  localOnly: boolean;
}

/**
 * The files of a paste, or [] when it is a text paste: copied text often
 * carries a picture of itself, and the owner means the text. A file copied
 * in a file manager brings only its own name along.
 */
export function pastedFiles(data: Pick<DataTransfer, "files" | "getData">): File[] {
  const files = Array.from(data.files);
  const text = data.getData("text/plain").trim();
  return text === "" || files.some((file) => file.name === text) ? files : [];
}

/**
 * Enter sends, Shift+Enter inserts a newline. An Enter that confirms an IME
 * composition (Japanese, Chinese, Korean, ... -- `isComposing`, or the
 * legacy keyCode 229 some browsers report instead) must never send a
 * half-composed message.
 */
export function shouldSendOnKeyDown(event: {
  key: string;
  shiftKey: boolean;
  nativeEvent: { isComposing?: boolean };
  keyCode?: number;
}): boolean {
  if (event.key !== "Enter" || event.shiftKey) return false;
  if (event.nativeEvent.isComposing || event.keyCode === 229) return false;
  return true;
}

/**
 * The message composer: sticky at the bottom of the chat column with the
 * safe-area inset (home indicator) as bottom padding, and a textarea that
 * grows with its content up to `COMPOSER_MAX_HEIGHT_PX`. The textarea
 * stays editable while a reply streams (disabling a focused field would
 * close a phone's keyboard mid-thought); only sending is blocked.
 */
export function Composer({
  value,
  onChange,
  onSend,
  onStop,
  isStreaming,
  disabled,
  inputRef,
  files,
}: ComposerProps) {
  const ownRef = useRef<HTMLTextAreaElement>(null);
  const textareaRef = inputRef ?? ownRef;
  const fileInputRef = useRef<HTMLInputElement>(null);
  const addButtonRef = useRef<HTMLButtonElement>(null);

  // Autosize for browsers without `field-sizing: content`: collapse, then
  // grow to the content height, capped.
  useLayoutEffect(() => {
    const el = textareaRef.current;
    if (!el) return;
    el.style.height = "auto";
    const next = Math.min(el.scrollHeight, COMPOSER_MAX_HEIGHT_PX);
    if (next > 0) el.style.height = `${next}px`;
  }, [value, textareaRef]);

  const pdfEnabled = files?.status?.pdf_enabled === true;
  const blocked = files ? attachmentsBlock(files.attachments.items) !== null : false;
  const canSend = !isStreaming && !disabled && !blocked && value.trim().length > 0;

  function handleKeyDown(event: React.KeyboardEvent<HTMLTextAreaElement>) {
    if (!shouldSendOnKeyDown(event)) return;
    event.preventDefault();
    if (canSend) onSend();
  }

  function handlePaste(event: React.ClipboardEvent<HTMLTextAreaElement>) {
    if (!files?.canAdd) return;
    const pasted = pastedFiles(event.clipboardData);
    if (pasted.length === 0) return;
    event.preventDefault();
    files.attachments.add(pasted);
  }

  return (
    <div className="sticky bottom-0 z-10 border-t border-border bg-background px-3 pt-3 pb-[max(0.75rem,env(safe-area-inset-bottom))]">
      {files ? (
        <AttachmentTray
          workspaceId={files.workspaceId}
          attachments={files.attachments}
          models={files.status}
          limits={files.status?.limits ?? null}
          personal={files.personal}
          localOnly={files.localOnly}
          onEmptied={() => (addButtonRef.current ?? textareaRef.current)?.focus()}
        />
      ) : null}
      <div className="mx-auto flex w-full max-w-3xl items-end gap-2">
        {files?.canAdd ? (
          <>
            {/* Opened by the button, which is the one control people reach. */}
            <input
              ref={fileInputRef}
              type="file"
              multiple
              accept={acceptedFiles(pdfEnabled)}
              aria-label={tr.chat.attachments.input}
              tabIndex={-1}
              className="sr-only"
              data-testid="attachment-input"
              onChange={(event) => {
                files.attachments.add(Array.from(event.target.files ?? []));
                // The same file can be picked again after "Kaldır".
                event.target.value = "";
              }}
            />
            <Button
              ref={addButtonRef}
              type="button"
              variant="outline"
              size="lg"
              aria-label={tr.chat.attachments.addLabel(pdfEnabled)}
              title={tr.chat.attachments.addLabel(pdfEnabled)}
              disabled={disabled}
              onClick={() => fileInputRef.current?.click()}
            >
              <Paperclip aria-hidden />
              <span className="hidden sm:inline">{tr.chat.attachments.add}</span>
            </Button>
          </>
        ) : null}
        <Textarea
          ref={textareaRef}
          value={value}
          onChange={(e) => onChange(e.target.value)}
          onKeyDown={handleKeyDown}
          onPaste={handlePaste}
          placeholder={tr.chat.placeholder}
          aria-label={tr.chat.composerLabel}
          disabled={disabled}
          rows={1}
          enterKeyHint="send"
          className="min-h-10 flex-1 resize-none"
          style={{ maxHeight: COMPOSER_MAX_HEIGHT_PX }}
        />
        {isStreaming ? (
          <Button type="button" variant="outline" size="lg" onClick={onStop}>
            <Square aria-hidden className="fill-current" />
            <span className="sr-only sm:not-sr-only">{tr.chat.stop}</span>
          </Button>
        ) : (
          <Button type="button" size="lg" onClick={onSend} disabled={!canSend}>
            <ArrowUp aria-hidden />
            <span className="sr-only sm:not-sr-only">{tr.chat.send}</span>
          </Button>
        )}
      </div>
      {isLearnCommand(value) ? (
        // Phase 18 D4: what `/öğren` does, before the owner sends it.
        <p className="mx-auto mt-1 w-full max-w-3xl text-xs text-muted-foreground" data-testid="learn-hint">
          {LEARN_HINT}
        </p>
      ) : null}
    </div>
  );
}

export const LEARN_HINT =
  "Friday yazdığın adresleri (en fazla üç) okuyup bir bilgi becerisi taslağı hazırlar; sayfa metni " +
  "güvenilmeyen veri olarak saklanır ve sen /skills'te onaylayana kadar kullanılmaz.";
