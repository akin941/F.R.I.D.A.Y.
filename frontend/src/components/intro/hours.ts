/** The quiet-hours answer is one text, "23:00–08:00"; either side may still be empty. */
export function joinHours(start: string, end: string): string {
  return start || end ? `${start}–${end}` : "";
}

export function splitHours(text: string): { start: string; end: string } {
  const [, start = "", end = ""] = /^(\d{2}:\d{2})?–(\d{2}:\d{2})?$/.exec(text) ?? [];
  return { start, end };
}

/** Both times, and a span that is not empty (the backend reads equal times as "never"). */
export function completeHours(text: string): { start: string; end: string } | null {
  const { start, end } = splitHours(text);
  return start && end && start !== end ? { start, end } : null;
}
