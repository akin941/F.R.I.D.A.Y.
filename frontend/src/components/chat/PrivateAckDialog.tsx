"use client";

import { useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import {
  AlertDialog,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { tr } from "@/lib/i18n/tr";
import type { ApiPrivateAckRequired } from "@/types/api";

const copy = tr.chat.attachments.dialog;

/**
 * Shown when the server refused to send until the owner knows what a local
 * attachment does to this conversation (Phase 22 D6, the 409
 * `attachment_private_ack_required`). Focus starts on the choice that
 * changes nothing here: asking in a new conversation. The answer is good for
 * this one message; nothing remembers it.
 */
export function PrivateAckDialog({
  effects,
  onNewChat,
  onProceed,
  onCancel,
  onClosed,
}: {
  effects: ApiPrivateAckRequired;
  onNewChat: () => Promise<void>;
  onProceed: () => void;
  onCancel: () => void;
  /** Where focus goes when the dialog closes. */
  onClosed: () => void;
}) {
  const newChatRef = useRef<HTMLButtonElement>(null);
  const [creating, setCreating] = useState(false);

  return (
    <AlertDialog
      open
      onOpenChange={(open) => {
        if (!open && !creating) onCancel();
      }}
    >
      <AlertDialogContent
        data-testid="private-ack-dialog"
        onOpenAutoFocus={(event) => {
          event.preventDefault();
          newChatRef.current?.focus();
        }}
        onCloseAutoFocus={(event) => {
          event.preventDefault();
          onClosed();
        }}
      >
        <AlertDialogHeader>
          <AlertDialogTitle>
            {effects.already_private ? copy.titleAlreadyPrivate : copy.title}
          </AlertDialogTitle>
          <AlertDialogDescription asChild>
            <div className="flex flex-col gap-2">
              <p>{copy.irreversible}</p>
              {effects.already_private ? null : (
                <p>{copy.memories(effects.memories_to_archive, effects.suggestions_to_reject)}</p>
              )}
              <p>{copy.limited}</p>
              {effects.personal_data_effect === "unavailable" ? (
                <p className="font-medium text-foreground">{copy.unavailable}</p>
              ) : null}
            </div>
          </AlertDialogDescription>
        </AlertDialogHeader>
        <AlertDialogFooter>
          <AlertDialogCancel disabled={creating}>{tr.common.cancel}</AlertDialogCancel>
          <Button type="button" variant="outline" disabled={creating} onClick={onProceed}>
            {copy.proceed}
          </Button>
          <Button
            ref={newChatRef}
            type="button"
            disabled={creating}
            onClick={() => {
              setCreating(true);
              void onNewChat();
            }}
          >
            {creating ? copy.creatingChat : copy.newChat}
          </Button>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  );
}
