"use client";

import { useState } from "react";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardFooter, CardHeader, CardTitle } from "@/components/ui/card";
import { Alert, AlertDescription } from "@/components/ui/alert";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import {
  MEMORY_SENSITIVITY_LABELS,
  MEMORY_STATUS_LABELS,
  MEMORY_TYPE_LABELS,
} from "@/components/memory/labels";
import { MemoryFields, type MemoryFieldsValue } from "@/components/memory/MemoryFields";
import { canSave, changedNotice, changedRow, keepTyped, seen } from "@/components/memory/seen";
import { apiDelete, apiPatchJson, apiPostJson, errorMessage } from "@/lib/api-client";
import { tr } from "@/lib/i18n/tr";
import type { ApiMemory } from "@/types/api";

const copy = tr.confirm.memory;

function toFieldsValue(memory: ApiMemory): MemoryFieldsValue {
  return {
    title: memory.title,
    content: memory.content,
    memory_type: memory.memory_type,
    sensitivity: memory.sensitivity,
  };
}

/** The text of a row, with its type, privacy and (unless it waits) status. */
function MemoryText({ memory }: { memory: ApiMemory }) {
  return (
    <>
      <p className="whitespace-pre-wrap text-sm">{memory.content}</p>
      <div className="flex flex-wrap gap-2 text-xs text-muted-foreground">
        <span>{MEMORY_TYPE_LABELS[memory.memory_type]}</span>
        <span>&middot;</span>
        <span>{MEMORY_SENSITIVITY_LABELS[memory.sensitivity]}</span>
        {memory.status !== "pending_approval" ? (
          <>
            <span>&middot;</span>
            <span>{MEMORY_STATUS_LABELS[memory.status]}</span>
          </>
        ) : null}
      </div>
    </>
  );
}

/** One memory with the actions its status allows. */
export function MemoryCard({
  memory: loaded,
  onChanged,
  onDeleted,
}: {
  memory: ApiMemory;
  onChanged: (memory: ApiMemory) => void;
  onDeleted: (id: string) => void;
}) {
  // The row as it turned out to be when a decision was refused because it had
  // changed. Kept here, not handed to the page: with another status the page
  // would move the card to its other list, and what was typed would be gone.
  const [current, setCurrent] = useState<ApiMemory | null>(null);
  const memory = current ?? loaded;
  // Above 0 the card says so, until the next step. It counts the refusals: the
  // notice's key, so that a screen reader reads the next one out too.
  const [changed, setChanged] = useState(0);
  const [editing, setEditing] = useState(false);
  const [fields, setFields] = useState<MemoryFieldsValue>(toFieldsValue(memory));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  function applied(updated: ApiMemory) {
    setCurrent(null);
    setChanged(0);
    onChanged(updated);
  }

  /** True when `err` said the row had changed and the card now shows it. */
  async function showedChange(err: unknown): Promise<boolean> {
    const now = await changedRow(err, memory.id);
    if (!now) return false;
    setCurrent(now);
    setChanged((count) => count + 1);
    setFields((typed) => keepTyped(typed, toFieldsValue(memory), toFieldsValue(now)));
    return true;
  }

  async function run<T>(action: () => Promise<T>) {
    setBusy(true);
    setError(null);
    try {
      return await action();
    } catch (err) {
      if (await showedChange(err)) return undefined;
      setError(errorMessage(err, "İşlem tamamlanamadı."));
      return undefined;
    } finally {
      setBusy(false);
    }
  }

  async function handleSaveEdit(event: React.FormEvent) {
    event.preventDefault();
    const updated = await run(() =>
      apiPatchJson<ApiMemory>(`/api/memories/${memory.id}`, { ...fields, ...seen(memory) }),
    );
    if (updated) {
      applied(updated);
      setEditing(false);
    }
  }

  async function handleApprove() {
    const updated = await run(() =>
      apiPostJson<ApiMemory>(`/api/memories/${memory.id}/approve`, seen(memory)),
    );
    if (updated) applied(updated);
  }

  // Reject, forget and delete run only from their confirmation dialog,
  // which reports its own failure (so these throw instead of `run`).
  async function handleReject() {
    try {
      applied(await apiPostJson<ApiMemory>(`/api/memories/${memory.id}/reject`, seen(memory)));
    } catch (err) {
      // The dialog closes; the card behind it shows what changed.
      if (!(await showedChange(err))) throw err;
    }
  }

  async function handleForget() {
    applied(await apiPostJson<ApiMemory>(`/api/memories/${memory.id}/forget`));
  }

  async function handleRestore() {
    const updated = await run(() => apiPostJson<ApiMemory>(`/api/memories/${memory.id}/restore`));
    if (updated) applied(updated);
  }

  async function handleDelete() {
    await apiDelete(`/api/memories/${memory.id}`);
    onDeleted(memory.id);
  }

  function startEditing() {
    setFields(toFieldsValue(memory));
    setChanged(0);
    setEditing(true);
  }

  if (editing) {
    return (
      <Card>
        <CardHeader>
          <CardTitle>Notu düzenle</CardTitle>
        </CardHeader>
        <form onSubmit={handleSaveEdit}>
          <CardContent className="flex flex-col gap-3">
            {error ? (
              <Alert variant="destructive" role="alert">
                <AlertDescription>{error}</AlertDescription>
              </Alert>
            ) : null}
            {changed ? (
              <Alert key={changed}>
                <AlertDescription className="flex flex-col gap-2">
                  <p>{changedNotice(memory, true)}</p>
                  <p className="font-medium">{memory.title}</p>
                  <MemoryText memory={memory} />
                </AlertDescription>
              </Alert>
            ) : null}
            <MemoryFields value={fields} onChange={setFields} idPrefix={`edit-${memory.id}`} />
          </CardContent>
          <CardFooter className="flex justify-end gap-2">
            <Button
              type="button"
              variant="outline"
              onClick={() => {
                setEditing(false);
                applied(memory);
              }}
              disabled={busy}
            >
              İptal
            </Button>
            <Button type="submit" disabled={busy || !canSave(memory)}>
              {busy ? "Kaydediliyor…" : "Kaydet"}
            </Button>
          </CardFooter>
        </form>
      </Card>
    );
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>{memory.title}</CardTitle>
      </CardHeader>
      <CardContent className="flex flex-col gap-2">
        {error ? (
          <Alert variant="destructive" role="alert">
            <AlertDescription>{error}</AlertDescription>
          </Alert>
        ) : null}
        {changed ? (
          <Alert key={changed}>
            <AlertDescription>{changedNotice(memory, false)}</AlertDescription>
          </Alert>
        ) : null}
        <MemoryText memory={memory} />
      </CardContent>
      <CardFooter className="flex flex-wrap justify-end gap-2">
        {memory.status === "pending_approval" ? (
          <>
            <Button variant="outline" size="sm" onClick={startEditing} disabled={busy}>
              Düzenle
            </Button>
            <ConfirmDialog
              trigger={
                <Button variant="outline" size="sm" disabled={busy}>
                  Reddet
                </Button>
              }
              title={copy.rejectTitle}
              description={copy.reject(memory.title)}
              confirmLabel={copy.rejectConfirm}
              busyLabel={copy.rejecting}
              errorFallback={copy.failed}
              onConfirm={handleReject}
            />
            <Button size="sm" onClick={() => void handleApprove()} disabled={busy}>
              Onayla
            </Button>
          </>
        ) : null}
        {memory.status === "approved" ? (
          <>
            <Button variant="outline" size="sm" onClick={startEditing} disabled={busy}>
              Düzenle
            </Button>
            <ConfirmDialog
              trigger={
                <Button variant="outline" size="sm" disabled={busy}>
                  Unut
                </Button>
              }
              title={copy.forgetTitle}
              description={copy.forget(memory.title)}
              confirmLabel={copy.forgetConfirm}
              busyLabel={copy.forgetting}
              errorFallback={copy.failed}
              onConfirm={handleForget}
            />
          </>
        ) : null}
        {memory.status === "archived" ? (
          <Button variant="outline" size="sm" onClick={() => void handleRestore()} disabled={busy}>
            Geri yükle
          </Button>
        ) : null}
        {memory.status === "rejected" ? (
          <ConfirmDialog
            trigger={
              <Button variant="destructive" size="sm" disabled={busy}>
                Sil
              </Button>
            }
            title={copy.deleteTitle}
            description={copy.delete(memory.title)}
            confirmLabel={copy.deleteConfirm}
            errorFallback={copy.failed}
            onConfirm={handleDelete}
          />
        ) : null}
      </CardFooter>
    </Card>
  );
}
