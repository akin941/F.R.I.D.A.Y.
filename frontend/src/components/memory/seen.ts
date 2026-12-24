import { ApiError, apiGetJson } from "@/lib/api-client";
import { tr } from "@/lib/i18n/tr";
import type { ApiMemory } from "@/types/api";

/**
 * A decision on a memory covers the text that was on the screen: approve, edit
 * and reject send the row's `updated_at` back, and the backend refuses with
 * `memory.changed` when the row is another one by now. The string goes back
 * untouched: a `Date` would cut the microseconds.
 */
export function seen(row: { updated_at: string }) {
  return { seen_updated_at: row.updated_at };
}

/** After a `memory.changed`: the row as it is now. Null when `err` is something
 * else or the row could not be read; the caller then shows `err`. */
export async function changedRow(err: unknown, id: string): Promise<ApiMemory | null> {
  if (!(err instanceof ApiError) || err.code !== "memory.changed") return null;
  try {
    return await apiGetJson<ApiMemory>(`/api/memories/${encodeURIComponent(id)}`);
  } catch {
    return null;
  }
}

/** What to say above the row that `changedRow` brought. */
export function changedNotice(now: ApiMemory, editing: boolean): string {
  if (editing) return canSave(now) ? tr.memory.changedWhileEditing : tr.memory.closedWhileEditing;
  return now.status === "pending_approval" ? tr.memory.changed : tr.memory.decided;
}

/** Only a waiting or an approved memory can be edited (`edit_memory`). */
export function canSave(row: ApiMemory): boolean {
  return row.status === "pending_approval" || row.status === "approved";
}

/** What the owner typed stays; a field they did not touch follows the row, so
 * that saving does not put an old value back (say, "Normal" over "Özel"). */
export function keepTyped<T extends object>(typed: T, before: T, now: T): T {
  const result = { ...now };
  for (const key of Object.keys(now) as (keyof T)[]) {
    if (typed[key] !== before[key]) result[key] = typed[key];
  }
  return result;
}
