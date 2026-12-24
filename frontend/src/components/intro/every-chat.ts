/** One answer as one line of the `preferences` core block. */
export function chatLine(lead: string, answer: string): string {
  return `${lead} ${answer.trim().replace(/\s+/g, " ")}`;
}

/**
 * The block with `line` in it: in place of the earlier line with the same
 * `lead`, else at the end. Every other character stays. Null when it is there.
 */
export function withLine(
  content: string,
  lead: string,
  line: string,
): { content: string; replaces: string | null } | null {
  const lines = content.split("\n");
  if (lines.some((row) => row.trim() === line)) return null;
  const at = lines.findIndex((row) => row.startsWith(lead));
  if (at === -1) {
    const gap = content && !content.endsWith("\n") ? "\n" : "";
    return { content: `${content}${gap}${line}`, replaces: null };
  }
  const replaces = lines[at]!;
  lines[at] = line;
  return { content: lines.join("\n"), replaces };
}

/** Characters as the backend counts them (an emoji is one). */
export function countChars(text: string): number {
  return [...text].length;
}
